"""Live (streaming) dictation: audio goes to Gemini while you speak, so the text is ready when you stop.

Uses Gemini's dedicated speech-to-text model on the Live API (gemini-3.5-transcribe-live) in SMART
mode, which removes filler words, resolves self-corrections and fixes punctuation as it goes.

The desktop app pushes small chunks of raw 16 kHz PCM to the local backend while recording;
this module relays them over one Live API session per dictation. If anything goes wrong the app
falls back to the regular one-shot /api/dictate call with the full recording, so a failure here
never loses a dictation — it just isn't instant.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from google.genai import types

log = logging.getLogger("voiceflow.live")

PCM_MIME = "audio/pcm;rate=16000"


def live_config(vocabulary: list[str]) -> types.LiveConnectConfig:
    return types.LiveConnectConfig(
        response_modalities=["TEXT"],
        input_audio_transcription=types.AudioTranscriptionConfig(
            mode=types.AudioTranscriptionConfigMode.SMART,
            language_codes=[],  # detect automatically (English, Hindi, Hinglish…)
            custom_vocabulary=vocabulary[:100] or None,
        ),
        # Push-to-talk: we say exactly when speech starts and ends instead of letting the
        # server guess from pauses, so the final text is produced the moment you stop.
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True),
        ),
    )


class LiveDictation:
    """One dictation streamed over one Live API session."""

    SETTLE = 0.25        # after the last final piece arrives, wait this long for more pieces
    FINISH_TIMEOUT = 2.5  # give up (→ fallback) if no final text this long after you stop…
    PER_MINUTE = 2.0      # …plus this much per minute of speech (long dictations take longer)

    def __init__(self, connect: Callable[[], Any], profile: str, app: str | None, window: str | None):
        self.id = uuid.uuid4().hex
        self.profile, self.app, self.window = profile, app, window
        self.created = time.monotonic()
        self._connect = connect
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.finals: list[str] = []
        self.interim = ""
        self.error: BaseException | None = None
        self.ended_at: float | None = None
        self._last_final_at = 0.0
        self._turn_complete = False
        self._done = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    # ------------------------------------------------------------------ public
    def push(self, pcm: bytes) -> None:
        if self.ended_at is None and pcm:
            self._queue.put_nowait(pcm)

    async def finish(self) -> str:
        """Stop sending and return the finished text. Raises if the live path failed."""
        if self.ended_at is None:
            self.ended_at = time.monotonic()
            self._queue.put_nowait(None)
        try:
            await asyncio.wait_for(self._done.wait(), self.FINISH_TIMEOUT + 10)
        except TimeoutError:
            self._task.cancel()
            raise RuntimeError("live transcription timed out") from None
        if self.error:
            raise RuntimeError(f"live transcription failed: {self.error}") from self.error
        return " ".join(p.strip() for p in self.finals if p.strip()).strip()

    def cancel(self) -> None:
        self.ended_at = self.ended_at or time.monotonic()
        self._task.cancel()

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    # ---------------------------------------------------------------- internals
    async def _run(self) -> None:
        try:
            async with self._connect() as session:
                receiver = asyncio.create_task(self._receive(session))
                try:
                    await session.send_realtime_input(activity_start=types.ActivityStart())
                    while (chunk := await self._queue.get()) is not None:
                        await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type=PCM_MIME))
                    await session.send_realtime_input(activity_end=types.ActivityEnd())
                    await self._wait_for_final(receiver)
                finally:
                    receiver.cancel()
        except asyncio.CancelledError:
            pass
        except Exception as err:  # noqa: BLE001 — reported to the caller, who falls back
            log.warning("Live dictation error: %s", err)
            self.error = err
        finally:
            self._done.set()

    async def _receive(self, session) -> None:
        while True:
            got = False
            async for msg in session.receive():  # one "turn" at a time; loop for the next
                got = True
                self._handle(msg)
            if not got:  # connection closed
                return

    def _handle(self, msg) -> None:
        sc = getattr(msg, "server_content", None)
        if not sc:
            return
        if sc.interim_input_transcription and sc.interim_input_transcription.text:
            self.interim = sc.interim_input_transcription.text
        if sc.input_transcription and sc.input_transcription.text is not None:
            self.finals.append(sc.input_transcription.text)
            self.interim = ""
            self._last_final_at = time.monotonic()
        if sc.turn_complete and self.ended_at is not None:
            self._turn_complete = True

    async def _wait_for_final(self, receiver: asyncio.Task) -> None:
        """Done when the server says the turn is complete, or final text has stopped arriving."""
        assert self.ended_at is not None
        spoken = self.ended_at - self.created
        deadline = time.monotonic() + self.FINISH_TIMEOUT + self.PER_MINUTE * spoken / 60
        while time.monotonic() < deadline:
            now = time.monotonic()
            if self._turn_complete:
                return
            if self._last_final_at > self.ended_at and not self.interim and now - self._last_final_at >= self.SETTLE:
                return
            if receiver.done():  # server closed the connection
                if self.finals or not self.interim:
                    return
                raise RuntimeError("connection closed before the text was finished")
            await asyncio.sleep(0.03)
        if not self.finals:
            raise RuntimeError("no text came back in time")


class LiveRegistry:
    """Open live dictations, by id. Old or abandoned ones are cleaned up as new ones start.

    After two failures in a row, live dictation pauses for a few minutes (the app uses the
    normal upload meanwhile) so a Google outage doesn't add a wait to every dictation.
    """

    MAX_AGE = 15 * 60
    PAUSE_AFTER = 2
    PAUSE_FOR = 5 * 60

    def __init__(self):
        self.sessions: dict[str, LiveDictation] = {}
        self.failures = 0
        self.paused_until = 0.0

    @property
    def available(self) -> bool:
        return time.monotonic() >= self.paused_until

    def record(self, ok: bool) -> None:
        if ok:
            self.failures = 0
            return
        self.failures += 1
        if self.failures >= self.PAUSE_AFTER:
            self.paused_until = time.monotonic() + self.PAUSE_FOR
            self.failures = 0
            log.warning("Live dictation paused for %d minutes after repeated failures", self.PAUSE_FOR // 60)

    def add(self, d: LiveDictation) -> None:
        now = time.monotonic()
        for sid, old in list(self.sessions.items()):
            if now - old.created > self.MAX_AGE:
                old.cancel()
                self.sessions.pop(sid, None)
        self.sessions[d.id] = d

    def get(self, sid: str) -> LiveDictation | None:
        return self.sessions.get(sid)

    def pop(self, sid: str) -> LiveDictation | None:
        return self.sessions.pop(sid, None)
