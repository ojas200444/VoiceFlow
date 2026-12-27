"""Meeting notes in the desktop app: record a call (you + the others) and hand it to the backend.

`CallRecorder` mixes your microphone with what the computer is playing into one small MP3. The
file is written as the call goes on, so nothing is lost if the app or the Mac stops suddenly:
unfinished recordings are picked up the next time VoiceFlow starts.

`RunningTranscript` sends the call to be transcribed in parts while it's still going on. When it
ends only the last bit and the minutes are left, so they're ready soon after. If any part fails,
the whole recording is uploaded and transcribed the ordinary way instead.

`NotesController` is the logic behind the card at the bottom of the screen:
    call starts → "Take notes?" → recording timer → "Writing your notes…" → "Notes are ready"
"""
from __future__ import annotations

import io
import json
import logging
import platform
import queue
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import requests
from speech import speech_seconds

log = logging.getLogger("voiceflow.notes")

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"
RATE = 16000


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


# --------------------------------------------------------------- sound of the call
class Resampler:
    """Any rate / any channels, 16-bit → 16 kHz mono, piece by piece."""

    def __init__(self, rate: int, channels: int):
        self.channels, self.step = channels, rate / RATE
        self.width = max(1, round(self.step))   # average neighbours first, so high tones don't alias
        self.tail = np.zeros(0, dtype=np.float32)
        self.pos = 0.0

    def __call__(self, data: bytes) -> np.ndarray:
        x = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        x = x[: x.size // self.channels * self.channels].reshape(-1, self.channels).mean(axis=1)
        x = np.concatenate([self.tail, x])
        usable = x.size - self.width
        if usable <= self.pos:
            self.tail = x
            return np.zeros(0, dtype=np.int16)
        smooth = np.convolve(x, np.ones(self.width, dtype=np.float32) / self.width, mode="valid")
        at = np.arange(self.pos, usable, self.step)
        out = np.interp(at, np.arange(smooth.size), smooth)
        nxt = at[-1] + self.step
        cut = min(int(nxt), x.size)
        self.tail, self.pos = x[cut:], nxt - cut
        return np.clip(out, -32768, 32767).astype(np.int16)


class MacSystemAudio:
    """The other people on the call, through the small helper program (macOS 14.2+)."""

    def __init__(self, helper: Path, on_audio: Callable[[np.ndarray], None]):
        self.helper, self.on_audio = helper, on_audio
        self.proc: subprocess.Popen | None = None
        self.problem = ""
        self.ready = False   # stays False while macOS shows its permission question

    def start(self) -> None:
        self.ready = False
        self.proc = subprocess.Popen([str(self.helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="call-audio").start()
        threading.Thread(target=self._messages, args=(self.proc,), daemon=True).start()

    def _read(self, proc) -> None:
        while chunk := proc.stdout.read(3200):
            if proc is self.proc:
                self.on_audio(np.frombuffer(chunk[: len(chunk) // 2 * 2], dtype=np.int16))

    def _messages(self, proc) -> None:
        for line in proc.stderr:
            text = line.decode("utf-8", "replace").strip()
            if text == "READY" and proc is self.proc:
                self.ready = True
            elif text.startswith("ERROR"):
                self.problem = text[6:]
                log.warning("Call audio: %s", self.problem)

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if not proc:
            return
        try:
            proc.stdin.close()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            proc.kill()

    def restart(self) -> None:
        self.stop()
        self.start()


class WindowsSystemAudio:
    """The other people on the call, from Windows' own loopback of the speakers."""

    def __init__(self, on_audio: Callable[[np.ndarray], None]):
        self.on_audio, self.problem = on_audio, ""
        self.pa = self.stream = None

    def start(self) -> None:
        import pyaudiowpatch as pyaudio

        self.pa = pyaudio.PyAudio()
        dev = self.pa.get_default_wasapi_loopback()
        channels, rate = int(dev["maxInputChannels"]), int(dev["defaultSampleRate"])
        convert = Resampler(rate, channels)

        def callback(data, *_):
            self.on_audio(convert(data))
            return None, pyaudio.paContinue
        self.stream = self.pa.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                                   input_device_index=dev["index"], frames_per_buffer=rate // 20,
                                   stream_callback=callback)

    def stop(self) -> None:
        stream, pa, self.stream, self.pa = self.stream, self.pa, None, None
        try:
            if stream:
                stream.stop_stream()
                stream.close()
            if pa:
                pa.terminate()
        except Exception as err:  # noqa: BLE001
            log.debug("Closing call audio: %s", err)

    def restart(self) -> None:
        self.stop()
        self.start()


class Track:
    """Audio waiting to be mixed. Fills gaps with silence and drops what has piled up."""

    MAX_BEHIND = int(1.5 * RATE)
    KEEP = int(0.3 * RATE)

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.parts: list[np.ndarray] = []
        self.size = 0
        self.level = 0.0
        self.heard = False      # anything other than digital silence, ever
        self.last = 0.0         # when audio last arrived
        self.last_sound = time.monotonic()   # when it was last more than background noise

    def add(self, x: np.ndarray) -> None:
        if not x.size:
            return
        peak = int(np.abs(x.astype(np.int32)).max())
        with self.lock:
            self.parts.append(x)
            self.size += x.size
            self.level = min(1.0, (peak / 12000) ** 0.7)
            self.heard = self.heard or peak > 40
            self.last = time.monotonic()
            if peak > 900:
                self.last_sound = self.last

    def take(self, n: int) -> np.ndarray:
        with self.lock:
            joined = np.concatenate(self.parts) if self.parts else np.zeros(0, dtype=np.int16)
            if joined.size > n + self.MAX_BEHIND:   # it ran ahead (or was held up): catch up
                joined = joined[joined.size - n - self.KEEP:]
            out, rest = joined[:n], joined[n:]
            self.parts, self.size = ([rest] if rest.size else []), rest.size
        return np.concatenate([out, np.zeros(n - out.size, dtype=np.int16)]) if out.size < n else out


def as_mp3(samples: np.ndarray) -> bytes:
    import soundfile as sf

    buf = io.BytesIO()
    with sf.SoundFile(buf, "w", samplerate=RATE, channels=1, format="MP3", subtype="MPEG_LAYER_III",
                      compression_level=0.85, bitrate_mode="CONSTANT") as f:
        for i in range(0, samples.size, RATE * 30):
            f.write(samples[i:i + RATE * 30])
    return buf.getvalue()


class RunningTranscript:
    """Transcribes a meeting part by part, in order, in the background."""

    TRIES = 6

    def __init__(self, send: Callable[..., str]):
        self.send = send                  # send(mp3, offset=…, before=…, you=…) → text
        self.texts: list[str] = []
        self.failed = False
        self._parts: queue.Queue = queue.Queue()
        self._ending = threading.Event()
        self._done = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="transcript").start()

    def add(self, samples: np.ndarray, offset: float, you: str) -> None:
        self._parts.put((samples, offset, you))

    def _run(self) -> None:
        while (part := self._parts.get()) is not None:
            samples, offset, you = part
            if self.failed or not speech_seconds(samples):
                continue  # silence: nothing to transcribe
            for attempt in range(self.TRIES):
                t0 = time.monotonic()
                try:
                    text = self.send(as_mp3(samples), offset=offset, before="\n".join(self.texts)[-6000:], you=you).strip()
                    if text:
                        self.texts.append(text)
                    log.info("Transcribed %s–%s in %.1fs", clock(offset), clock(offset + samples.size / RATE), time.monotonic() - t0)
                    break
                except Exception as err:  # noqa: BLE001
                    log.warning("Part at %s not transcribed yet: %s", clock(offset), err)
                    # plenty of time during the meeting; once it's over the ordinary way is the better bet
                    if attempt == self.TRIES - 1 or self._ending.wait(min(60, 5 * 2 ** attempt)):
                        self.failed = True
                        break
        self._done.set()

    def cancel(self) -> None:
        """Discarded or too short: send nothing more."""
        self.failed = True
        self._parts.put(None)
        self._ending.set()

    def finish(self, timeout: float) -> str | None:
        """The whole transcript, or None if any of it is missing."""
        self._parts.put(None)
        self._ending.set()
        if not self._done.wait(timeout) or self.failed:
            return None
        return "\n".join(self.texts).strip() or None


class CallRecorder:
    """Microphone + call audio → one MP3 (about 14 MB an hour)."""

    LAG = 0.4   # both sources get this long to deliver before their part is mixed
    PART = 240          # transcribe in parts of about this many seconds, cut where nobody is talking…
    PART_MAX = 330      # …but no longer than this
    PART_MIN = 15       # when it looks like the call just ended, anything from this length on is sent already

    def __init__(self, folder: Path, system_audio: Callable[[Callable], object] | None, audio_lock=None,
                 dictating: Callable[[], bool] = lambda: False, transcribe: Callable[..., str] | None = None):
        self._transcribe = transcribe
        self.transcript: RunningTranscript | None = None
        self._part: list[np.ndarray] = []
        self._part_at = 0        # where the current part starts, in samples
        self._you: list[tuple[float, bool]] = []   # (time, was it you talking?)
        self._cut_now = threading.Event()
        self.folder, self._system, self._dictating = folder, system_audio, dictating
        self.lock = audio_lock or threading.Lock()   # opening devices takes turns with dictation
        self.mic, self.call = Track(), Track()
        self.system = None
        self.stream = None
        self.path: Path | None = None
        self.meta: dict = {}
        self.started = 0.0
        self.written = 0
        self.error = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- control ------------------------------------------------------------------
    def start(self, meta: dict) -> None:
        import soundfile as sf

        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / f"call-{time.strftime('%Y%m%d-%H%M%S')}.mp3"
        self.meta = {"title": "", "attendees": "", "template": "standard_mom", "bookmarks": [],
                     "started_at": time.time(), **meta}
        self._open_mic()     # without a microphone there is nothing to record: let the error out
        self.file = sf.SoundFile(str(self.path), "w", samplerate=RATE, channels=1, format="MP3",
                                 subtype="MPEG_LAYER_III", compression_level=0.85, bitrate_mode="CONSTANT")
        self._save_meta()
        if self._transcribe:
            who = self.meta["attendees"]
            self.transcript = RunningTranscript(lambda mp3, **k: self._transcribe(mp3, attendees=who, **k))
        self.started = time.monotonic()
        if self._system:
            try:
                self.system = self._system(self.call.add)
                self.system.start()
            except Exception as err:  # noqa: BLE001 — your own voice is still worth recording
                log.warning("Can't record the other people on the call: %s", err)
                self.error = str(err)
                self.system = None
        self._thread = threading.Thread(target=self._mix, daemon=True, name="call-mix")
        self._thread.start()

    def _open_mic(self, look_again: bool = False) -> None:
        import sounddevice as sd

        def callback(data, *_):
            self.mic.add(data[:, 0].copy())
        with self.lock:
            if look_again and not self._dictating():  # refresh the list of microphones
                sd._terminate()
                sd._initialize()
            self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=RATE // 10,
                                         callback=callback)
            self.stream.start()
        self.mic.last = time.monotonic()

    def _close_mic(self) -> None:
        stream, self.stream = self.stream, None
        if stream:
            with self.lock:
                try:
                    stream.stop()
                    stream.close()
                except Exception as err:  # noqa: BLE001
                    log.debug("Closing the microphone: %s", err)

    def _save_meta(self) -> None:
        if self.path:
            self.path.with_suffix(".json").write_text(json.dumps(self.meta), encoding="utf-8")

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started if self.started else 0.0

    @property
    def only_you(self) -> bool:
        """Nothing from the other side yet, long enough that something is probably wrong."""
        return self.system is None or (not self.call.heard and self.elapsed > 40)

    @property
    def silent_for(self) -> float:
        """Seconds since anyone on either side made a sound."""
        return time.monotonic() - max(self.mic.last_sound, self.call.last_sound)

    def mark(self, note: str = "") -> None:
        self.meta["bookmarks"].append({"t": round(self.elapsed, 1), "note": note})
        self._save_meta()

    def stop(self) -> Path:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._close_mic()
        if self.system:
            self.system.stop()
        self.file.close()
        self.meta["duration"] = round(self.written / RATE, 1)
        self._save_meta()
        return self.path

    def discard(self) -> None:
        if self.transcript:
            self.transcript.cancel()
        path = self.stop()
        forget(path)

    # -- mixing -------------------------------------------------------------------
    def _write_until(self, due: int) -> None:
        n = due - self.written
        if n <= 0:
            return
        mine, theirs = self.mic.take(n), self.call.take(n)
        mixed = np.clip(mine.astype(np.int32) + theirs, -32768, 32767).astype(np.int16)
        self.file.write(mixed)
        self.written = due
        if self.transcript:
            loud = [float(np.sqrt(np.mean(np.square(x.astype(np.float32))))) for x in (mine, theirs, mixed)]
            self._part.append(mixed)
            self._you.append(((due - n - self._part_at) / RATE, loud[0] > 200 and loud[0] > 0.8 * loud[1]))
            length = (due - self._part_at) / RATE
            if (length >= self.PART_MAX or (length >= self.PART and loud[2] < 150)
                    or (self._cut_now.is_set() and length >= self.PART_MIN)):
                self._cut()
            self._cut_now.clear()

    def probably_over(self) -> None:
        """The call seems to have ended: send what's there, so it's transcribed by the time we're sure."""
        self._cut_now.set()

    def _cut(self) -> None:
        if not self._part:
            return
        samples, self._part = np.concatenate(self._part), []
        self.transcript.add(samples, self._part_at / RATE, self._when_you_spoke() if self.call.heard else "")
        self._part_at += samples.size
        self._you = []

    def _when_you_spoke(self) -> str:
        """"0:03–0:09, 0:31–0:40": helps to tell you from the others."""
        spans: list[list[float]] = []
        for t, you in self._you:
            if you and spans and t - spans[-1][1] < 1.2:
                spans[-1][1] = t
            elif you:
                spans.append([t, t])
        return ", ".join(f"{clock(a)}–{clock(b + 1)}" for a, b in spans if b - a >= 0.6)[:900]

    def _mix(self) -> None:
        checked = restarts = 0
        while not self._stop.wait(0.2):
            try:
                self._write_until(int((self.elapsed - self.LAG) * RATE))
            except Exception as err:  # noqa: BLE001
                log.exception("Recording problem")
                self.error = str(err)
            if self.elapsed - checked < 5:
                continue
            checked = self.elapsed
            # A microphone that went away (headset unplugged): use the new default one.
            if time.monotonic() - self.mic.last > 5:
                log.info("The microphone went quiet; opening it again")
                try:
                    self._close_mic()
                    self._open_mic(look_again=True)
                except Exception as err:  # noqa: BLE001
                    self.mic.last = time.monotonic()
                    log.warning("Microphone: %s", err)
            # macOS asks for permission on first use; the sound only comes through after a restart.
            # (While the question is still on screen, leave it alone.)
            if (self.system and getattr(self.system, "ready", True) and not self.call.heard
                    and restarts < 6 and self.elapsed > 8):
                restarts += 1
                try:
                    self.system.restart()
                except Exception as err:  # noqa: BLE001
                    log.debug("Call audio: %s", err)
        self._write_until(int(self.elapsed * RATE))
        if self.transcript:
            self._cut()


def forget(path: Path) -> None:
    path.unlink(missing_ok=True)
    path.with_suffix(".json").unlink(missing_ok=True)


# ------------------------------------------------------------------- the card
class NotesController:
    ASK_FOR = 120        # "has the call ended?" waits this long for an answer
    SILENCE = 60         # no answer, and nobody made a sound for this long: yes, it has
    OFFER_FOR = 40       # the "take notes?" card goes away by itself after this many seconds
    LONGEST = 4 * 3600

    def __init__(self, folder: Path, backend_url: Callable[[], str], token: Callable[[], str],
                 make_recorder: Callable[[], CallRecorder], open_page: Callable[[str], None],
                 enabled: Callable[[], bool] = lambda: True, changed: Callable[[], None] = lambda: None):
        self.folder, self.make_recorder, self.open_page = folder, make_recorder, open_page
        self.backend_url, self.token = backend_url, token
        self.enabled, self.changed = enabled, changed
        self.shortcut: Callable[[], str] = lambda: ""
        self.recorder: CallRecorder | None = None
        self.call: str | None = None         # the call going on right now, whether or not we take notes
        self._uploading: set[str] = set()
        self._offered: dict[str, float] = {}   # apps we already asked about during this call
        self.last_meeting: str | None = None
        self.problem = ""
        self._auto = False                   # recording a call: finish by itself when the call ends
        self._keep_going = False             # "has the call ended?" was answered with no
        self._card: dict | None = None
        self._until = 0.0
        self._lock = threading.RLock()
        self._jobs: queue.Queue = queue.Queue()
        threading.Thread(target=self._work, daemon=True, name="notes").start()

    # -- what's on screen ------------------------------------------------------------
    def card(self) -> dict | None:
        """Asked by the overlay many times a second."""
        with self._lock:
            if self._card:
                if time.monotonic() < self._until:
                    return self._card
                self._card = None
            r = self.recorder
            if r:
                warn = r.only_you
                return {"title": clock(r.elapsed) + (" · only your voice" if warn else ""), "compact": True,
                        "icon": "warn" if warn else "rec", "buttons": [("stop", "", "stop")]}
            return None

    def _show(self, card: dict, seconds: float) -> None:
        with self._lock:
            self._card, self._until = card, time.monotonic() + seconds

    def _show_when_free(self, card: dict, seconds: float) -> None:
        """News that can wait: never covers a question ("Take notes?") or a recording in progress."""
        for _ in range(3600):
            with self._lock:
                question = (self._card is not None and time.monotonic() < self._until
                            and any(b[0] in ("start", "stop") for b in self._card["buttons"]))
                if not question and self.recorder is None:
                    self._show(card, seconds)
                    return
            time.sleep(1)

    def _hide(self) -> None:
        with self._lock:
            self._card = None

    # -- from the call watcher ---------------------------------------------------------
    AGAIN_AFTER = 300    # same app: don't ask again this soon unless the call clearly ended

    def call_started(self, name: str) -> None:
        self.call = name
        self.changed()
        if self.recorder:
            if self.recorder.elapsed < 600:  # started recording first, then joined the call
                self._auto = True
            self._hide()  # "has the call ended?" — evidently not
            return
        asked = self._offered.get(name)
        log.info("Call noticed: %s", name)
        if not self.enabled() or (asked is not None and time.monotonic() - asked < self.AGAIN_AFTER):
            return
        self._offered[name] = time.monotonic()
        self._show({"title": "Phone or FaceTime call" if name.startswith("FaceTime or") else f"{name} call",
                    "sub": f"Take notes? Or press {self.shortcut()}" if self.shortcut() else "Take notes of this call?",
                    "icon": "mic",
                    "buttons": [("start", "Take notes", "primary"), ("dismiss", "", "close")]}, self.OFFER_FOR)

    def call_lull(self) -> None:
        """Nobody's microphone or sound for a few seconds: get a head start on the transcript."""
        r = self.recorder
        if r and self._auto:
            r.probably_over()

    def call_quiet(self, name: str, sure: bool = True) -> None:
        if not sure:
            self.call = None
            self.changed()
        if self.recorder and self._auto:
            self._show({"title": "Has the call ended?", "sub": f"{clock(self.recorder.elapsed)} recorded", "icon": "rec",
                        "buttons": [("stop", "Write notes", "primary"), ("dismiss", "Keep going", "plain")]}, self.ASK_FOR)
            self._keep_going = False
            if not sure:
                threading.Thread(target=self._finish_if_silent, args=(self.recorder,), daemon=True).start()
        elif name in self._offered:
            self._offered[name] = time.monotonic()

    def _finish_if_silent(self, r) -> None:
        """Windows couldn't tell whether the call is over and nobody answered. Once it has been silent
        for a while it is, so the notes get written instead of recording an empty room for hours."""
        time.sleep(self.ASK_FOR)
        while self.recorder is r and self._auto and self.call is None and not self._keep_going:
            if r.silent_for >= self.SILENCE:
                log.info("Silent since the call: finishing the notes")
                self.do("stop")
                return
            time.sleep(min(5.0, self.SILENCE))

    def call_ended(self, name: str) -> None:
        self.call = None
        self._offered.pop(name, None)
        self.changed()
        log.info("Call over: %s", name)
        if self.recorder and self._auto:
            self.do("stop")
        elif not self.recorder and self._card and any(b[0] == "start" for b in self._card["buttons"]):
            self._hide()

    # -- buttons (card, tray and the Record page) -------------------------------------------
    def do(self, action: str, **details) -> None:
        self._jobs.put((action, details))

    def _work(self) -> None:
        while True:
            action, details = self._jobs.get()
            try:
                getattr(self, "_do_" + action)(**details)
            except Exception as err:  # noqa: BLE001
                log.exception("Notes: %s failed", action)
                self.problem = str(err)
                self._show({"title": "Something went wrong", "sub": str(err)[:60], "icon": "warn",
                            "buttons": [("dismiss", "", "close")]}, 10)

    def _do_toggle(self) -> None:
        """The keyboard shortcut."""
        if self.recorder:
            self._do_stop()
        else:
            self._do_start()

    def _do_dismiss(self) -> None:
        self._keep_going = True
        self._hide()

    def _do_start(self, **meta) -> None:
        if self.recorder:
            return
        self._hide()
        self.problem = ""
        r = self.make_recorder()
        try:
            r.start(meta)
        except Exception as err:  # noqa: BLE001
            log.exception("Couldn't start recording")
            self.problem = f"Couldn't use the microphone ({err})"
            self._show({"title": "Couldn't start recording", "sub": "Check VoiceFlow's Microphone permission",
                        "icon": "warn", "buttons": [("dismiss", "", "close")]}, 12)
            return
        self.recorder, self._auto = r, self.call is not None
        log.info("Taking notes%s", f" of the {self.call} call" if self.call else "")
        self.changed()
        limit = threading.Timer(self.LONGEST, lambda: self.recorder is r and self.do("stop"))
        limit.daemon = True
        limit.start()

    def _do_mark(self, note: str = "") -> None:
        if self.recorder:
            self.recorder.mark(note)

    def _do_discard(self) -> None:
        r, self.recorder = self.recorder, None
        self._hide()
        if r:
            r.discard()
            log.info("Recording discarded")
        self.changed()

    def _do_stop(self) -> None:
        r, self.recorder = self.recorder, None
        self._hide()
        if not r:
            return
        self._uploading.add(str(r.path))
        self.changed()
        path = r.stop()
        length = r.meta.get("duration", 0)
        log.info("Recorded %s", clock(length))
        if length < 5:
            if r.transcript:
                r.transcript.cancel()
            forget(path)
            self._show({"title": "Recording stopped", "sub": "Too short to make notes", "icon": "warn",
                        "buttons": [("dismiss", "", "close")]}, 4)
            self._uploading.discard(str(path))
            self.changed()
            return
        self._show({"title": "Writing your notes…", "sub": "You can carry on working", "icon": "mic",
                    "buttons": [("open", "Open", "plain"), ("dismiss", "", "close")]}, 12)
        self.last_meeting = None
        # in the background, so another call can be recorded straight away
        threading.Thread(target=self._hand_over, args=(path, r), daemon=True, name="notes-upload").start()

    def _hand_over(self, path: Path, r: CallRecorder) -> None:
        """Transcript if we have all of it, otherwise the recording."""
        t0 = time.monotonic()
        text = r.transcript.finish(90) if r.transcript else None
        if text:
            meta = r.meta
            try:
                with requests.Session() as http:
                    http.trust_env = False
                    resp = http.post(f"{self.backend_url()}/api/meetings/transcript", headers=self._headers(), timeout=60, json={
                        "transcript": text, **{k: meta.get(k) for k in ("title", "attendees", "template", "duration", "bookmarks")}})
                    resp.raise_for_status()
                self.last_meeting = resp.json().get("id")
                forget(path)
                self._uploading.discard(str(path))
                self.changed()
                log.info("Transcript ready %.1fs after the end; writing the minutes", time.monotonic() - t0)
                threading.Thread(target=self._tell_when_ready, args=(self.last_meeting,), daemon=True).start()
                return
            except Exception as err:  # noqa: BLE001
                log.warning("Couldn't save the transcript (%s); sending the recording", err)
        elif r.transcript:
            log.info("The transcript isn't complete; sending the whole recording instead")
        self.upload(path)

    def _do_open(self) -> None:
        self._hide()
        self.open_page(f"/meetings/{self.last_meeting}" if self.last_meeting else "/")

    # -- handing over to the backend ------------------------------------------------------
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token()}"}

    def transcribe_part(self, mp3: bytes, offset: float, before: str, you: str, attendees: str) -> str:
        with requests.Session() as http:
            http.trust_env = False
            r = http.post(f"{self.backend_url()}/api/meetings/part", headers=self._headers(), timeout=180,
                          files={"audio": ("part.mp3", mp3, "audio/mp3")},
                          data={"offset": round(offset, 1), "before": before, "you": you, "attendees": attendees})
            r.raise_for_status()
            return str(r.json().get("text") or "")

    def upload(self, path: Path) -> bool:
        self._uploading.add(str(path))
        self.changed()
        try:
            return self._upload(path)
        finally:
            self._uploading.discard(str(path))
            self.changed()

    def _upload(self, path: Path) -> bool:
        side = path.with_suffix(".json")
        meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
        with requests.Session() as http:
            http.trust_env = False
            try:
                with open(path, "rb") as f:
                    r = http.post(f"{self.backend_url()}/api/meetings", headers=self._headers(), timeout=600,
                                  files={"audio": (path.name, f, "audio/mp3")},
                                  data={"title": meta.get("title", ""), "attendees": meta.get("attendees", ""),
                                        "template": meta.get("template", "standard_mom"),
                                        "duration": meta.get("duration") or self._length(path),
                                        "bookmarks": json.dumps(meta.get("bookmarks", []))})
                if r.status_code == 400:
                    log.warning("Recording %s can't be used: %s", path.name, r.text[:200])
                    forget(path)
                    return False
                r.raise_for_status()
            except Exception as err:  # noqa: BLE001
                log.warning("Couldn't save the recording yet (%s); it's kept and tried again", err)
                self._show({"title": "Saved on this computer", "sub": "Will upload when you're back online", "icon": "warn",
                            "buttons": [("dismiss", "", "close")]}, 12)
                return False
        self.last_meeting = r.json().get("id")
        forget(path)
        threading.Thread(target=self._tell_when_ready, args=(self.last_meeting,), daemon=True).start()
        return True

    @staticmethod
    def _length(path: Path) -> float:
        try:
            import soundfile as sf
            return round(sf.info(str(path)).duration, 1)
        except Exception:  # noqa: BLE001
            return 0

    def _tell_when_ready(self, meeting_id: str, every: float = 2.5, tries: int = 1400) -> None:
        for _ in range(tries):
            time.sleep(every)
            try:
                m = requests.get(f"{self.backend_url()}/api/meetings/{meeting_id}", headers=self._headers(), timeout=20).json()
            except Exception:  # noqa: BLE001
                continue
            if m.get("status") == "completed":
                self.last_meeting = meeting_id
                title = str(m.get("title") or "")
                self._show_when_free({"title": "Your notes are ready", "sub": title[:42] + ("…" if len(title) > 42 else ""), "icon": "ok",
                            "buttons": [("open", "Open", "primary"), ("dismiss", "", "close")]}, 20)
                return
            if m.get("status") == "failed" and "by itself" not in str(m.get("error") or ""):
                self.last_meeting = meeting_id
                self._show_when_free({"title": "Notes need another try", "sub": "Your recording is safe", "icon": "warn",
                            "buttons": [("open", "Open", "primary"), ("dismiss", "", "close")]}, 20)
                return

    def start_recovery(self) -> None:
        """Upload recordings left over from a crash, a restart or being offline."""
        def loop():
            while True:
                for path in sorted(self.folder.glob("call-*.mp3")):
                    # a recording in progress is written to all the time; leave recent files alone
                    if str(path) in self._uploading or time.time() - path.stat().st_mtime < 120:
                        continue
                    if path.stat().st_size < 20_000:
                        forget(path)
                    else:
                        log.info("Picking up an unfinished recording: %s", path.name)
                        if not self.upload(path):
                            break
                time.sleep(300)
        threading.Thread(target=loop, daemon=True, name="notes-recovery").start()

    # -- for the Record page -------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self.recorder is not None or bool(self._uploading)

    def status(self) -> dict:
        r = self.recorder
        return {
            "state": "recording" if r else "saving" if self._uploading else "idle",
            "call": self.call, "elapsed": round(r.elapsed, 1) if r else 0,
            "mic": round(r.mic.level, 2) if r else 0, "others": round(r.call.level, 2) if r else 0,
            "only_you": bool(r and r.only_you), "bookmarks": r.meta["bookmarks"] if r else [],
            "last_meeting": self.last_meeting, "problem": self.problem,
        }
