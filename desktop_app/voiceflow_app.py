"""VoiceFlow desktop app (macOS + Windows).

One app that:
  * shows the VoiceFlow dashboard in its own window (the same pages as the website),
  * runs its own copy of the backend on this computer, so dictation is fast and
    everything is saved to the same Supabase database as the website (= always in sync),
  * listens for your shortcut key anywhere, shows the floating pill and pastes the text,
  * lives in the menu bar / system tray, and can start at login.

Setup is one screen: paste your invite link. The app gets the rest of its configuration from
the website, so there are no files to edit. A friend's computer never receives any database
keys: it saves and reads their notes through the website (backend/app/remote.py).
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "VoiceFlow"
PORT = 47821  # fixed, so the dashboard keeps its saved preferences between launches
IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"
PLATFORM = "mac" if IS_MAC else "windows" if IS_WIN else "linux"
BACKGROUND = "--background" in sys.argv  # started at login: stay in the menu bar / tray


# ---------------------------------------------------------------- locations
def resource_dir() -> Path:
    """Where bundled files live (inside the .app / .exe when packaged)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent  # the repo root in development


def data_dir() -> Path:
    if IS_MAC:
        d = Path.home() / "Library" / "Application Support" / APP_NAME
    elif IS_WIN:
        d = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    else:
        d = Path.home() / ".config" / "voiceflow"
    d.mkdir(parents=True, exist_ok=True)
    return d


if not getattr(sys, "frozen", False):  # development: import the shared code from the repo
    sys.path.insert(0, str(resource_dir() / "backend"))
    sys.path.insert(0, str(resource_dir() / "desktop_daemon"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from updater import Updater  # noqa: E402
from version import UPDATE_URL, VERSION  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(data_dir() / "voiceflow.log", encoding="utf-8")],
)
log = logging.getLogger("voiceflow.app")

try:  # if VoiceFlow ever crashes, leave a trace in the log folder
    import faulthandler
    faulthandler.enable(open(data_dir() / "crash.log", "a", encoding="utf-8"))  # noqa: SIM115
except Exception:  # noqa: BLE001
    pass

def _ssl_context() -> ssl.SSLContext:
    """Packaged apps don't see the system's certificate store, so use certifi's bundle."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


SSL_CONTEXT = _ssl_context()

DEVICE_DEFAULTS = {
    "hotkey": "ctrl" if IS_MAC else "ctrl_r",
    "tap_to_toggle": True,
    "overlay": True,
    "sounds": True,
    "paste": True,
    "launch_at_login": True,
    "live": True,
    "call_popup": True,
    "meeting_hotkey": "both",   # Option + M and Fn + M on a Mac, Alt + M on Windows
}


FN_ACTIONS = {1: "change the input source", 2: "show Emoji & Symbols", 3: "start Dictation"}


def mac_fn_conflicts() -> list[str]:
    """macOS features that also react to the Fn/🌐 key and would fight a Fn hotkey."""
    if not IS_MAC:
        return []
    out = []
    try:
        from Foundation import CFPreferencesCopyAppValue
        usage = CFPreferencesCopyAppValue("AppleFnUsageType", "com.apple.HIToolbox")
        if usage is not None and int(usage) in FN_ACTIONS:
            out.append(f'"Press 🌐 key to" is set to {FN_ACTIONS[int(usage)]}')
        dictation = any(
            bool(CFPreferencesCopyAppValue(key, domain))
            for key, domain in (("Dictation Enabled", "com.apple.assistant.support"),
                                ("DictationIMMasterDictationEnabled",
                                 "com.apple.speech.recognition.AppleSpeechRecognitionPrefs")))
        if dictation:
            out.append("macOS Dictation is on (its shortcut is usually “Press 🌐 twice”)")
    except Exception as err:  # noqa: BLE001
        log.debug("Could not read keyboard settings: %s", err)
    return out


def _is_app_quit() -> bool:
    """True when the window is closing because the whole app was asked to quit (macOS Cmd+Q,
    Dock → Quit, menu → Quit) rather than the window's close button, which only hides it."""
    f = sys._getframe(1)
    while f is not None:
        if f.f_code.co_name == "applicationShouldTerminate_":
            return True
        f = f.f_back
    return False


