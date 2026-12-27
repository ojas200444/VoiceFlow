"""Notices when you're on a call: Teams, Zoom, WhatsApp, Meet in the browser, FaceTime…

There is no "a call started" signal that covers every app, but every call has one thing in
common: the app is using your microphone (and, during a call, also playing sound). Both
systems will tell us which apps do that, without any permission and without hearing anything:

  * macOS 14.4+: Core Audio lists every app that uses audio, and whether it's recording/playing.
  * Windows: the privacy settings record which app is using the microphone right now, and the
    volume mixer knows which app is playing sound.

`CallWatcher` turns that into "a call started" / "it ended". Recording a voice note, dictating or
watching a video doesn't count: those only record or only play.
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger("voiceflow.calls")

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"

# (start of the app's id, name to show, kind)
#   call    = made for calls: microphone in use is enough
#   chat    = also records voice notes: must be playing sound too
#   browser = Meet / Teams / Zoom / WhatsApp in a tab: must be playing sound too
MAC_APPS = [
    ("com.microsoft.teams", "Microsoft Teams", "call"), ("us.zoom", "Zoom", "call"),
    ("com.apple.facetime", "FaceTime", "call"), ("com.apple.avconferenced", "FaceTime or phone", "call"),
    ("com.apple.telephonyutilities", "Phone", "call"), ("com.apple.mobilephone", "Phone", "call"),
    ("cisco-systems.spark", "Webex", "call"), ("com.webex", "Webex", "call"), ("com.cisco.webex", "Webex", "call"),
    ("com.skype", "Skype", "call"), ("com.logmein.goto", "GoTo Meeting", "call"),
    ("com.ringcentral", "RingCentral", "call"), ("com.zoho", "Zoho Meeting", "call"),
    ("net.whatsapp", "WhatsApp", "chat"), ("desktop.whatsapp", "WhatsApp", "chat"),
    ("com.tinyspeck.slackmacgap", "Slack", "chat"), ("com.hnc.discord", "Discord", "chat"),
    ("ru.keepcoder.telegram", "Telegram", "chat"), ("org.telegram", "Telegram", "chat"),
    ("com.tdesktop", "Telegram", "chat"), ("org.whispersystems.signal", "Signal", "chat"),
    ("com.viber", "Viber", "chat"), ("com.facebook.archon", "Messenger", "chat"),
    ("com.google.chrome", "Chrome", "browser"), ("com.apple.safari", "Safari", "browser"),
    ("com.apple.webkit.gpu", "Safari", "browser"), ("com.microsoft.edgemac", "Edge", "browser"),
    ("com.brave.browser", "Brave", "browser"), ("company.thebrowser", "Arc", "browser"),
    ("org.mozilla", "Firefox", "browser"), ("com.operasoftware", "Opera", "browser"),
    ("com.vivaldi", "Vivaldi", "browser"), ("ai.perplexity.comet", "Comet", "browser"),
    ("com.openai.atlas", "Atlas", "browser"),
]
WIN_APPS = [
    ("msteams", "Microsoft Teams", "call"), ("ms-teams", "Microsoft Teams", "call"), ("teams", "Microsoft Teams", "call"),
    ("zoom", "Zoom", "call"), ("cpthost", "Zoom", "call"), ("webex", "Webex", "call"), ("ciscocollabhost", "Webex", "call"),
    ("skype", "Skype", "call"), ("g2m", "GoTo Meeting", "call"), ("ringcentral", "RingCentral", "call"),
    ("5319275a.whatsapp", "WhatsApp", "chat"), ("whatsapp", "WhatsApp", "chat"), ("slack", "Slack", "chat"),
    ("discord", "Discord", "chat"), ("telegram", "Telegram", "chat"), ("signal", "Signal", "chat"),
    ("viber", "Viber", "chat"), ("chrome", "Chrome", "browser"), ("msedge", "Edge", "browser"),
    ("firefox", "Firefox", "browser"), ("brave", "Brave", "browser"), ("opera", "Opera", "browser"),
    ("vivaldi", "Vivaldi", "browser"), ("arc", "Arc", "browser"), ("comet", "Comet", "browser"),
]
CALL_WORDS = ("meet", "zoom", "teams", "whatsapp", "webex", "huddle", "call", "jitsi", "whereby")


def identify(app_id: str, table: list[tuple[str, str, str]]) -> tuple[str, str] | None:
    low = app_id.lower()
    for start, name, kind in table:
        if low.startswith(start):
            return name, kind
    return None


@dataclass(frozen=True)
class Activity:
    """One app that is using audio right now. `output` is None when the system doesn't say."""
    name: str
    kind: str
    input: bool
    output: bool | None
    hint: bool = False   # Windows browsers: a window title looks like a meeting


