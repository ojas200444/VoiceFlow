"""VoiceFlow desktop helper — dictate into any app with a global hotkey.

Hold the hotkey and speak, release to paste.  Double-tap it for hands-free mode
(tap once more to finish).  Runs in the menu bar (macOS) / system tray (Windows).

    python listener.py              # uses config.yaml next to this file
"""
from __future__ import annotations

import io
import queue
import logging
import platform
import subprocess
import sys
import threading
import time
import wave
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pyperclip
import requests
import sounddevice as sd
import yaml
from PIL import Image, ImageDraw
from pynput import keyboard

from speech import speech_seconds

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"
HERE = Path(__file__).resolve().parent
DATA_DIR = Path.home() / ".voiceflow"
DATA_DIR.mkdir(exist_ok=True)

def _mac_read_keyboard_layout_on_main_thread() -> None:
    """pynput asks macOS for the keyboard layout (TSMGetInputSourceProperty) inside its listener
    thread. Recent macOS versions kill any app that does that off the main thread
    ("quit unexpectedly", EXC_BREAKPOINT). Read it once here — this module is imported on the
    main thread — and give pynput that copy instead. It's plain data (keyboard type + a copy of
    the layout bytes), so reusing it from another thread is safe."""
    if not IS_MAC:
        return
    import contextlib

    import pynput._util.darwin as util
    import pynput.keyboard._darwin as kb_darwin

    with util.keycode_context() as ctx:
        cached = ctx

    @contextlib.contextmanager
    def cached_context():
        yield cached

    util.keycode_context = cached_context
    kb_darwin.keycode_context = cached_context


_mac_read_keyboard_layout_on_main_thread()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(DATA_DIR / "voiceflow.log", encoding="utf-8")],
)
log = logging.getLogger("voiceflow")

DEFAULTS = {
    "backend_url": "http://localhost:8000",
    "access_token": "",
    "hotkey_mac": "fn",             # Fn / Globe key (or "alt_r" for Right Option)
    "hotkey_windows": "alt_r",      # Right Alt (AltGr on some keyboards)
    "tap_to_toggle": True,          # tap once to start, tap again to stop (holding still works)
    "double_tap_hands_free": True,  # only used when tap_to_toggle is off
    "paste": True,
    "restore_clipboard": True,
    "sounds": True,
    "max_seconds": 180,
    "sample_rate": 16000,
    "keep_mic_open": False,        # faster start, but the mic indicator stays on
    "dashboard_url": "",
    "overlay": True,               # floating pill at the bottom of the screen while dictating
    "meeting_hotkey": "both",      # record a meeting: "alt" (Option/Alt + M), "fn" (Fn + M, Mac), "both" or "off"
    "live": True,                  # stream audio while you talk so the text is ready when you stop
}


def load_config() -> dict:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "config.yaml"
    cfg = dict(DEFAULTS)
    if path.exists():
        cfg.update(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    else:
        log.warning("No config.yaml found at %s — using defaults", path)
    cfg["backend_url"] = cfg["backend_url"].rstrip("/")
    return cfg


# ---------------------------------------------------------------- active app
FRIENDLY = {
    "outlook": "Microsoft Outlook", "olk": "Microsoft Outlook", "winword": "Microsoft Word",
    "excel": "Microsoft Excel", "ms-teams": "Microsoft Teams", "teams": "Microsoft Teams",
    "code": "Visual Studio Code", "chrome": "Google Chrome", "msedge": "Microsoft Edge",
    "firefox": "Firefox", "whatsapp": "WhatsApp", "slack": "Slack", "cursor": "Cursor",
    "notion": "Notion", "brave": "Brave", "arc": "Arc", "windowsterminal": "Terminal",
}


def active_window() -> tuple[str | None, str | None]:
    """(app name, window title) of the foreground window. Never raises."""
    try:
        if IS_MAC:
            from AppKit import NSWorkspace  # type: ignore
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            name, pid = app.localizedName(), app.processIdentifier()
            title = None
            try:  # window titles need Screen Recording permission; fine without it
                import Quartz  # type: ignore
                opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
                for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
                    if w.get("kCGWindowOwnerPID") == pid and w.get("kCGWindowLayer") == 0:
                        title = w.get("kCGWindowName") or None
                        break
            except Exception:  # noqa: BLE001
                pass
            return name, title
        if IS_WIN:
            import ctypes
            from ctypes import wintypes

            import psutil

            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = psutil.Process(pid.value).name().rsplit(".", 1)[0]
            return FRIENDLY.get(exe.lower(), exe.title() if exe.islower() else exe), buf.value or None
    except Exception as err:  # noqa: BLE001
        log.debug("active window lookup failed: %s", err)
    return None, None


# --------------------------------------------------------------------- sound
def chime(kind: str, enabled: bool) -> None:
    if not enabled:
        return
    def play():
        try:
            if IS_MAC:
                f = {"start": "Tink", "stop": "Pop", "error": "Basso"}[kind]
                subprocess.run(["afplay", f"/System/Library/Sounds/{f}.aiff"], check=False)
            elif IS_WIN:
                import winsound
                winsound.MessageBeep({"start": 0x40, "stop": 0x0, "error": 0x10}[kind])
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=play, daemon=True).start()