# ------------------------------------------------------------------ settings
class Store:
    def __init__(self) -> None:
        self.path = data_dir() / "settings.json"
        self.data: dict = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError:
                log.warning("settings.json was unreadable; starting fresh")
        self.data.setdefault("device", {})
        self.data["device"] = {**DEVICE_DEFAULTS, **self.data["device"]}

    @property
    def paired(self) -> bool:
        c = self.data.get("cloud") or {}
        return bool(c.get("app_access_token") and c.get("gemini_api_key")
                    and (c.get("supabase_url") or (c.get("friend") and c.get("web_url"))))

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        if not IS_WIN:
            os.chmod(self.path, 0o600)  # holds your keys: readable by you only


INVITE = re.compile(r"(https?://[^\s/#]+)/join#([\w.\-~%]+)")


def find_invite(text: str) -> tuple[str, str] | None:
    """(website, key) from an invite link, also when the whole message around it was copied."""
    m = INVITE.search(text or "")
    return (m[1], urllib.parse.unquote(m[2])) if m else None


def ask_website(web_url: str, key: str, path: str, body: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {key}", "X-VoiceFlow": f"{PLATFORM}/{VERSION}", "Content-Type": "application/json"}
    req = urllib.request.Request(web_url + path, headers=headers, method="GET" if body is None else "PUT",
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=90, context=SSL_CONTEXT) as r:  # the site may be waking up
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as err:
        if err.code == 401:
            raise ValueError("That link or key doesn't work any more. Ask for a new one.") from err
        if err.code == 404:
            raise ValueError("That address doesn't look like a VoiceFlow website (or it needs updating).") from err
        try:
            detail = json.loads(err.read().decode())["detail"]
        except Exception:  # noqa: BLE001
            detail = f"The website answered with an error ({err.code})."
        raise ValueError(str(detail)) from err
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        log.warning("Pairing with %s failed: %r", web_url, err)
        reason = getattr(err, "reason", err)
        raise ValueError(f"Couldn't reach {web_url}. Check the address and your internet connection. ({reason})") from err


def fetch_device_config(web_url: str, key: str) -> dict:
    web_url, key = web_url.strip().rstrip("/"), key.strip()
    if not web_url.startswith(("http://", "https://")):
        web_url = "https://" + web_url
    cfg = ask_website(web_url, key, "/api/device-config")
    if cfg.get("friend"):
        cfg["app_access_token"] = key
    elif not cfg.get("supabase_url") or not cfg.get("gemini_api_key"):
        raise ValueError("The website isn't fully set up yet (Supabase or Gemini keys are missing there).")
    cfg["web_url"] = web_url
    return cfg


# ------------------------------------------------------------ launch at login
def set_launch_at_login(enabled: bool) -> None:
    try:
        if IS_MAC:
            plist = Path.home() / "Library" / "LaunchAgents" / "app.voiceflow.desktop.plist"
            if not enabled:
                plist.unlink(missing_ok=True)
                return
            exe = Path(sys.executable).resolve()
            bundle = next((p for p in exe.parents if p.suffix == ".app"), None)
            args = ["/usr/bin/open", "-a", str(bundle), "--args", "--background"] if bundle else [str(exe), "--background"]
            items = "".join(f"<string>{a}</string>" for a in args)
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0"><dict><key>Label</key><string>app.voiceflow.desktop</string>'
                f"<key>ProgramArguments</key><array>{items}</array>"
                "<key>RunAtLoad</key><true/></dict></plist>\n"
            )
        elif IS_WIN:
            import winreg
            key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                                     0, winreg.KEY_SET_VALUE)   # (missing on a brand-new Windows account)
            with key:
                if enabled:
                    winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --background')
                else:
                    try:
                        winreg.DeleteValue(key, APP_NAME)
                    except FileNotFoundError:
                        pass
    except Exception as err:  # noqa: BLE001
        log.warning("Could not change launch-at-login: %s", err)


def window_place() -> dict:
    """As large as we like it, but on Windows never larger than the screen (small laptops), and centred."""
    width, height, spot = 1180, 820, {}
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes
            area = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)   # the screen without the taskbar
            scale = ctypes.windll.user32.GetDpiForSystem() / 96
            width = min(width, round((area.right - area.left) / scale) - 24)
            height = min(height, round((area.bottom - area.top) / scale) - 24)
            spot = {"x": round(((area.left + area.right) / scale - width) / 2),
                    "y": round(((area.top + area.bottom) / scale - height) / 2)}
        except Exception as err:  # noqa: BLE001
            log.warning("Screen size unknown: %s", err)
    return {"width": width, "height": height, "min_size": (420, min(560, height)), **spot}


def mac_accessibility_ok(prompt: bool = False) -> bool | None:
    """macOS needs Accessibility permission to read the shortcut key and paste for you."""
    if not IS_MAC:
        return None
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: prompt}))
    except Exception:  # noqa: BLE001
        return None