# ---------------------------------------------------------------------- macOS
class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


class MacAudioApps:
    """Which apps record / play right now, from Core Audio's list of processes (macOS 14.4+)."""

    LIST, PID, BUNDLE = _fourcc("prs#"), _fourcc("ppid"), _fourcc("pbid")
    INPUT, OUTPUT, GLOBAL = _fourcc("piri"), _fourcc("piro"), _fourcc("glob")
    SYSTEM = 1

    def __init__(self) -> None:
        self.ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        p, u32 = ctypes.c_void_p, ctypes.c_uint32
        self.ca.AudioObjectGetPropertyDataSize.argtypes = [u32, p, u32, p, p]
        self.ca.AudioObjectGetPropertyData.argtypes = [u32, p, u32, p, p, p]
        self.ca.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
        self.ca.AudioObjectGetPropertyData.restype = ctypes.c_int32
        self.cf.CFStringGetCString.argtypes = [p, ctypes.c_char_p, ctypes.c_long, u32]
        self.cf.CFStringGetCString.restype = ctypes.c_bool
        self.cf.CFRelease.argtypes = [p]
        self.supported = self._ids() is not None

    def _ids(self) -> list[int] | None:
        addr, size = _Address(self.LIST, self.GLOBAL, 0), ctypes.c_uint32(0)
        if self.ca.AudioObjectGetPropertyDataSize(self.SYSTEM, ctypes.byref(addr), 0, None, ctypes.byref(size)):
            return None
        n = size.value // 4
        buf = (ctypes.c_uint32 * max(1, n))()
        if self.ca.AudioObjectGetPropertyData(self.SYSTEM, ctypes.byref(addr), 0, None, ctypes.byref(size), buf):
            return None
        return list(buf)[: size.value // 4]

    def _u32(self, obj: int, selector: int) -> int:
        addr, size, val = _Address(selector, self.GLOBAL, 0), ctypes.c_uint32(4), ctypes.c_uint32(0)
        err = self.ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(val))
        return 0 if err else val.value

    def _string(self, obj: int, selector: int) -> str:
        addr, size, ref = _Address(selector, self.GLOBAL, 0), ctypes.c_uint32(8), ctypes.c_void_p()
        if self.ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(ref)):
            return ""
        if not ref.value:
            return ""
        buf = ctypes.create_string_buffer(512)
        ok = self.cf.CFStringGetCString(ref, buf, 512, 0x08000100)  # UTF-8
        self.cf.CFRelease(ref)
        return buf.value.decode("utf-8", "replace") if ok else ""

    def raw(self) -> list[tuple[int, str, bool, bool]]:
        """(pid, bundle id, recording, playing) for every app that is doing either."""
        out = []
        for obj in self._ids() or []:
            rec, play = bool(self._u32(obj, self.INPUT)), bool(self._u32(obj, self.OUTPUT))
            if rec or play:
                out.append((self._u32(obj, self.PID), self._string(obj, self.BUNDLE), rec, play))
        return out

    def __call__(self) -> list[Activity]:
        merged: dict[str, Activity] = {}  # one app can use several processes (Teams, Chrome helpers…)
        for pid, bundle, rec, play in self.raw():
            who = identify(bundle, MAC_APPS)
            if not who or pid == os.getpid():
                continue
            old = merged.get(who[0])
            merged[who[0]] = Activity(who[0], who[1], rec or bool(old and old.input), play or bool(old and old.output))
        return list(merged.values())