# ----------------------------------------------------------------- clipboard
def clipboard_get() -> str | None:
    """The clipboard's text. On the Mac directly (the usual library starts a helper program)."""
    try:
        if IS_MAC:
            from AppKit import NSPasteboard, NSPasteboardTypeString  # type: ignore
            return NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
        return pyperclip.paste()
    except Exception:  # noqa: BLE001
        return None


def clipboard_set(text: str) -> None:
    if IS_MAC:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString  # type: ignore
            board = NSPasteboard.generalPasteboard()
            board.clearContents()
            if board.setString_forType_(text, NSPasteboardTypeString):
                return
        except Exception as err:  # noqa: BLE001
            log.debug("Direct clipboard failed: %s", err)
    pyperclip.copy(text)


# ------------------------------------------------------------------ recorder
class Recorder:
    def __init__(self, rate: int, keep_open: bool):
        self.rate = rate
        self.keep_open = keep_open
        self.frames: list[np.ndarray] = []
        self.recording = False
        self.stream: sd.InputStream | None = None
        self.started = 0.0
        self.level = 0.0
        self.sink = None  # called with raw PCM chunks while recording (live dictation)
        self._device = threading.Lock()  # opening and closing the microphone take turns
        if keep_open:
            self._open()

    def _open(self):
        self.stream = sd.InputStream(samplerate=self.rate, channels=1, dtype="int16", callback=self._cb)
        self.stream.start()

    def _cb(self, data, _frames, _time, _status):
        if self.recording:
            self.frames.append(data.copy())
            if self.sink:
                self.sink(data.tobytes())
            rms = float(np.sqrt(np.mean(np.square(data.astype(np.float32))))) if data.size else 0.0
            self.level = min(1.0, (rms / 4000) ** 0.6)

    def start(self):
        self.frames = []
        self.level = 0.0
        self.recording = True
        self.started = time.monotonic()
        if not self.keep_open:
            with self._device:
                self._open()

    def _close(self, stream) -> None:
        with self._device:
            try:
                stream.stop()
                stream.close()
            except Exception as err:  # noqa: BLE001
                log.debug("Closing the microphone: %s", err)

    def stop(self) -> tuple[bytes, float]:
        self.recording = False
        self.level = 0.0
        dur = time.monotonic() - self.started
        if not self.keep_open and self.stream:
            # closing takes 0.1–0.3 s; the text shouldn't wait for it
            stream, self.stream = self.stream, None
            threading.Thread(target=self._close, args=(stream,), daemon=True).start()
        audio = np.concatenate(self.frames) if self.frames else np.zeros((0, 1), dtype="int16")
        audio = self.trim_silence(audio, self.rate)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes(audio.tobytes())
        return buf.getvalue(), dur

    @staticmethod
    def trim_silence(audio: np.ndarray, rate: int, pad: float = 0.35) -> np.ndarray:
        """Cut quiet stretches at the start and end so less audio has to be sent and processed."""
        flat = audio.reshape(-1)
        win = max(1, rate // 50)  # 20 ms windows
        n = flat.size // win
        if n < 5:
            return audio
        loud = np.abs(flat[: n * win].astype(np.int32)).reshape(n, win).mean(axis=1)
        threshold = min(400.0, max(150.0, float(np.percentile(loud, 10)) * 3))
        idx = np.nonzero(loud > threshold)[0]
        if idx.size == 0:
            return audio
        keep = int(pad * rate)
        start = max(0, idx[0] * win - keep)
        end = min(flat.size, (idx[-1] + 1) * win + keep)
        return audio[start:end]

    @staticmethod
    def speech(wav: bytes, rate: int) -> float:
        """Seconds of actual talking in the recording."""
        return speech_seconds(np.frombuffer(wav[44:], dtype="int16"), rate)


# -------------------------------------------------------------------- hotkey
def parse_hotkey(spec: str) -> set[str]:
    aliases = {"option": "alt", "opt": "alt", "control": "ctrl", "command": "cmd", "win": "cmd", "super": "cmd",
               "right_option": "alt_r", "right_alt": "alt_r", "right_ctrl": "ctrl_r", "right_cmd": "cmd_r",
               "left_option": "alt_l", "left_alt": "alt_l", "left_ctrl": "ctrl_l", "left_cmd": "cmd_l"}
    return {aliases.get(p.strip().lower(), p.strip().lower()) for p in spec.split("+") if p.strip()}


def key_name(key) -> str:
    if isinstance(key, keyboard.Key):
        n = key.name
        if n == "alt_gr":
            return "alt_r"  # Right Alt shows up as AltGr on many layouts
        if n in ("alt", "ctrl", "shift", "cmd"):
            return n + "_l"  # macOS reports the left-hand modifiers without a side
        return n
    if isinstance(key, keyboard.KeyCode):
        if key.char:
            return key.char.lower()
        if key.vk:
            return f"vk{key.vk}"
    return str(key)


def key_code(key) -> int | None:
    """Which physical key it is. Unlike its name, this is the same when it goes down and when it comes up."""
    vk = getattr(key, "vk", None)
    return vk if vk is not None else getattr(getattr(key, "value", None), "vk", None)


def in_combo(name: str, combo: set[str]) -> bool:
    """Is this pressed key part of the hotkey? ("ctrl_l" counts for a generic "ctrl")."""
    return name in combo or any(
        c in ("alt", "ctrl", "shift", "cmd") and name.startswith(c + "_") for c in combo)


def matches(pressed: set[str], combo: set[str]) -> bool:
    for k in combo:
        if k in pressed:
            continue
        # a generic modifier ("alt") matches either side ("alt_l"/"alt_r")
        if k in ("alt", "ctrl", "shift", "cmd") and any(p.startswith(k + "_") for p in pressed):
            continue
        return False
    return True


TAP_DISABLED = (0xFFFFFFFE, 0xFFFFFFFF)  # macOS: kCGEventTapDisabledByTimeout / ByUserInput


class LiveStream:
    """Sends microphone audio to the backend while you talk (live dictation).

    finish() returns the finished text, or None when live isn't available or something went
    wrong — the caller then sends the full recording the usual way, so nothing is ever lost.
    """

    CHUNK = 3200  # bytes = 100 ms of 16 kHz 16-bit mono

    def __init__(self, backend_url: str, headers):
        self.base = backend_url
        self.http = requests.Session()
        self.http.trust_env = False  # it's this computer: never look for a proxy
        self.http.headers.update(headers)
        self.timing: dict = {}
        self.problem = ""
        self.q: queue.Queue[bytes | None] = queue.Queue()
        self.sid: str | None = None
        self.failed = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="live-stream")
        self.thread.start()

    def feed(self, pcm: bytes) -> None:
        self.q.put(pcm)

    def _post(self, path: str, **kw):
        return self.http.post(f"{self.base}/api/live{path}", **kw)

    def _run(self) -> None:
        try:
            r = self._post("/start", json={}, timeout=5)
            data = r.json() if r.ok else {"reason": f"HTTP {r.status_code}"}
            self.sid = data.get("id")
            if not self.sid:
                self.problem = str(data.get("reason") or "not available")
        except Exception as err:  # noqa: BLE001
            self.problem = str(err)
            log.info("Live dictation unavailable: %s", err)
        if not self.sid:
            self.failed = True
        buf = bytearray()
        while True:
            try:
                item = self.q.get(timeout=0.05)
            except queue.Empty:
                item = b""
            if item:
                buf += item
            if self.failed:
                buf.clear()
            elif buf and (item is None or not item or len(buf) >= self.CHUNK):
                try:
                    r = self._post(f"/{self.sid}/audio", data=bytes(buf), timeout=5,
                                   headers={"Content-Type": "application/octet-stream"})
                    if not r.ok:
                        raise RuntimeError(f"HTTP {r.status_code}")
                except Exception as err:  # noqa: BLE001
                    log.warning("Live audio stream stopped: %s", err)
                    self.problem = str(err)
                    self.failed = True
                buf.clear()
            if item is None:
                return

    def finish(self, duration: float, app: str | None = None, window: str | None = None,
               speech: float | None = None) -> str | None:
        self.q.put(None)
        self.thread.join(timeout=10)
        if self.failed or not self.sid:
            return None
        try:
            r = self._post(f"/{self.sid}/finish", timeout=45, json={
                "duration": round(duration, 2), "app_name": app or "", "window_title": window or "", "speech": speech})
            data = r.json() if r.ok else {"fallback": True, "error": f"HTTP {r.status_code}"}
        except Exception as err:  # noqa: BLE001
            data = {"fallback": True, "error": str(err)}
        if data.get("fallback"):
            self.problem = str(data.get("error"))
            log.warning("Live dictation fell back to upload: %s", data.get("error"))
            return None
        self.profile = data.get("profile")
        self.timing = data.get("timing") or {}
        return (data.get("text") or "").strip()

    def cancel(self) -> None:
        self.q.put(None)

        def stop():
            self.thread.join(timeout=10)
            if self.sid:
                try:
                    self._post(f"/{self.sid}/cancel", timeout=5)
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=stop, daemon=True).start()