def mac_reopen_from_dock(show) -> None:
    """Clicking the Dock icon (or opening the app again) shows the window. macOS asks the app's
    delegate to do this; the window library doesn't answer, so after closing the window with the
    red button the Dock icon seemed dead."""
    if not IS_MAC:
        return
    try:
        import objc
        from webview.platforms.cocoa import BrowserView

        def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
            show()
            return True
        objc.classAddMethods(BrowserView.AppDelegate, [objc.selector(
            applicationShouldHandleReopen_hasVisibleWindows_,
            selector=b"applicationShouldHandleReopen:hasVisibleWindows:", signature=b"Z@:@Z")])
    except Exception as err:  # noqa: BLE001
        log.warning("Dock icon can't reopen the window: %s", err)


# ------------------------------------------------------------------ the app
class DesktopApp:
    def __init__(self) -> None:
        self.store = Store()
        self.window = None
        self.tray = None
        self.engine = None  # the hotkey + recorder + paste engine (desktop_daemon/listener.py)
        self.server = None
        self.quitting = False
        self.window_visible = not BACKGROUND
        self.notes = None    # call recorder + its card (desktop_app/notes.py)
        self.calls = None    # notices when a call starts (desktop_app/calls.py)
        self.updater = Updater(VERSION, UPDATE_URL, data_dir(), SSL_CONTEXT, on_change=self._refresh_tray)

    # -- things the backend's /api/device/* endpoints call ---------------------
    def get_settings(self) -> dict:
        d = self.store.data["device"]
        return {**d, "platform": PLATFORM, "version": VERSION,
                "web_url": (self.store.data.get("cloud") or {}).get("web_url", ""),
                "accessibility": mac_accessibility_ok(), "update": self.updater.snapshot(),
                "fn_conflicts": mac_fn_conflicts() if d.get("hotkey") == "fn" else []}

    def check_updates(self) -> dict:
        self.updater.check_now()
        return self.updater.snapshot()

    def apply_update(self) -> dict:
        if not self.updater.install(self.quit):
            return self.updater.snapshot()
        return {"status": "installing"}

    def update_settings(self, patch: dict) -> dict:
        allowed = set(DEVICE_DEFAULTS)
        changes = {k: v for k, v in patch.items() if k in allowed}
        self.store.data["device"].update(changes)
        self.store.save()
        if "launch_at_login" in changes:
            set_launch_at_login(bool(changes["launch_at_login"]))
        if self.engine:
            self.engine.apply(self._engine_cfg())
        self._refresh_tray()
        return self.get_settings()

    # -- meeting notes ------------------------------------------------------------
    def notes_status(self) -> dict:
        return {**(self.notes.status() if self.notes else {"state": "unavailable"}),
                "detects_calls": self.calls is not None}

    def notes_do(self, action: str, details: dict) -> dict:
        if not self.notes:
            raise ValueError("Recording isn't available yet")
        if action not in ("start", "stop", "discard", "mark"):
            raise ValueError("Unknown action")
        self.notes.do(action, **details)
        time.sleep(0.4)  # long enough for the answer to show the new state
        return self.notes_status()

    def speed(self) -> list[dict]:
        return list(self.engine.speed) if self.engine else []

    def report(self) -> dict:
        """Sent along with feedback, so a problem can be found: never anything you said or wrote."""
        problems = []
        try:
            for line in (data_dir() / "voiceflow.log").read_text(encoding="utf-8", errors="replace").splitlines()[-600:]:
                if re.match(r"\S+ \S+ (WARNING|ERROR) ", line):
                    line = re.sub(r"((?:token|key|apikey)=)[^&\s'\"]+|vf_[\w-]+", r"\1…", line)
                    problems.append(line.replace(str(Path.home()), "~")[:240])
        except OSError:
            pass
        d = self.store.data["device"]
        return {"version": VERSION, "computer": platform.platform(), "shortcut": d["hotkey"],
                "speed": [{k: x.get(k) for k in ("spoke", "total", "path", "live_problem")} for x in self.speed()[-5:]],
                "problems": problems[-15:]}

    def new_gemini_key(self, key: str) -> None:
        self.store.data["cloud"]["gemini_api_key"] = key
        self.store.save()

    def check_call_audio(self) -> dict:
        """Listen to the computer's sound for a moment. On a Mac this brings up the permission question."""
        if IS_MAC:
            helper = resource_dir() / "vf-sysaudio"
            if not helper.exists():
                return {"ok": False, "problem": "This build can't record call audio"}
            try:  # waits while macOS shows its question
                r = subprocess.run([str(helper), "--check", "4"], capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                return {"ok": False, "problem": "macOS is still waiting for your answer. Click Allow, then check again."}
            if r.returncode:
                return {"ok": False, "problem": r.stderr.replace("ERROR", "").strip() or "Couldn't listen"}
            return {"ok": True, "heard": json.loads(r.stdout or "{}").get("peak", 0) > 0}
        return {"ok": IS_WIN, "heard": IS_WIN, "problem": "" if IS_WIN else "Not available here"}

    def make_notes(self) -> None:
        from calls import CallWatcher, audio_apps
        from notes import CallRecorder, MacSystemAudio, NotesController, WindowsSystemAudio

        helper = resource_dir() / "vf-sysaudio"
        if IS_MAC:
            system = (lambda sink: MacSystemAudio(helper, sink)) if helper.exists() else None
        else:
            system = WindowsSystemAudio if IS_WIN else None
        folder = data_dir() / "recordings"
        self.notes = NotesController(
            folder, lambda: f"http://127.0.0.1:{PORT}", lambda: self.store.data["cloud"]["app_access_token"],
            lambda: CallRecorder(folder, system, self.engine.rec._device, lambda: self.engine.state != "idle",
                                 self.notes.transcribe_part),
            self.open_page, lambda: bool(self.store.data["device"].get("call_popup", True)), self._refresh_tray)
        self.notes.shortcut = self.engine.meeting_label
        self.engine.on_meeting_key = lambda: self.notes.do("toggle")
        overlay = getattr(self.engine, "overlay", None)
        if overlay:
            overlay.card, overlay.on_action = self.notes.card, self.notes.do
        self.notes.start_recovery()
        source = audio_apps()
        if source:
            self.calls = CallWatcher(source, self.notes.call_started, self.notes.call_quiet, self.notes.call_ended,
                                     on_lull=self.notes.call_lull)
            self.calls.start()

    def open_page(self, path: str) -> None:
        """Bring the window forward on a page of the dashboard."""
        token = urllib.request.quote(self.store.data["cloud"]["app_access_token"])
        self.show_window()
        self.window.load_url(f"http://127.0.0.1:{PORT}{path}?desktop=1#vf_key={token}")

    def open_external(self, url: str) -> None:
        if url.startswith("x-apple.systempreferences:") and IS_MAC:
            subprocess.Popen(["open", url])
        elif url.startswith(("http://", "https://", "ms-settings:")):
            webbrowser.open(url)

    def show_window(self) -> None:
        if self.window:
            self.window.show()
            self.window.restore()
            self.window_visible = True

    # -- engine ----------------------------------------------------------------
    def _engine_cfg(self) -> dict:
        d = self.store.data["device"]
        token = (self.store.data.get("cloud") or {}).get("app_access_token", "")
        return {
            "backend_url": f"http://127.0.0.1:{PORT}", "access_token": token,
            "hotkey_mac": d["hotkey"], "hotkey_windows": d["hotkey"],
            "tap_to_toggle": d["tap_to_toggle"], "overlay": d["overlay"], "sounds": d["sounds"],
            "paste": d["paste"], "live": d.get("live", True),
            "meeting_hotkey": d.get("meeting_hotkey", "both"),
        }

    def make_engine(self) -> None:
        import listener as L
        cfg = dict(L.DEFAULTS)
        cfg.update(self._engine_cfg())
        self.engine = L.App(cfg)
        # macOS: both must be created on the main thread, before the UI loop starts
        self.engine.create_overlay()
        self.engine.prepare_listener()

    # -- embedded backend --------------------------------------------------------
    def start_backend(self) -> None:
        c = self.store.data["cloud"]
        friend = {"REMOTE_URL": c.get("web_url", ""), "REMOTE_DEVICE": f"{PLATFORM}/{VERSION}",
                  "HOST_NAME": c.get("host_name", "")} if c.get("friend") else {}
        env = {
            **friend,
            "GEMINI_API_KEY": c.get("gemini_api_key", ""),
            "DICTATION_MODEL": c.get("dictation_model", ""), "MEETING_MODEL": c.get("meeting_model", ""),
            "SUPABASE_URL": c.get("supabase_url", ""), "SUPABASE_SERVICE_ROLE_KEY": c.get("supabase_service_role_key", ""),
            "SUPABASE_ANON_KEY": c.get("supabase_anon_key", ""), "OWNER_EMAIL": c.get("owner_email", ""),
            "OWNER_NAME": c.get("owner_name", ""), "APP_ACCESS_TOKEN": c.get("app_access_token", ""),
            "INSTINCT_ACCESS_TOKEN": c.get("instinct_access_token", ""), "TIMEZONE": c.get("timezone", ""),
            "PUBLIC_BASE_URL": c.get("public_base_url") or c.get("web_url", ""),
            "FRONTEND_DIST": str(resource_dir() / ("web" if getattr(sys, "frozen", False) else "frontend/dist")),
            "CORS_ORIGINS": f"http://127.0.0.1:{PORT}",
        }
        os.environ.update({k: v for k, v in env.items() if v})

        import uvicorn
        from app.config import get_settings
        from app.main import create_app
        get_settings.cache_clear()
        api = create_app(desktop=self)
        config = uvicorn.Config(api, host="127.0.0.1", port=PORT, log_level="warning", lifespan="on")
        self.server = uvicorn.Server(config)
        threading.Thread(target=self.server.run, daemon=True, name="backend").start()
        for _ in range(900):  # usually 2–3 s, but the first start can be slow while antivirus checks the app
            if self._ping():
                return
            time.sleep(0.1)
        raise RuntimeError("The built-in server didn't start")

    @staticmethod
    def _ping() -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=1) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False

    def dashboard_url(self) -> str:
        token = self.store.data["cloud"]["app_access_token"]
        return f"http://127.0.0.1:{PORT}/?desktop=1#vf_key={urllib.request.quote(token)}"

    # -- tray / menu bar ---------------------------------------------------------
    def make_tray(self) -> None:
        try:
            import pystray
            from listener import make_icon

            def label(_item):
                if not self.engine:
                    return "Set up VoiceFlow to start dictating"
                verb = "Tap" if self.store.data["device"]["tap_to_toggle"] else "Hold"
                return f"{verb} {self.engine.hotkey_label()} to dictate"

            menu = pystray.Menu(
                pystray.MenuItem("Open VoiceFlow", lambda *_: self.show_window(), default=True),
                pystray.MenuItem(label, None, enabled=False),
                pystray.MenuItem(
                    lambda _i: f"Restart to update ({self.updater.available})", lambda *_: self.apply_update(),
                    visible=lambda _i: self.updater.ready),
                pystray.MenuItem(
                    lambda _i: "Stop and write notes" if self.notes and self.notes.recorder
                    else f"Take notes of the {self.notes.call} call" if self.notes and self.notes.call
                    else "Record a meeting" + (f"  ({self.engine.meeting_label()})" if self.engine and self.engine.meeting_label() else ""),
                    lambda *_: self._tray_notes(),
                    visible=lambda _i: self.notes is not None),
                pystray.MenuItem("Pause dictation", self._toggle_pause,
                                 checked=lambda _i: bool(self.engine and not self.engine.enabled)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Open log folder", lambda *_: webbrowser.open(data_dir().as_uri())),
                pystray.MenuItem("Sign out of this computer…", self._reset),
                pystray.MenuItem("Quit VoiceFlow", lambda *_: self.quit()),
            )
            self.tray = pystray.Icon("voiceflow", make_icon("idle"), "VoiceFlow", menu)
            self.tray.run_detached()
        except Exception as err:  # noqa: BLE001
            log.warning("Menu-bar/tray icon unavailable: %s", err)
            self.tray = None

    def _refresh_tray(self) -> None:
        if not self.tray:
            return
        try:
            if IS_MAC:  # AppKit menus may only be touched on the main thread
                from PyObjCTools import AppHelper
                AppHelper.callAfter(self.tray.update_menu)
            else:
                self.tray.update_menu()
        except Exception:  # noqa: BLE001
            pass

    def _tray_notes(self) -> None:
        if self.notes:
            self.notes.do("stop" if self.notes.recorder else "start")

    def _toggle_pause(self, *_):
        if self.engine:
            self.engine.enabled = not self.engine.enabled
            self.engine._set_icon("idle")

    def _reset(self, *_):
        self.store.data.pop("cloud", None)
        self.store.save()
        log.info("Signed out; restart to set up again")
        self.quit()

    def quit(self) -> None:
        """Quit right away. (Closing the window or tray politely could wait on the main thread —
        which is what Quit was itself running on — so VoiceFlow used to hang instead of quitting.)"""
        self.quitting = True
        threading.Timer(1.5, lambda: os._exit(0)).start()  # never hang, whatever happens below
        try:
            if self.engine and getattr(self.engine, "keyboard_listener", None):
                self.engine.keyboard_listener.stop()
            if IS_WIN and self.tray:
                self.tray.stop()  # removes the tray icon straight away on Windows
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    # -- window ------------------------------------------------------------------
    def _on_closing(self):
        if self.quitting or not self.tray:
            return True  # no tray icon to come back from: really close
        if _is_app_quit():
            self.quit()  # Cmd+Q, Dock → Quit, VoiceFlow → Quit: quit for real
        self.window.hide()  # keep running in the menu bar / tray
        self.window_visible = False
        return False

    def after_start(self) -> None:
        """Runs in a background thread once the window exists."""
        if self.store.paired:
            self.boot()

    def boot(self, first_time: bool = False) -> None:
        try:
            self.start_backend()
        except Exception as err:  # noqa: BLE001
            log.exception("Backend failed to start")
            self.window.load_html(ERROR_HTML.replace("{msg}", str(err)))
            return
        self.engine.apply(self._engine_cfg())
        if IS_WIN:
            self.engine.icon = self.tray  # tray icon colour follows recording state (AppKit needs main thread)
        self.engine.start_listening()
        try:
            self.make_notes()
        except Exception:  # noqa: BLE001 — dictation must work even if this doesn't
            log.exception("Meeting notes unavailable")
        if first_time:
            self.open_page("/welcome")
        else:
            self.window.load_url(self.dashboard_url())
        self._refresh_tray()

    def _meeting_in_progress(self) -> bool:
        if self.notes and (self.notes.busy or self.notes.call):
            return True  # never restart during a call
        try:
            from app.main import pipelines_running
            return pipelines_running()
        except Exception:  # noqa: BLE001
            return False

    def _install_when_idle(self) -> None:
        """Install a downloaded update once you're not using VoiceFlow: window hidden, no dictation."""
        quiet_since = None
        while not self.quitting:
            time.sleep(30)
            idle = (self.updater.ready and not self.window_visible
                    and (not self.engine or self.engine.state == "idle")
                    and not self._meeting_in_progress())
            if not idle:
                quiet_since = None
                continue
            quiet_since = quiet_since or time.monotonic()
            if time.monotonic() - quiet_since >= 120:
                self.updater.install(self.quit, quietly=True)
                return

    def run(self) -> None:
        import webview

        if other_instance_running(self.store):
            return
        if self.updater.pending_install() and self.updater.install(lambda: os._exit(0)):
            return  # a downloaded update is being installed; VoiceFlow reopens by itself
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        set_launch_at_login(self.store.data["device"]["launch_at_login"])
        self.make_engine()
        self.make_tray()
        if IS_MAC and mac_accessibility_ok(prompt=True) is False:  # main thread: shows macOS's prompt
            log.warning("Accessibility permission missing — macOS will show a prompt")
        # Start updates first, so even a version that fails later can still fetch its fix.
        self.updater.start()
        threading.Thread(target=self._install_when_idle, daemon=True, name="update-idle").start()

        mac_reopen_from_dock(self.show_window)
        api = SetupApi(self)
        self.window = webview.create_window(
            APP_NAME,
            html=LOADING_HTML if self.store.paired else SETUP_HTML,
            js_api=api,
            **window_place(),
            hidden=BACKGROUND and self.store.paired,
            background_color="#FAFAF9",
        )
        self.window.events.closing += self._on_closing
        icon = resource_dir() / "desktop_app" / "assets" / "icon.png"
        # On Windows the window takes the program's own icon; given a .png there, it crashes instead of opening.
        webview.start(self.after_start, private_mode=False, storage_path=str(data_dir() / "webview"),
                      icon=str(icon) if icon.exists() and not IS_WIN else None)


class SetupApi:
    """Called from the setup screen's JavaScript."""

    def __init__(self, app: DesktopApp):
        self._app = app
        self._cfg: dict = {}

    def copied_link(self) -> str:
        """If you've just copied your invite link, it's filled in for you."""
        try:
            from listener import clipboard_get
            m = INVITE.search(clipboard_get() or "")
            return m[0] if m else ""
        except Exception:  # noqa: BLE001
            return ""

    def open(self, url: str) -> None:
        self._app.open_external(url)

    def pair(self, web_url: str, key: str = "") -> dict:
        try:
            if not key:
                invite = find_invite(web_url)
                if not invite:
                    raise ValueError("That isn't an invite link. It looks like https://…/join#vf_…")
                web_url, key = invite
            cfg = fetch_device_config(web_url, key)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        self._cfg = cfg
        if not cfg.get("gemini_api_key"):
            return {"ok": True, "need_key": True, "name": cfg.get("owner_name", "")}
        return self._finish()

    def save_key(self, gemini_key: str) -> dict:
        try:
            ask_website(self._cfg["web_url"], self._cfg["app_access_token"], "/api/me/gemini-key", {"key": gemini_key.strip()})
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        self._cfg["gemini_api_key"] = gemini_key.strip()
        return self._finish()

    def _finish(self) -> dict:
        self._app.store.data["cloud"] = self._cfg
        self._app.store.save()
        threading.Thread(target=self._app.boot, kwargs={"first_time": True}, daemon=True).start()
        return {"ok": True}


def other_instance_running(store: Store) -> bool:
    """If VoiceFlow is already open, bring its window forward instead of starting twice."""
    if not DesktopApp._ping():
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", PORT)) != 0:
                return False
    token = (store.data.get("cloud") or {}).get("app_access_token", "")
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/device/show", method="POST",
                                     headers={"Authorization": f"Bearer {token}"})
        urllib.request.urlopen(req, timeout=2)
    except Exception:  # noqa: BLE001
        pass
    log.info("VoiceFlow is already running")
    return True


