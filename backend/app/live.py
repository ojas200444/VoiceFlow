"""Live (streaming) dictation: audio goes to Gemini while you speak, so the text is ready when you stop.

Uses Gemini's dedicated live speech-to-text model in SMART mode, which removes filler words,
resolves self-corrections and fixes punctuation.

What keeps it quick:
  * a connection to Google is opened ahead of time (`LiveService.keep_ready`), so a dictation
    doesn't start by waiting for one;
  * we say exactly when you stop talking (push-to-talk), so Google doesn't wait for a pause;
  * the result is returned the moment it arrives, before the connection is closed;
  * if Google is slow, the recording is also sent the ordinary way and the first answer wins.
"""
from __future__ import annotations

import array
import asyncio
import io
import logging
import time
import uuid
import wave
from collections.abc import Callable
from typing import Any

from google.genai import types

log = logging.getLogger("voiceflow.live")

RATE = 16000
PCM_MIME = f"audio/pcm;rate={RATE}"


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


# ------------------------------------------------------------------ audio helpers
def pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def trim_silence(pcm: bytes, pad: float = 0.35) -> bytes:
    """Cut quiet stretches at the start and end, so less has to be processed."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    win = RATE // 50  # 20 ms
    n = len(a) // win
    if n < 5:
        return pcm
    loud = []
    for i in range(n):
        part = a[i * win:(i + 1) * win:8]
        loud.append(sum(abs(x) for x in part) / len(part))
    floor = sorted(loud)[n // 10]
    limit = min(400.0, max(150.0, floor * 3))
    idx = [i for i, v in enumerate(loud) if v > limit]
    if not idx:
        return pcm
    keep = int(pad * RATE)
    start, end = max(0, idx[0] * win - keep), min(len(a), (idx[-1] + 1) * win + keep)
    return a[start:end].tobytes()


# ------------------------------------------------------------------ connection
class LiveConnection:
    """One open Live API session. Created ahead of time, used for exactly one dictation."""

    def __init__(self, connect: Callable[[], Any], model: str, key: tuple):
        self.model, self.key = model, key
        self.opened_at = time.time()  # wall clock on purpose: keeps counting while the laptop sleeps
        self.session: Any = None
        self.error: BaseException | None = None
        self.ready = asyncio.Event()    # connected (or failed)
        self.closed = asyncio.Event()   # Google or we closed it
        self.on_message: Callable[[Any], None] = lambda _m: None
        self._release = asyncio.Event()
        self._connect = connect
        self._task = asyncio.create_task(self._run())

    @property
    def usable(self) -> bool:
        return not self.closed.is_set() and self.error is None

    async def _run(self) -> None:
        try:
            async with self._connect() as session:
                self.session = session
                self.ready.set()
                reader = asyncio.create_task(self._read(session))
                waiter = asyncio.create_task(self._release.wait())
                try:
                    await asyncio.wait({reader, waiter}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    self.closed.set()  # before the (slow) goodbye with the server
                    waiter.cancel()
                    if reader.done() and not reader.cancelled() and reader.exception():
                        self.error = reader.exception()
                    reader.cancel()
        except asyncio.CancelledError:
            pass
        except Exception as err:  # noqa: BLE001 — reported to whoever uses the connection
            self.error = err
        finally:
            self.ready.set()
            self.closed.set()

    async def _read(self, session) -> None:
        while True:
            got = False
            async for msg in session.receive():  # one "turn" at a time; loop for the next
                got = True
                self.on_message(msg)
            if not got:  # connection closed
                return

    def close(self) -> None:
        """Doesn't wait: closing politely takes a network round trip nobody should wait for."""
        self._release.set()