class App:
    TAP = 0.30          # shorter than this = a tap, not a hold
    DOUBLE_TAP = 0.45   # max gap between taps

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.combo = parse_hotkey(cfg["hotkey_mac"] if IS_MAC else cfg["hotkey_windows"])
        self.single_key = len(self.combo) == 1
        self.rec = Recorder(cfg["sample_rate"], cfg["keep_mic_open"])
        self.kb = keyboard.Controller()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pressed: set[str] = set()
        self._codes: dict[int, str] = {}      # physical key → the name it went down with
        self._down_at: dict[str, float] = {}  # name → when it (last) went down
        self.active = False         # hotkey currently held
        self.state = "idle"         # idle | holding | hands_free | busy
        self.press_at = 0.0
        self._let_go_at: float | None = None   # when a release was missed: roughly when it happened
        self.last_tap = 0.0
        self.cancelled = False
        self.context: tuple[str | None, str | None] = (None, None)
        self.live: LiveStream | None = None
        self.on_meeting_key = lambda: None   # set by the desktop app: start / stop meeting notes
        self._m_down = False
        self._m_at = 0.0
        self._keyq: queue.Queue | None = None
        self.keyboard_listener = None
        self._context_thread: threading.Thread | None = None
        self.mic_open = 0.0
        self.speed: deque[dict] = deque(maxlen=20)  # where the time went, newest last (Settings → Speed)
        self._restore: threading.Timer | None = None
        self.enabled = True
        self.icon = None
        self.error_until = 0.0
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Authorization"] = f"Bearer {cfg['access_token']}"

    # ----------------------------------------------------------- key events
    # Key callbacks come straight from the operating system's keyboard hook. They must return
    # almost instantly: macOS switches the hook off for good if one takes about a second (and
    # Windows quietly removes it), which is why VoiceFlow used to stop reacting after sitting
    # idle — waking the microphone is slow. So callbacks only queue the key; a worker thread
    # does the actual work (start recording, etc.).
    def on_press(self, key):
        self._dispatch(self._key_down, key_name(key), key_code(key))

    def on_release(self, key):
        self._dispatch(self._key_up, key_name(key), key_code(key))

    def _dispatch(self, fn, *args) -> None:
        if self._keyq is not None:
            self._keyq.put((fn, args))
        else:  # tests / not started yet: run inline
            fn(*args)

    def _key_worker(self) -> None:
        while True:
            fn, args = self._keyq.get()
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 — never let one bad key stop the hotkey
                log.exception("Key handling failed")

    def _fn_down(self, _name: str = "fn") -> None:
        if "fn" in self.pressed and self.state != "holding":
            self._key_up("fn")   # going down again: we missed it coming up
        if "fn" not in self.pressed:
            self._key_down("fn")

    # -- the meeting shortcut (Option + M / Fn + M; Alt + M on Windows) --------------------------
    # Only the exact combination counts, and the M is swallowed so it isn't typed (Option + M = "µ").
    _MAC_MODS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000, "fn": 0x800000}
    _MAC_M, _WIN_M = 46, 0x4D

    def _meeting_combo(self, held: set[str]) -> bool:
        want = self.cfg.get("meeting_hotkey", "both")
        return (held == {"alt"} and want in ("alt", "both")) or (held == {"fn"} and want in ("fn", "both"))

    def _meeting_key(self, _name: str = "") -> None:
        if self.state == "holding":
            self.cancelled = True  # Fn or Option is also the dictation key: this wasn't a dictation
        self.on_meeting_key()

    def _mac_meeting_key(self, event_type, event) -> bool:
        """True = this key press was ours; don't pass it on."""
        import Quartz  # type: ignore
        if event_type not in (Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp):
            return False
        if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode) != self._MAC_M:
            return False
        if event_type == Quartz.kCGEventKeyUp:
            ours, self._m_down = self._m_down, False
            return ours
        flags = Quartz.CGEventGetFlags(event)
        if not self._meeting_combo({k for k, bit in self._MAC_MODS.items() if flags & bit}):
            return False
        again = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat)
        if not self._m_down or not again:  # holding the keys down counts once
            self._m_down = True
            self._dispatch(self._meeting_key, "meeting")
        return True

    def win_filter(self, msg, data) -> bool:
        """Windows' keyboard hook: Alt + M."""
        if data.vkCode != self._WIN_M:
            return True
        ours = False
        if msg in (0x100, 0x104):  # key down
            import ctypes
            down = ctypes.windll.user32.GetAsyncKeyState
            held = {n for n, vk in (("ctrl", 0x11), ("shift", 0x10), ("cmd", 0x5B)) if down(vk) & 0x8000}
            if data.flags & 0x20:
                held.add("alt")
            ours = self._meeting_combo(held)
            now, before = time.monotonic(), self._m_at
            self._m_at = now
            if ours and (not self._m_down or now - before > 1.2):   # holding the keys down counts once
                self._m_down = True
                self._dispatch(self._meeting_key, "meeting")
                # an unused key in between, or letting go of Alt would open the window's menu
                ctypes.windll.user32.keybd_event(0xE8, 0, 0, 0)
                ctypes.windll.user32.keybd_event(0xE8, 0, 2, 0)
        else:
            ours, self._m_down = self._m_down, False
        if ours:
            self.keyboard_listener.suppress_event()  # raises: the hook swallows the key
        return True

    def mac_intercept(self, event_type, event):
        """Runs inside macOS's keyboard hook: notice Fn/Globe (pynput can't) and keep the hook alive."""
        try:
            import Quartz  # type: ignore
            if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                self._reenable_tap("macOS paused the keyboard hook")
                return event
            if self._mac_meeting_key(event_type, event):
                return None
            if (event_type == Quartz.kCGEventFlagsChanged
                    and Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode) == 63):
                if Quartz.CGEventGetFlags(event) & Quartz.kCGEventFlagMaskSecondaryFn:
                    self._dispatch(self._fn_down, "fn")
                else:
                    self._dispatch(self._key_up, "fn")
        except Exception as err:  # noqa: BLE001
            log.debug("fn detection failed: %s", err)
        return event

    def stop_from_pill(self) -> None:
        """The red stop button on the pill: finish now (stop the mic, paste what was said)."""
        def stop(_name):
            if self.state in ("holding", "hands_free"):
                log.info("Stopped from the pill")
                self.active = False
                self._finish()
        self._dispatch(stop, "pill")

    # -- missed key releases --------------------------------------------------------------
    # macOS's own Fn/Globe features (Dictation, emoji picker) and secure input fields can swallow
    # the key-up, which left the pill stuck "listening". While a hold is in progress, check the
    # keyboard's real state a few times a second and finish if the hotkey isn't actually held.
    _MAC_FLAGS = {"fn": "kCGEventFlagMaskSecondaryFn", "ctrl": "kCGEventFlagMaskControl",
                  "alt": "kCGEventFlagMaskAlternate", "cmd": "kCGEventFlagMaskCommand",
                  "shift": "kCGEventFlagMaskShift"}
    _WIN_VK = {"ctrl": 0x11, "ctrl_l": 0xA2, "ctrl_r": 0xA3, "alt": 0x12, "alt_l": 0xA4, "alt_r": 0xA5,
               "alt_gr": 0xA5, "shift": 0x10, "shift_l": 0xA0, "shift_r": 0xA1, "cmd": 0x5B, "cmd_l": 0x5B,
               "cmd_r": 0x5C, "f8": 0x77, "f9": 0x78, "f10": 0x79}

    def _physically_down(self, name: str) -> bool | None:
        """Is this key really held right now? None = can't tell for this key."""
        try:
            if IS_MAC:
                import Quartz  # type: ignore
                flag = self._MAC_FLAGS.get(name.split("_")[0])
                if not flag:
                    return None
                state = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState)
                return bool(state & getattr(Quartz, flag))
            if IS_WIN:
                import ctypes
                vk = self._WIN_VK.get(name)
                return None if vk is None else bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
        except Exception:  # noqa: BLE001
            return None
        return None

    def _release_watchdog(self) -> None:
        missed, let_go, hold = 0, 0.0, None
        reports = False   # does this keyboard tell us here that the hotkey is held?
        while True:
            time.sleep(0.15)
            if not self.active and not any(in_combo(k, self.combo) for k in list(self.pressed)):
                missed, hold = 0, None
                continue
            if hold != self.press_at:  # a new press: start over
                missed, let_go, hold = 0, self.press_at, self.press_at   # (not seen held at all: a quick tap)
            held = [self._physically_down(k) for k in list(self.combo)]
            if None in held:
                continue
            if all(held):
                reports, let_go, missed = True, time.monotonic() + 0.15, 0
                continue
            # While you're talking, only trust this once this keyboard has shown that it reports the
            # key, so one that doesn't can never cut a dictation short.
            if self.state == "holding" and not reports:
                continue
            missed += 1
            if missed >= 3:  # released ~0.5 s ago and the key-up never arrived
                log.warning("Hotkey release was missed; carrying on without it")
                self._dispatch(self._hotkey_let_go, let_go)
                missed = 0

    def _hotkey_let_go(self, at: float) -> None:
        """The hotkey isn't held any more (since about `at`), though nobody told us."""
        self._let_go_at = at
        try:
            for k in [k for k in self.pressed if in_combo(k, self.combo)] or list(self.combo):
                self._key_up(k)
        finally:
            self._let_go_at = None

    # -- keys that seem stuck ----------------------------------------------------------------
    # The hotkey only counts on its own (Ctrl+C is not a dictation), so one other key that we wrongly
    # believe is held would switch it off for good. Releases do get lost: password fields and the lock
    # screen hide them. So before ignoring the hotkey, look at the keyboard itself.
    def _really_held(self, code: int) -> bool | None:
        """Is this physical key down right now? None = can't tell."""
        try:
            if IS_MAC:
                import Quartz  # type: ignore
                return bool(Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateHIDSystemState, code))
            if IS_WIN:
                import ctypes
                return bool(ctypes.windll.user32.GetAsyncKeyState(code) & 0x8000)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _forget(self, name: str) -> None:
        self.pressed.discard(name)
        self._down_at.pop(name, None)
        for code in [c for c, n in self._codes.items() if n == name]:
            del self._codes[code]

    def _forget_stuck_keys(self) -> None:
        now = time.monotonic()
        codes = {n: c for c, n in self._codes.items()}
        stuck = []
        for name in [n for n in self.pressed if not in_combo(n, self.combo)]:
            held = self._really_held(codes[name]) if name in codes else None
            if held is False or (held is None and now - self._down_at.get(name, 0.0) > 5):
                stuck.append(name)
                self._forget(name)
        if stuck:   # how many, never which: that would be what you typed
            log.warning("%d key(s) seemed held but weren't; the hotkey works again", len(stuck))

    def _reenable_tap(self, why: str) -> None:
        tap = getattr(self.keyboard_listener, "_vf_tap", None) if self.keyboard_listener else None
        if tap is None:
            return
        try:
            import Quartz  # type: ignore
            Quartz.CGEventTapEnable(tap, True)
            log.warning("%s — switched it back on", why)
        except Exception as err:  # noqa: BLE001
            log.error("Could not re-enable the keyboard hook: %s", err)

    def _tap_watchdog(self) -> None:
        """macOS: every few seconds, make sure the keyboard hook is still on (sleep/wake, secure input…)."""
        import Quartz  # type: ignore
        while True:
            time.sleep(3)
            tap = getattr(self.keyboard_listener, "_vf_tap", None)
            try:
                if tap is not None and not Quartz.CGEventTapIsEnabled(tap):
                    self._reenable_tap("The keyboard hook was off")
            except Exception:  # noqa: BLE001
                pass

    def _key_down(self, name: str, code: int | None = None):
        if name == "vk63":
            return  # Fn is handled in mac_intercept
        if name == "esc" and self.state == "hands_free":
            self.rec.stop()  # Esc cancels a dictation without pasting anything
            self._drop_live()
            self._reset()
            log.info("Dictation cancelled")
            return
        if code is not None:
            if self._codes.get(code, name) != name:
                self._forget(self._codes[code])
            self._codes[code] = name
        self.pressed.add(name)
        self._down_at[name] = time.monotonic()
        if not self.enabled:
            return
        if self.active and self.state == "holding" and self.single_key and not in_combo(name, self.combo):
            self.cancelled = True  # e.g. Right-Option + e for an accent: not a dictation
            return
        others_held = self.single_key and any(not in_combo(p, self.combo) for p in self.pressed)
        if others_held and not self.active and in_combo(name, self.combo):
            self._forget_stuck_keys()
            others_held = any(not in_combo(p, self.combo) for p in self.pressed)
        if not self.active and not others_held and matches(self.pressed, self.combo):
            self.active = True
            self._hotkey_down()

    def _key_up(self, name: str, code: int | None = None):
        # The same key can come up under another name: "?" goes down, Shift is let go, "/" comes up.
        if code in self._codes:
            self._forget(self._codes[code])
        self._forget(name)
        if self.active and not matches(self.pressed, self.combo):
            self.active = False
            if self.enabled:
                self._hotkey_up()

    def _hotkey_down(self):
        now = time.monotonic()
        if self.state == "hands_free":
            self._finish()
            return
        if self.state != "idle":
            return
        self.press_at = now
        self.cancelled = False
        self.state = "holding"  # show the pill at once; the microphone needs a moment to open
        self._set_icon("recording")
        self.context = (None, None)
        looking = threading.Thread(target=self._look_up_context, daemon=True)
        looking.start()
        self._context_thread = looking
        self.live = None
        if self.cfg.get("live", True):
            self.live = LiveStream(self.cfg["backend_url"], self.session.headers)
            self.rec.sink = self.live.feed
        try:
            self.rec.start()
        except Exception as err:  # noqa: BLE001
            log.error("Microphone error: %s", err)
            self._drop_live()
            self._reset()
            self.error_until = time.monotonic() + 1.6
            self._notify(f"Microphone error: {err}")
            chime("error", self.cfg["sounds"])
            return
        self.mic_open = time.monotonic() - now
        threading.Thread(target=self._warm, daemon=True).start()
        timer = threading.Timer(self.cfg["max_seconds"], self._timeout)
        timer.daemon = True
        timer.start()

    def _look_up_context(self) -> None:
        self.context = active_window()

    def _hotkey_up(self):
        if self.state != "holding":
            return
        now = self._let_go_at or time.monotonic()
        held = now - self.press_at
        if self.cancelled:
            self.rec.stop()
            self._drop_live()
            self._reset()
            return
        if held < self.TAP:
            if self.cfg["tap_to_toggle"]:
                self.state = "hands_free"  # keep listening until the next tap
                log.info("Listening — tap again to finish, Esc to cancel")
                return
            if self.cfg["double_tap_hands_free"] and self.press_at - self.last_tap < self.DOUBLE_TAP:
                self.state = "hands_free"  # keep recording until the next tap
                self.last_tap = 0.0
                chime("start", self.cfg["sounds"])
                log.info("Hands-free mode — tap the hotkey again to finish")
            else:
                self.last_tap = now
                self.rec.stop()
                self._drop_live()
                self._reset()
            return
        self._finish()

    def _timeout(self):
        if self.state in ("holding", "hands_free") and time.monotonic() - self.rec.started >= self.cfg["max_seconds"] - 1:
            log.info("Max length reached — finishing")
            self._finish()

    def _finish(self):
        self.stopped_at = time.monotonic()
        wav, dur = self.rec.stop()
        live, self.live, self.rec.sink = self.live, None, None
        self.state = "busy"
        self._set_icon("busy")
        chime("stop", self.cfg["sounds"])
        self.pool.submit(self._process, wav, dur, live, self.stopped_at)

    def _drop_live(self):
        self.rec.sink = None
        if self.live:
            self.live.cancel()
            self.live = None

    def _reset(self):
        self.state = "idle"
        self._set_icon("idle")

    # -------------------------------------------------------------- network
    def _warm(self):
        """Tell the backend we've started talking so it can get Gemini ready in the meantime."""
        try:
            requests.post(f"{self.cfg['backend_url']}/api/warm", headers=self.session.headers, timeout=5)
        except Exception:  # noqa: BLE001 — purely an optimisation
            pass

    def _process(self, wav: bytes, dur: float, live=None, stopped: float | None = None):
        try:
            spoken = Recorder.speech(wav, self.cfg["sample_rate"]) if dur >= 0.25 else 0.0
            if not spoken:  # nothing was said: nothing to send, nothing to paste
                log.info("Nothing said (%.1fs)", dur)
                if live:
                    live.cancel()
                return
            t0 = stopped or time.monotonic()
            if self._context_thread:
                self._context_thread.join(timeout=0.5)
            app, title = self.context
            if live:
                text = live.finish(dur, app, title, spoken)
                if text is not None:  # None → live didn't work this time; send the recording instead
                    ready = time.monotonic()
                    if text:
                        self._insert(text)
                    self._note_speed(dur, ready - t0, time.monotonic() - ready, {**live.timing, "path": live.timing.get("path", "live")})
                    log.info("%.2fs (%s) → %s: %d characters", time.monotonic() - t0,
                             live.timing.get("path", "live"), app, len(text))
                    return
            r = self.session.post(
                f"{self.cfg['backend_url']}/api/dictate",
                files={"audio": ("dictation.wav", wav, "audio/wav")},
                data={"app_name": app or "", "window_title": title or "", "duration": f"{dur:.2f}", "source": "desktop"},
                timeout=45,
            )
            if r.status_code == 401:
                raise RuntimeError("Access token rejected — check access_token in config.yaml")
            if not r.ok:
                try:
                    detail = r.json().get("detail")
                except ValueError:
                    detail = r.text[:200]
                raise RuntimeError(detail or f"HTTP {r.status_code}")
            text = (r.json().get("text") or "").strip()
            ready = time.monotonic()
            if text:
                self._insert(text)
            self._note_speed(dur, ready - t0, time.monotonic() - ready, {
                "path": "upload", "live_problem": live.problem if live else "Instant dictation is off"})
            log.info("%.2fs (upload) → %s [%s]: %d characters", time.monotonic() - t0, app, r.json().get("profile"), len(text))
        except Exception as err:  # noqa: BLE001
            saved = DATA_DIR / f"failed-{int(time.time())}.wav"
            saved.write_bytes(wav)
            log.error("Dictation failed: %s (audio saved to %s)", err, saved)
            chime("error", self.cfg["sounds"])
            self.error_until = time.monotonic() + 1.6
            self._notify(f"Dictation failed: {err}")
        finally:
            self._reset()

    def _note_speed(self, spoke: float, text_after: float, paste: float, more: dict) -> None:
        self.speed.append({"at": time.time(), "spoke": round(spoke, 1), "total": round(text_after + paste, 2),
                           "text_after": round(text_after, 2), "paste": round(paste, 2),
                           "mic_open": round(self.mic_open, 2), **more})

    def _insert(self, text: str):
        if self._restore:  # a clipboard restore from the previous dictation is still waiting
            self._restore.cancel()
            previous, self._restore = self._restore.previous, None
        else:
            previous = clipboard_get() if self.cfg["restore_clipboard"] else None
        if not self.cfg["paste"]:
            clipboard_set(text)
            self._notify("Copied — paste it where you need it")
            return
        if not text[-1].isspace():
            text += " "   # so the next dictation, or what you type, doesn't stick to this one
        clipboard_set(text)
        deadline = time.monotonic() + 2
        while self.active and time.monotonic() < deadline:  # don't paste while the hotkey is still held
            time.sleep(0.01)
        time.sleep(0.02)
        mod = keyboard.Key.cmd if IS_MAC else keyboard.Key.ctrl
        with self.kb.pressed(mod):
            self.kb.press("v")
            self.kb.release("v")
        if previous is not None:  # put your own clipboard back once the app has read the text
            def restore():
                self._restore = None
                if clipboard_get() == text:
                    clipboard_set(previous)
            timer = threading.Timer(0.7, restore)
            timer.previous = previous
            timer.daemon = True
            self._restore = timer
            timer.start()

    def overlay_snapshot(self) -> tuple[str, float]:
        if not self.cfg.get("overlay", True):
            return "hidden", 0.0
        if time.monotonic() < self.error_until:
            return "error", 0.0
        return {
            "holding": "listening", "hands_free": "handsfree", "busy": "processing",
        }.get(self.state, "hidden"), self.rec.level

    # ----------------------------------------------------------------- tray
    def _set_icon(self, state: str):
        if self.icon:
            self.icon.icon = make_icon(state if self.enabled else "paused")
            self.icon.title = {"idle": "VoiceFlow — ready", "recording": "VoiceFlow — listening…",
                               "busy": "VoiceFlow — writing…", "paused": "VoiceFlow — paused"}[state if self.enabled else "paused"]

    def _notify(self, msg: str):
        try:
            if self.icon and getattr(self.icon, "HAS_NOTIFICATION", False):
                self.icon.notify(msg, "VoiceFlow")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ lifecycle
    def meeting_label(self) -> str:
        """The meeting shortcut in words, or ''."""
        want = self.cfg.get("meeting_hotkey", "both")
        if want == "off":
            return ""
        return ("Fn + M" if want == "fn" else "Option + M") if IS_MAC else "Alt + M"

    def hotkey_label(self) -> str:
        names = {"alt_r": "Right Alt/Option", "alt_l": "Left Alt/Option", "fn": "Fn", "ctrl": "Control",
                 "ctrl_l": "Left Control", "ctrl_r": "Right Control", "cmd_r": "Right Command"}
        return " + ".join(names.get(k, k) for k in sorted(self.combo))

    def apply(self, cfg: dict) -> None:
        """Change settings while running (used by the desktop app's Settings page)."""
        self.cfg.update(cfg)
        self.combo = parse_hotkey(self.cfg["hotkey_mac"] if IS_MAC else self.cfg["hotkey_windows"])
        self.single_key = len(self.combo) == 1
        self.pressed.clear()
        self._codes.clear()
        self._down_at.clear()
        self.active = False
        self.session.headers["Authorization"] = f"Bearer {self.cfg['access_token']}"

    def create_overlay(self) -> None:
        """macOS: call on the main thread before the UI run loop starts."""
        try:
            from overlay import create_overlay
            self.overlay = create_overlay(self.overlay_snapshot, on_stop=self.stop_from_pill)
        except Exception as err:  # noqa: BLE001
            log.warning("Floating indicator unavailable: %s", err)

    def prepare_listener(self) -> None:
        """Create the key listener. macOS: must run on the MAIN thread — pynput reads the keyboard
        layout here, and recent macOS versions kill apps that do that from a background thread."""
        if getattr(self, "keyboard_listener", None) is None:
            opts = ({"darwin_intercept": self.mac_intercept} if IS_MAC
                    else {"win32_event_filter": self.win_filter} if IS_WIN else {})
            lst = keyboard.Listener(on_press=self.on_press, on_release=self.on_release, **opts)
            if IS_MAC and hasattr(lst, "_create_event_tap"):
                create = lst._create_event_tap

                def create_and_remember():  # keep a handle so we can switch the hook back on
                    tap = create()
                    lst._vf_tap = tap
                    return tap
                lst._create_event_tap = create_and_remember
            if hasattr(lst, "_handle_message"):
                handle = lst._handle_message

                def handle_safely(*args):
                    # pynput stops listening FOR GOOD if anything raises in here — e.g. on the
                    # "hook disabled" notice macOS sends, which isn't a key at all.
                    if len(args) > 1 and args[1] in TAP_DISABLED:
                        return
                    try:
                        handle(*args)
                    except Exception as err:  # noqa: BLE001
                        log.debug("Ignored keyboard event: %s", err)
                lst._handle_message = handle_safely
            self.keyboard_listener = lst

    def start_listening(self) -> None:
        self.prepare_listener()
        if self._keyq is None:
            self._keyq = queue.Queue()
            threading.Thread(target=self._key_worker, daemon=True, name="keys").start()
        self.keyboard_listener.start()
        if IS_MAC:
            threading.Thread(target=self._tap_watchdog, daemon=True, name="tap-watchdog").start()
        threading.Thread(target=self._release_watchdog, daemon=True, name="release-watchdog").start()
        self._check_backend()
        verb = "Tap" if self.cfg["tap_to_toggle"] else "Hold"
        log.info("Ready. %s %s to dictate.", verb, self.hotkey_label())

    def run(self):
        """Stand-alone helper: tray icon + hotkey (the desktop app uses the pieces above instead)."""
        import pystray

        def toggle(_icon, _item):
            self.enabled = not self.enabled
            self._set_icon("idle")

        def open_dashboard(_icon, _item):
            webbrowser.open(self.cfg.get("dashboard_url") or self.cfg["backend_url"])

        def quit_app(icon, _item):
            self.keyboard_listener.stop()
            icon.stop()

        verb = "Tap" if self.cfg["tap_to_toggle"] else "Hold"
        menu = pystray.Menu(
            pystray.MenuItem(f"{verb} {self.hotkey_label()} to dictate", None, enabled=False),
            pystray.MenuItem("Enabled", toggle, checked=lambda _i: self.enabled),
            pystray.MenuItem("Open dashboard", open_dashboard),
            pystray.MenuItem("Open log folder", lambda *_: webbrowser.open(DATA_DIR.as_uri())),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit VoiceFlow", quit_app),
        )
        self.icon = pystray.Icon("voiceflow", make_icon("idle"), "VoiceFlow — ready", menu)
        if self.cfg["overlay"]:
            self.create_overlay()
        self.start_listening()
        self.icon.run()  # must be on the main thread (macOS)

    def _check_backend(self):
        def check():
            try:
                r = self.session.get(f"{self.cfg['backend_url']}/api/me", timeout=15)
                if r.status_code == 401:
                    self._notify("Access key rejected — sign in again")
                    log.error("Access token rejected by %s", self.cfg["backend_url"])
                elif r.ok:
                    log.info("Connected to %s", self.cfg["backend_url"])
            except Exception as err:  # noqa: BLE001
                log.warning("Backend not reachable yet (%s): %s", self.cfg["backend_url"], err)
        threading.Thread(target=check, daemon=True).start()


def make_icon(state: str) -> Image.Image:
    colors = {"idle": (40, 40, 40), "recording": (230, 57, 70), "busy": (240, 160, 40), "paused": (150, 150, 150)}
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=16, fill=colors[state])
    for x, h in ((14, 14), (25, 28), (36, 40), (47, 22)):
        d.rounded_rectangle((x, 32 - h // 2, x + 5, 32 + h // 2), radius=3, fill=(255, 255, 255))
    return img


if __name__ == "__main__":
    config = load_config()
    if not config.get("access_token"):
        log.error("Set access_token in config.yaml (your APP_ACCESS_TOKEN)")
        sys.exit(1)
    App(config).run()