# ------------------------------------------------------------------- screens
_STYLE = """
<style>
*{box-sizing:border-box}body{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',Inter,sans-serif;
background:#f5f5f4;color:#1c1917;display:grid;place-items:center;min-height:100vh}
.card{background:#fff;border:1px solid #e7e5e4;border-radius:18px;padding:32px;width:min(420px,92vw);
box-shadow:0 1px 2px rgb(0 0 0/.04)}h1{font-size:20px;margin:16px 0 4px;letter-spacing:-.01em}
p{color:#78716c;margin:0 0 22px;font-size:14px}label{display:block;font-size:13px;font-weight:600;margin:14px 0 6px;color:#44403c}
input{width:100%;height:42px;border:1px solid #e7e5e4;border-radius:10px;padding:0 12px;font:inherit;outline:none}
input:focus{border-color:#7c5cff;box-shadow:0 0 0 3px #ede9fe}button{margin-top:22px;width:100%;height:44px;border:0;
border-radius:10px;background:#1c1917;color:#fff;font:600 15px inherit;cursor:pointer}button:disabled{opacity:.5}
.err{color:#dc2626;font-size:13px;margin-top:12px;min-height:1em}.hint{font-size:12px;color:#a8a29e;margin-top:14px}
ol{padding-left:20px;margin:0;font-size:14px;color:#44403c}li{margin:4px 0}a{color:#6d4aff}
.logo{width:44px;height:44px}.spin{width:28px;height:28px;border:3px solid #e7e5e4;border-top-color:#1c1917;
border-radius:50%;animation:s 0.8s linear infinite;margin:auto}@keyframes s{to{transform:rotate(360deg)}}
</style>"""
_LOGO = ('<svg class="logo" viewBox="0 0 32 32"><rect width="32" height="32" rx="9" fill="#1c1917"/><g fill="#fafaf9">'
         '<rect x="7" y="13" width="3" height="6" rx="1.5"/><rect x="12" y="9" width="3" height="14" rx="1.5"/>'
         '<rect x="17" y="6" width="3" height="20" rx="1.5"/><rect x="22" y="11" width="3" height="10" rx="1.5"/></g></svg>')