# -------------------------------------------------------------------- Windows
class WindowsMixer:
    """Which programs are playing sound right now, as Windows' volume mixer sees it."""

    def __init__(self) -> None:
        self._devices = None

    def playing(self) -> list[list[str]]:
        """For each one, its file name and those of the programs that started it: Teams and WhatsApp
        play their calls through a helper called msedgewebview2.exe."""
        import comtypes
        import psutil
        from pycaw.pycaw import AudioUtilities, IAudioSessionControl2, IAudioSessionManager2

        if self._devices is None:
            comtypes.CoInitialize()     # once in the thread that asks
            self._devices = AudioUtilities.GetDeviceEnumerator()
        pids: set[int] = set()
        speakers = self._devices.EnumAudioEndpoints(0, 1)     # outputs that are switched on
        for i in range(speakers.GetCount()):
            manager = speakers.Item(i).Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
            sessions = manager.QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
            for j in range(sessions.GetCount()):
                one = sessions.GetSession(j).QueryInterface(IAudioSessionControl2)
                if one.GetState() == 1 and one.GetProcessId():
                    pids.add(one.GetProcessId())
        out = []
        for pid in pids:
            try:
                p = psutil.Process(pid)
                out.append([p.name(), *(x.name() for x in p.parents()[:4])])
            except psutil.Error:
                pass
        return out