# ------------------------------------------------------------------- dictation
class LiveDictation:
    """One dictation streamed over one Live API session."""

    FINAL_TIMEOUT = 8.0   # stop waiting for the live text this long after you stop…
    PER_MINUTE = 2.0      # …plus this much per minute of speech
    SETTLE = 0.25         # older model only: more pieces may follow the last one

    def __init__(self, get_connection: Callable[[bool], LiveConnection], on_done: Callable[[], None] = lambda: None):
        self.id = uuid.uuid4().hex
        self.created = time.monotonic()
        self.pcm = bytearray()          # everything you said, for the backup path
        self.text = ""
        self.interim = ""
        self.error: BaseException | None = None
        self.ended_at: float | None = None
        self.preconnected = False
        self.timing: dict[str, float] = {}
        self._get = get_connection
        self._on_done = on_done
        self._wake = asyncio.Event()
        self._news = asyncio.Event()
        self._final_after_end = 0.0
        self._turn_complete = False
        self._done = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    # ------------------------------------------------------------------ public
    def push(self, pcm: bytes) -> None:
        if self.ended_at is None and pcm:
            self.pcm += pcm
            self._wake.set()

    @property
    def seconds(self) -> float:
        return len(self.pcm) / 2 / RATE

    def end(self) -> None:
        if self.ended_at is None:
            self.ended_at = time.monotonic()
            self._wake.set()

    async def finish(self) -> str:
        """Stop sending and return the finished text. Raises if the live path failed."""
        self.end()
        await self._done.wait()
        if self.error:
            raise RuntimeError(f"live transcription failed: {self.error}") from self.error
        return self.text.strip()

    def cancel(self) -> None:
        self.ended_at = self.ended_at or time.monotonic()
        self._task.cancel()

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    # ---------------------------------------------------------------- internals
    async def _run(self) -> None:
        try:
            try:
                await self._attempt(fresh=False)
            except Exception as err:  # noqa: BLE001
                if not self.preconnected:
                    raise
                # The connection opened earlier had gone stale: replay what was said on a new one.
                log.info("Ready-made connection was stale (%s); reconnecting", err)
                self.text, self.interim, self._final_after_end, self._turn_complete = "", "", 0.0, False
                await self._attempt(fresh=True)
        except asyncio.CancelledError:
            self.error = self.error or RuntimeError("cancelled")
        except Exception as err:  # noqa: BLE001 — reported to the caller, who falls back
            log.warning("Live dictation error: %s", err)
            self.error = err
        finally:
            self._done.set()
            self._on_done()

    async def _attempt(self, fresh: bool) -> None:
        t0 = time.monotonic()
        conn = self._get(fresh)
        self.preconnected = conn.ready.is_set() and conn.usable
        conn.on_message = lambda msg: self._handle(msg, conn.model)
        try:
            await conn.ready.wait()
            if conn.error or conn.session is None:
                raise conn.error or RuntimeError("could not connect")
            self.timing["connect"] = round(time.monotonic() - t0, 3)
            s = conn.session
            await s.send_realtime_input(activity_start=types.ActivityStart())
            sent = 0
            while True:
                self._wake.clear()
                while sent < len(self.pcm):  # in ~100 ms pieces; catches up quickly after a late start
                    piece = bytes(self.pcm[sent:sent + 3200])
                    await s.send_realtime_input(audio=types.Blob(data=piece, mime_type=PCM_MIME))
                    sent += len(piece)
                if self.ended_at is not None and sent >= len(self.pcm):
                    break
                await self._wake.wait()
            await s.send_realtime_input(activity_end=types.ActivityEnd())
            await self._wait_for_final(conn)
        finally:
            conn.close()

    def _handle(self, msg, model: str) -> None:
        sc = getattr(msg, "server_content", None)
        if not sc:
            return
        if sc.interim_input_transcription and sc.interim_input_transcription.text:
            self.interim = sc.interim_input_transcription.text
        if sc.input_transcription is not None:
            new = sc.input_transcription.text or ""
            if replaces_previous(model):
                self.text = new  # each final holds everything said so far
            else:
                self.text = f"{self.text.strip()} {new.strip()}".strip()
            self.interim = ""
            if self.ended_at is not None:
                self._final_after_end = time.monotonic()
            self._news.set()
        if sc.turn_complete and self.ended_at is not None:
            self._turn_complete = True
            self._news.set()

    async def _wait_for_final(self, conn: LiveConnection) -> None:
        t0 = time.monotonic()
        limit = self.FINAL_TIMEOUT + self.PER_MINUTE * self.seconds / 60
        try:
            while True:
                left = limit - (time.monotonic() - t0)
                if self._turn_complete and (self.text or not self.interim):
                    return
                if self._final_after_end:
                    if replaces_previous(conn.model):
                        return
                    left = self.SETTLE - (time.monotonic() - self._final_after_end)
                    if left <= 0:
                        return
                elif left <= 0:
                    raise RuntimeError("no text came back in time")
                if conn.closed.is_set():
                    if self.text:
                        return
                    raise conn.error or RuntimeError("connection closed before the text was finished")
                self._news.clear()
                waits = {asyncio.create_task(self._news.wait()), asyncio.create_task(conn.closed.wait())}
                try:
                    await asyncio.wait(waits, timeout=max(0.01, left), return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waits:
                        w.cancel()
        finally:
            self.timing["google"] = round(time.monotonic() - t0, 3)


def replaces_previous(model: str) -> bool:
    """gemini-transcribe-live-1 sends the whole text so far each time (replace what we have);
    the older 3.5 model sends pieces (append)."""
    return not model.startswith("gemini-3.5")


# --------------------------------------------------------------------- service
class LiveService:
    """Hands out Live API connections, keeping one open and waiting while you're dictating regularly.

    After two failures in a row, live dictation pauses for a few minutes (the recording is sent
    the ordinary way meanwhile) so a Google outage doesn't add a wait to every dictation.
    """

    KEEP_READY_FOR = 15 * 60   # keep a connection waiting this long after your last dictation
    MAX_IDLE_AGE = 4 * 60      # Google ends sessions at 10 minutes; leave room for a long dictation
    MAX_AGE = 15 * 60
    PAUSE_AFTER = 2
    PAUSE_FOR = 5 * 60

    def __init__(self, connect: Callable[[str, list[str]], Any] | None = None, models: list[str] | None = None):
        self.connect = connect
        self.models = models or ["live"]
        self.sessions: dict[str, LiveDictation] = {}
        self.vocabulary: list[str] = []
        self.failures = 0
        self.paused_until = 0.0
        self.last_used = 0.0
        self.last_error = ""
        self._spare: LiveConnection | None = None
        self._keeper: asyncio.Task | None = None
        self._nudge = asyncio.Event()   # you just dictated: don't sit out the pause after a failure

    # -- availability --------------------------------------------------------
    @property
    def available(self) -> bool:
        return self.connect is not None and time.monotonic() >= self.paused_until

    def state(self) -> dict:
        """For Settings: is instant dictation actually working?"""
        ready = bool(self._spare and self._spare.ready.is_set() and self._spare.usable)
        return {"on": self.connect is not None, "ready": ready, "problem": "" if ready else self.last_error,
                "model": self.models[0]}

    def record(self, ok: bool, error: str = "") -> None:
        if ok:
            self.failures, self.last_error = 0, ""
            return
        self.last_error = error[:300]
        if self._switch_model(error):
            return
        self.failures += 1
        if self.failures >= self.PAUSE_AFTER:
            self.paused_until = time.monotonic() + self.PAUSE_FOR
            self.failures = 0
            self._drop_spare()
            log.warning("Live dictation paused for %d minutes after repeated failures", self.PAUSE_FOR // 60)

    def _switch_model(self, error: str) -> bool:
        """The preferred model isn't offered to this key → use the previous one from now on."""
        missing = any(k in error.lower() for k in ("not found", "404", "1008", "not supported", "permission"))
        if not missing or len(self.models) < 2:
            return False
        log.warning("%s isn't available (%s); switching to %s", self.models[0], error[:120], self.models[1])
        self.models.pop(0)
        self.failures = 0
        self._drop_spare()
        return True

    # -- connections -----------------------------------------------------------
    def _open(self) -> LiveConnection:
        model, vocab = self.models[0], list(self.vocabulary)
        return LiveConnection(lambda: self.connect(model, vocab), model, (model, tuple(vocab)))

    def _drop_spare(self) -> None:
        if self._spare:
            self._spare.close()
            self._spare = None

    def _fresh_enough(self, c: LiveConnection) -> bool:
        return (c.usable and time.time() - c.opened_at < self.MAX_IDLE_AGE
                and c.key == (self.models[0], tuple(self.vocabulary)))

    def take(self, fresh: bool = False) -> LiveConnection:
        spare, self._spare = self._spare, None
        if spare and not fresh and self._fresh_enough(spare):
            return spare
        if spare:
            spare.close()
        return self._open()

    def keep_ready(self, vocabulary: list[str] | None = None) -> None:
        """Have a connection open and waiting for the next dictation."""
        if vocabulary is not None:
            self.vocabulary = vocabulary
        self.last_used = time.time()
        self._nudge.set()
        if self.connect and (self._keeper is None or self._keeper.done()):
            self._keeper = asyncio.create_task(self._keep())

    async def _keep(self) -> None:
        while time.time() - self.last_used < self.KEEP_READY_FOR:
            if self.available and not self.sessions:
                if self._spare and not self._fresh_enough(self._spare):
                    self._drop_spare()
                if self._spare is None:
                    self._spare = self._open()
                    await self._spare.ready.wait()
                    if self._spare and self._spare.error:
                        err, self._spare = str(self._spare.error), None
                        self.last_error = err[:300]
                        log.info("Couldn't pre-connect: %s", err)  # offline, asleep…: just try again later
                        if not self._switch_model(err):
                            self._nudge.clear()
                            try:
                                await asyncio.wait_for(self._nudge.wait(), 15)
                            except TimeoutError:
                                pass
                    elif self._spare:
                        self.last_error = ""
            await asyncio.sleep(0.5)
        self._drop_spare()

    # -- dictations --------------------------------------------------------------
    def start(self) -> LiveDictation:
        now = time.monotonic()
        for sid, old in list(self.sessions.items()):  # abandoned ones
            if now - old.created > self.MAX_AGE:
                old.cancel()
                self.sessions.pop(sid, None)
        d = LiveDictation(self.take)
        self.sessions[d.id] = d
        self.last_used = time.time()
        return d

    def get(self, sid: str) -> LiveDictation | None:
        return self.sessions.get(sid)

    def pop(self, sid: str) -> LiveDictation | None:
        return self.sessions.pop(sid, None)

    def shutdown(self) -> None:
        if self._keeper:
            self._keeper.cancel()
        self._drop_spare()