SETUP_HTML = f"""<!doctype html><html><head><meta charset="utf-8">{_STYLE}</head><body>
<form class="card" id="f">{_LOGO}
<div id="s1"><h1>Welcome to VoiceFlow</h1><p>Paste your invite link to connect this computer.</p>
<div id="link"><label>Invite link</label><input id="l" placeholder="https://…/join#…" autocomplete="off" spellcheck="false"></div>
<div id="manual" hidden><label>Website address</label><input id="u" placeholder="your-voiceflow.vercel.app" autocomplete="off">
<label>Access key</label><input id="k" type="password" placeholder="Your APP_ACCESS_TOKEN"></div></div>
<div id="s2" hidden><h1 id="hi">One more step</h1><p>VoiceFlow uses Google to turn your voice into text. You need your own key. It’s free and takes a minute.</p>
<ol><li><a href="#" id="g">Open Google AI Studio</a> and sign in with your Google account.</li><li>Click <b>Create API key</b>, then copy it.</li><li>Paste it here.</li></ol>
<label>Google key</label><input id="gk" type="password" autocomplete="off"></div>
<button id="b">Connect</button><div class="err" id="e"></div>
<div class="hint"><a href="#" id="t">Use a web address and access key instead</a></div></form>
<script>
const $ = (id) => document.getElementById(id); let step = 1, manual = false;
const show = (id, on) => {{ $(id).hidden = !on; }};
async function fill() {{
  if (step === 1 && !manual && !$('l').value) {{ const x = await window.pywebview.api.copied_link(); if (x && !$('l').value) $('l').value = x; }}
}}
window.addEventListener('pywebviewready', () => {{ $('l').focus(); fill(); }}); window.addEventListener('focus', () => window.pywebview && fill());
$('t').onclick = (ev) => {{ ev.preventDefault(); manual = !manual; show('link', !manual); show('manual', manual);
  $('t').textContent = manual ? 'Use an invite link instead' : 'Use a web address and access key instead'; }};
$('g').onclick = (ev) => {{ ev.preventDefault(); window.pywebview.api.open('https://aistudio.google.com/apikey'); }};
$('f').onsubmit = async (ev) => {{
  ev.preventDefault(); const b = $('b'), e = $('e'), api = window.pywebview.api;
  b.disabled = true; b.textContent = step === 1 ? 'Connecting… this can take a few seconds' : 'Checking the key…'; e.textContent = '';
  let r; try {{ r = step === 2 ? await api.save_key($('gk').value) : manual ? await api.pair($('u').value, $('k').value) : await api.pair($('l').value); }}
  catch (err) {{ r = {{ ok: false, error: String(err) }}; }}
  if (r.ok && r.need_key) {{ step = 2; show('s1', false); show('s2', true); show('t', false); if (r.name) $('hi').textContent = 'Hi ' + r.name + ', one more step'; $('gk').focus(); }}
  else if (r.ok) {{ document.body.innerHTML = '<div class="spin"></div>'; return; }}
  else e.textContent = r.error;
  b.disabled = false; b.textContent = step === 1 ? 'Connect' : 'Finish';
}};
</script></body></html>"""