class WindowsMicApps:
    """Which apps use the microphone right now, from Windows' own privacy record, and whether they play sound."""

    KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    REMEMBER = 600.0   # keep looking whether an app plays sound this long after it let go of the microphone

    def __init__(self, mixer=None, clock: Callable[[], float] = time.monotonic) -> None:
        self.supported = True
        self.mixer, self.clock = mixer or WindowsMixer(), clock
        self._used: dict[str, tuple[str, str, float]] = {}   # name → (name, kind, microphone last in use)
        self._played: set[str] = set()     # apps seen playing: for those, "no sound" really means no sound
        self._mixer_problems = 0

    def _in_use(self) -> list[str]:
        import winreg

        out: list[str] = []

        def scan(path: str) -> None:
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                return
            with key:
                i = 0
                while True:
                    try:
                        name = winreg.EnumKey(key, i)
                    except OSError:
                        return
                    i += 1
                    if name == "NonPackaged":
                        scan(path + "\\NonPackaged")
                        continue
                    try:
                        with winreg.OpenKey(key, name) as sub:
                            start = winreg.QueryValueEx(sub, "LastUsedTimeStart")[0]
                            stop = winreg.QueryValueEx(sub, "LastUsedTimeStop")[0]
                    except OSError:
                        continue
                    if start and stop == 0:  # started and not stopped: in use now
                        out.append(name.rsplit("#", 1)[-1])
        scan(self.KEY)
        return out

    @staticmethod
    def _titles() -> str:
        user32, found = ctypes.windll.user32, []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def each(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    found.append(buf.value.lower())
            return True
        user32.EnumWindows(each, 0)
        return "\n".join(found)

    @staticmethod
    def _who(exe: str) -> tuple[str, str] | None:
        # the web helper belongs to whichever app started it; it isn't the Edge browser
        return None if exe.lower().startswith("msedgewebview2") else identify(exe, WIN_APPS)

    def _playing(self) -> set[str]:
        if self._mixer_problems >= 5:
            return set()
        try:
            found = {who[0] for chain in self.mixer.playing() for exe in chain if (who := self._who(exe))}
            self._mixer_problems = 0
            return found
        except Exception as err:  # noqa: BLE001 — then we only know about the microphone
            self._mixer_problems += 1
            log.info("Can't tell which apps play sound: %s", err)
            return set()

    def __call__(self) -> list[Activity]:
        now = self.clock()
        using = {who[0]: who for exe in self._in_use() if (who := self._who(exe))}
        for name, kind in using.values():
            self._used[name] = (name, kind, now)
        for name in [n for n, (_, _, last) in self._used.items() if now - last > self.REMEMBER]:
            del self._used[name]
            self._played.discard(name)
        if not self._used:
            return []
        playing = self._playing()
        self._played |= playing & self._used.keys()
        titles = self._titles() if any(kind == "browser" for _, kind in using.values()) else ""
        out = []
        for name, kind, _ in self._used.values():
            sound = True if name in playing else False if name in self._played else None
            if name in using or sound:
                hint = kind == "browser" and any(w in titles for w in CALL_WORDS)
                out.append(Activity(name, kind, name in using, sound, hint))
        return out


def audio_apps() -> Callable[[], list[Activity]] | None:
    try:
        src = MacAudioApps() if IS_MAC else WindowsMicApps() if IS_WIN else None
        if src and src.supported:
            return src
        log.info("Call detection isn't available on this system")
    except Exception as err:  # noqa: BLE001
        log.warning("Call detection unavailable: %s", err)
    return None


# -------------------------------------------------------------------- watcher
class CallWatcher:
    """Calls on_start(name) when a call begins, on_quiet(name, sure) when it may be over and
    on_end(name) when it clearly is. sure=False: Windows, where nothing more will be known."""

    EVERY = 1.5
    HOLD = {"call": 3.0, "chat": 4.0, "browser": 4.0}          # in use this long before we say so
    HOLD_UNSURE = {"call": 3.0, "chat": 12.0, "browser": 20.0}  # Windows can't tell a voice note from a call
    LULL = 3.0            # not recording, not playing: probably just hung up (on_lull)
    END_AFTER = 8.0       # neither recording nor playing for this long = over
    QUIET_AFTER = 45.0    # microphone released this long, but still playing = maybe over (or just muted)
    QUIET_UNSURE = 20.0   # Windows: microphone released (it doesn't say whether sound is playing)

    def __init__(self, source: Callable[[], list[Activity]], on_start, on_quiet, on_end,
                 clock: Callable[[], float] = time.monotonic, on_lull: Callable[[], None] = lambda: None):
        self.source, self.clock = source, clock
        self.on_start, self.on_quiet, self.on_end, self.on_lull = on_start, on_quiet, on_end, on_lull
        self._lull = False
        self.current: str | None = None
        self._since: dict[str, float] = {}
        self._last_mic = self._last_any = 0.0
        self._asked = False
        self._sure = True

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="call-watch").start()

    def _loop(self) -> None:
        failures = 0
        while failures < 20:
            try:
                self.tick()
                failures = 0
            except Exception as err:  # noqa: BLE001
                failures += 1
                log.warning("Call detection hiccup: %s", err)
            time.sleep(self.EVERY)

    @staticmethod
    def _looks_like_call(a: Activity) -> bool:
        return a.input and (a.kind == "call" or a.output is not False)

    def tick(self) -> None:
        now = self.clock()
        apps = {a.name: a for a in self.source()}
        if self.current:
            a = apps.get(self.current)
            if a and a.output is not None:   # Windows: known from the first sound on
                self._sure = True
            if a and a.input:
                self._last_mic = self._last_any = now
                self._lull = False
                if self._asked:  # unmuted after all
                    self._asked = False
                    self.on_start(self.current)
                return
            if a and a.output:
                self._last_any = now
                self._lull = False
            if self._sure and not self._lull and now - self._last_any >= self.LULL:
                self._lull = True
                self.on_lull()
            if self._sure and now - self._last_any >= self.END_AFTER:
                name, self.current = self.current, None
                self._since.clear()
                self.on_end(name)
            elif not self._asked and now - self._last_mic >= (self.QUIET_AFTER if self._sure else self.QUIET_UNSURE):
                self._asked = True
                self.on_quiet(self.current, self._sure)
                if not self._sure:  # nothing more to learn: ready for the next call
                    self.current = None
                    self._since.clear()
            return
        for name in [n for n in self._since if n not in apps or not self._looks_like_call(apps[n])]:
            del self._since[name]
        for a in apps.values():
            if not self._looks_like_call(a):
                continue
            first = self._since.setdefault(a.name, now)
            hold = self.HOLD if a.output is not None or a.hint else self.HOLD_UNSURE
            if now - first >= hold[a.kind]:
                self.current, self._sure = a.name, a.output is not None
                self._last_mic = self._last_any = now
                self._asked = False
                self.on_start(a.name)
                return
