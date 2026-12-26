"""Meeting notes in the desktop app: record a call (you + the others) and hand it to the backend.

`CallRecorder` mixes your microphone with what the computer is playing into one small MP3. The
file is written as the call goes on, so nothing is lost if the app or the Mac stops suddenly:
unfinished recordings are picked up the next time VoiceFlow starts.

`NotesController` is the logic behind the card at the bottom of the screen:
    call starts → "Take notes?" → recording timer → "Writing your notes…" → "Notes are ready"
"""
from __future__ import annotations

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

    def take(self, n: int) -> np.ndarray:
        with self.lock:
            joined = np.concatenate(self.parts) if self.parts else np.zeros(0, dtype=np.int16)
            if joined.size > n + self.MAX_BEHIND:   # it ran ahead (or was held up): catch up
                joined = joined[joined.size - n - self.KEEP:]
            out, rest = joined[:n], joined[n:]
            self.parts, self.size = ([rest] if rest.size else []), rest.size
        return np.concatenate([out, np.zeros(n - out.size, dtype=np.int16)]) if out.size < n else out


class CallRecorder:
    """Microphone + call audio → one MP3 (about 14 MB an hour)."""

    LAG = 0.4   # both sources get this long to deliver before their part is mixed

    def __init__(self, folder: Path, system_audio: Callable[[Callable], object] | None, audio_lock=None,
                 dictating: Callable[[], bool] = lambda: False):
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
        path = self.stop()
        forget(path)

    # -- mixing -------------------------------------------------------------------
    def _write_until(self, due: int) -> None:
        n = due - self.written
        if n <= 0:
            return
        mixed = self.mic.take(n).astype(np.int32) + self.call.take(n)
        self.file.write(np.clip(mixed, -32768, 32767).astype(np.int16))
        self.written = due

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


def forget(path: Path) -> None:
    path.unlink(missing_ok=True)
    path.with_suffix(".json").unlink(missing_ok=True)


# ------------------------------------------------------------------- the card
class NotesController:
    OFFER_FOR = 40       # the "take notes?" card goes away by itself after this many seconds
    LONGEST = 4 * 3600

    def __init__(self, folder: Path, backend_url: Callable[[], str], token: Callable[[], str],
                 make_recorder: Callable[[], CallRecorder], open_page: Callable[[str], None],
                 enabled: Callable[[], bool] = lambda: True, changed: Callable[[], None] = lambda: None):
        self.folder, self.make_recorder, self.open_page = folder, make_recorder, open_page
        self.backend_url, self.token = backend_url, token
        self.enabled, self.changed = enabled, changed
        self.recorder: CallRecorder | None = None
        self.call: str | None = None         # the call going on right now, whether or not we take notes
        self._uploading: set[str] = set()
        self._offered: dict[str, float] = {}   # apps we already asked about during this call
        self.last_meeting: str | None = None
        self.problem = ""
        self._auto = False                   # started from the pop-up: finish by itself when the call ends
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
            self._hide()  # "has the call ended?" — evidently not
            return
        asked = self._offered.get(name)
        log.info("Call noticed: %s", name)
        if not self.enabled() or (asked is not None and time.monotonic() - asked < self.AGAIN_AFTER):
            return
        self._offered[name] = time.monotonic()
        self._show({"title": "Phone or FaceTime call" if name.startswith("FaceTime or") else f"{name} call",
                    "sub": "Take notes of this call?", "icon": "mic",
                    "buttons": [("start", "Take notes", "primary"), ("dismiss", "", "close")]}, self.OFFER_FOR)

    def call_quiet(self, name: str, sure: bool = True) -> None:
        if not sure:
            self.call = None
            self.changed()
        if self.recorder and self._auto:
            self._show({"title": "Has the call ended?", "sub": f"{clock(self.recorder.elapsed)} recorded", "icon": "rec",
                        "buttons": [("stop", "Write notes", "primary"), ("dismiss", "Keep going", "plain")]}, 120)
        elif name in self._offered:
            self._offered[name] = time.monotonic()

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

    def _do_dismiss(self) -> None:
        self._hide()

    def _do_start(self, auto: bool = True, **meta) -> None:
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
        self.recorder, self._auto = r, auto and self.call is not None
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
            forget(path)
            self._uploading.discard(str(path))
            self.changed()
            return
        self._show({"title": "Writing your notes…", "sub": "Usually takes a few minutes", "icon": "mic",
                    "buttons": [("open", "Open", "plain"), ("dismiss", "", "close")]}, 12)
        self.last_meeting = None
        # in the background, so another call can be recorded straight away
        threading.Thread(target=self.upload, args=(path,), daemon=True, name="notes-upload").start()

    def _do_open(self) -> None:
        self._hide()
        self.open_page(f"/meetings/{self.last_meeting}" if self.last_meeting else "/")

    # -- handing over to the backend ------------------------------------------------------
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token()}"}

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

    def _tell_when_ready(self, meeting_id: str, every: float = 8, tries: int = 450) -> None:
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