LOADING_HTML = f"""<!doctype html><html><head><meta charset="utf-8">{_STYLE}</head>
<body><div class="spin"></div></body></html>"""

ERROR_HTML = f"""<!doctype html><html><head><meta charset="utf-8">{_STYLE}</head><body><div class="card">{_LOGO}
<h1>VoiceFlow couldn't start</h1><p>{{msg}}</p><p>Quit and open VoiceFlow again. If it keeps happening,
use “Sign out of this computer” in the menu-bar icon and connect again.</p></div></body></html>"""


def selftest() -> int:
    """Used by the automatic build to check the packaged app is complete: `VoiceFlow --selftest`."""
    problems = []
    for mod in ("app.main", "app.live", "listener", "overlay", "speech", "calls", "notes", "soundfile", "webview", "uvicorn", "google.genai",
                "google.genai.live", "websockets.asyncio.client", "supabase", "fastmcp", "updater", "version"):
        try:
            __import__(mod)
        except Exception as err:  # noqa: BLE001
            problems.append(f"{mod}: {err}")
    try:  # secure connections must work in the packaged app (certificate bundle present)
        urllib.request.urlopen("https://github.com", timeout=20, context=SSL_CONTEXT).close()
    except urllib.error.HTTPError:
        pass  # the server answered, so the secure connection itself worked
    except Exception as err:  # noqa: BLE001
        problems.append(f"https: {err}")
    try:  # Windows has no time-zone list of its own: without ours, nothing works there
        from zoneinfo import ZoneInfo
        for zone in ("Asia/Kolkata", "America/Los_Angeles"):
            ZoneInfo(zone)
    except Exception as err:  # noqa: BLE001
        problems.append(f"time zones: {err}")
    if IS_MAC and getattr(sys, "frozen", False) and not (resource_dir() / "vf-sysaudio").exists():
        problems.append("the call-audio helper (vf-sysaudio) is missing")
    if IS_WIN:
        for mod in ("pyaudiowpatch", "pycaw.pycaw"):
            try:
                __import__(mod)
            except Exception as err:  # noqa: BLE001
                problems.append(f"{mod}: {err}")
    web = resource_dir() / ("web" if getattr(sys, "frozen", False) else "frontend/dist") / "index.html"
    if not web.exists():
        problems.append(f"dashboard missing at {web}")
    try:
        from app.main import create_app
        create_app(desktop=DesktopApp())
    except Exception as err:  # noqa: BLE001
        problems.append(f"create_app: {err}")
    (data_dir() / "selftest.txt").write_text("\n".join(problems) or "OK", encoding="utf-8")
    print("\n".join(problems) or "SELFTEST OK")
    return 1 if problems else 0


def main() -> None:
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    log.info("VoiceFlow %s starting on %s (updates: %s)", VERSION, PLATFORM, UPDATE_URL or "off")
    DesktopApp().run()


if __name__ == "__main__":
    main()
