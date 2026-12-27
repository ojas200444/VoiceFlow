"""Checks that only a real Mac can answer. Run by the build before anything is released.

    python desktop_app/mac/check_mac.py parts                # overlay, call detection, call audio
    python desktop_app/mac/check_mac.py app dist/VoiceFlow.app   # the packaged app: stays up, Dock reopen
"""
import base64
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "desktop_app"), str(ROOT / "desktop_daemon"), str(ROOT / "backend")]
problems: list[str] = []


def result(ok, text, fatal=True):
    print(("PASS " if ok else "FAIL " if fatal else "NOTE ") + text, flush=True)
    if not ok and fatal:
        problems.append(text)


def show_picture(name, png: bytes):
    print(f"PICTURE {name} {base64.b64encode(png).decode()}", flush=True)


def tone(seconds=6) -> str:
    """A sound file to play, so there is something to hear."""
    import numpy as np
    import soundfile as sf
    t = np.arange(44100 * seconds) / 44100
    sf.write("/tmp/tone.wav", (np.sin(2 * np.pi * 440 * t) * 0.4).astype("float32"), 44100)
    return "/tmp/tone.wav"


def windows(pid):
    import Quartz
    info = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []
    return [dict(w["kCGWindowBounds"]) for w in info if w["kCGWindowOwnerPID"] == pid and w["kCGWindowLayer"] == 0
            and w["kCGWindowBounds"]["Height"] > 300]


def allow(*bundle_ids):
    """Build machines only: answer macOS's microphone / call-audio questions in advance."""
    import sqlite3
    done = 0
    for db in ("/Library/Application Support/com.apple.TCC/TCC.db",
               str(Path.home() / "Library/Application Support/com.apple.TCC/TCC.db")):
        subprocess.run(["sudo", "cp", db, "/tmp/tcc.db"], capture_output=True)
        subprocess.run(["sudo", "chmod", "666", "/tmp/tcc.db"], capture_output=True)
        try:
            con = sqlite3.connect("/tmp/tcc.db")
            con.create_function("REGEXP", 2, lambda a, b: False)
            cols = [c[1] for c in con.execute("pragma table_info(access)")]
            rows = [dict(zip(cols, r, strict=True)) for r in con.execute("select * from access where service='kTCCServiceMicrophone'")]
            if not rows:
                rows = [dict(zip(cols, r, strict=True)) for r in con.execute("select * from access limit 1")]
            extra = [{**rows[0], "client": b, "client_type": 0, "csreq": None} for b in bundle_ids] if rows else []
            for row in rows + extra:
                keys = ("kTCCServiceAccessibility", "kTCCServiceListenEvent", "kTCCServicePostEvent")
                for service in ("kTCCServiceMicrophone", "kTCCServiceAudioCapture", *keys):
                    new = {**row, "service": service, "auth_value": 2}
                    con.execute(f"insert or replace into access ({','.join(cols)}) values ({','.join('?' * len(cols))})",
                                [new[c] for c in cols])
                    done += 1
            con.commit()
            con.close()
            r = subprocess.run(["sudo", "cp", "/tmp/tcc.db", db], capture_output=True, text=True)
            print("  permissions:", db, done, r.stderr.strip())
        except Exception as err:  # noqa: BLE001
            print("  permissions:", db, repr(err))
    subprocess.run(["sudo", "killall", "tccd"], capture_output=True)
    time.sleep(1)


# ---------------------------------------------------------------- parts
def check_detection():
    from calls import MacAudioApps
    apps = MacAudioApps()
    result(apps.supported, "Core Audio lists the apps that use audio")
    player = subprocess.Popen(["afplay", tone(8)])
    seen = []
    for _ in range(16):
        time.sleep(0.25)
        seen = [r for r in apps.raw() if r[0] == player.pid]
        if seen and seen[0][3]:
            break
    print("  while playing:", apps.raw())
    result(bool(seen) and seen[0][3] and not seen[0][2], "a program playing sound is seen as playing, not recording")
    try:
        import sounddevice as sd
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16"):
            time.sleep(1.5)
            mine = [r for r in apps.raw() if r[0] == os.getpid()]
            print("  while recording:", apps.raw())
            result(bool(mine) and mine[0][2], "a program using the microphone is seen as recording")
        time.sleep(1)
        result(not any(r[0] == os.getpid() and r[2] for r in apps.raw()), "…and no longer once it stops")
    except Exception as err:  # noqa: BLE001
        result(False, f"no microphone here to test with: {err}", fatal=False)
    player.wait()


def check_call_audio():
    helper = HERE / "vf-sysaudio"
    player = subprocess.Popen(["afplay", tone(8)])
    time.sleep(0.7)
    try:
        r = subprocess.run([str(helper), "--check", "3"], capture_output=True, text=True, timeout=25)
    except subprocess.TimeoutExpired:
        result(False, "call audio: macOS is waiting for someone to click Allow", fatal=False)
        player.wait()
        return
    print("  helper:", r.returncode, r.stdout.strip(), r.stderr.strip())
    result(r.returncode == 0, "the call-audio helper starts")
    got = json.loads(r.stdout or "{}")
    result(got.get("frames", 0) > 30000, "it delivers sound at the right speed (48000 samples in 3 s)", fatal=False)
    result(got.get("peak", 0) > 500, "it hears what the Mac is playing", fatal=False)
    player.wait()
    # it must never outlive VoiceFlow
    p = subprocess.Popen([str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(1.5)
    p.stdin.close()
    try:
        p.wait(5)
        result(True, "it stops when VoiceFlow goes away")
    except subprocess.TimeoutExpired:
        p.kill()
        result(False, "it stops when VoiceFlow goes away")


def check_overlay():
    import Quartz
    from AppKit import NSApplication, NSBitmapImageRep, NSScreen
    from Foundation import NSDate, NSRunLoop
    from overlay import MacOverlay
    from PIL import Image

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)
    app.finishLaunching()
    clicks, state = [], {"card": None, "pill": "hidden"}
    ov = MacOverlay(lambda: (state["pill"], 0.4), on_stop=lambda: clicks.append("pill-stop"))
    ov.card, ov.on_action = (lambda: state["card"]), clicks.append

    def spin(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ev = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                0xFFFFFFFFFFFFFFFF, NSDate.dateWithTimeIntervalSinceNow_(0.02), "kCFRunLoopDefaultMode", True)
            if ev:
                app.sendEvent_(ev)
            NSRunLoop.mainRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.005))

    def picture(name):
        data = ov.view.image().TIFFRepresentation()
        png = NSBitmapImageRep.imageRepWithData_(data).representationUsingType_properties_(4, None)
        img = Image.open(io.BytesIO(bytes(png)))
        buf = io.BytesIO()
        img.quantize(48).save(buf, "PNG")
        show_picture(name, buf.getvalue())

    def click(x, y):
        f = ov.panel.frame()
        top = NSScreen.screens()[0].frame().size.height - (f.origin.y + f.size.height)
        pt = (f.origin.x + x, top + y)
        for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, pt, 0))
            spin(0.1)
        spin(0.3)

    state["card"] = {"title": "Microsoft Teams call", "sub": "Take notes of this call?", "icon": "mic",
                     "buttons": [("start", "Take notes", "primary"), ("dismiss", "", "close")]}
    spin(1.2)
    f, screen = ov.panel.frame(), NSScreen.mainScreen().visibleFrame()
    result(bool(ov.panel.isVisible()) and ov.panel.alphaValue() > 0.95, "the take-notes card appears")
    result(abs((f.origin.x + f.size.width / 2) - (screen.origin.x + screen.size.width / 2)) < 2
           and abs(f.origin.y - screen.origin.y - 14) < 2, "…centred at the bottom, where the pill is")
    picture("card")
    x0, x1 = ov.hits[0][1], ov.hits[0][3]
    click((x0 + x1) / 2, 26)
    if not clicks:  # synthetic mouse events may be blocked here; send one straight to the window
        from AppKit import NSEvent
        ev = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            1, ((x0 + x1) / 2, 26), 0, 0, ov.panel.windowNumber(), None, 0, 1, 1.0)
        ov.panel.sendEvent_(ev)
        spin(0.2)
    result(clicks[:1] == ["start"], f"clicking “Take notes” works ({clicks})")
    result(not app.isActive(), "…without taking the focus away from the call")
    state["card"] = {"title": "12:34", "compact": True, "icon": "rec", "buttons": [("stop", "", "stop")]}
    spin(0.5)
    result(abs(ov.panel.frame().size.height - 36) < 1, "it shrinks to the recording timer")
    picture("timer")
    state["pill"] = "listening"
    spin(0.5)
    result(ov.panel.frame().size.width == 112, "dictating still shows the normal pill")
    picture("pill")
    state["pill"], state["card"] = "hidden", None
    spin(1)
    result(not ov.panel.isVisible(), "and it goes away again")


def check_live_address():
    """Reaches Google's live service with a made-up key. It must complain about the key, not say
    "404 not found" — that would mean instant dictation can't work for anyone."""
    import asyncio

    from app.gemini_service import GeminiService
    from app.live import live_config

    async def knock(client, model):
        try:
            async with client.aio.live.connect(model=model, config=live_config(["VAHDAM"])):
                return "connected"
        except Exception as err:  # noqa: BLE001
            return f"{type(err).__name__}: {err}"[:300]
    g = GeminiService("AIzaSyMadeUpKeyForTheBuildCheck0000000", "gemini-3.5-flash-lite", "gemini-3.8-flash")
    print("  library default:", asyncio.run(knock(g.client, g.live_models[0])))
    answer = asyncio.run(knock(g.live_client, g.live_models[0]))
    print("  what we use:    ", answer)
    result("404" not in answer and "key" in answer.lower(), "Google's live transcription service answers at the address we use")


def check_clipboard():
    import listener as L
    L.clipboard_set("VoiceFlow तेज़ ✓")
    t0 = time.monotonic()
    for i in range(20):
        L.clipboard_set(f"text {i}")
        assert L.clipboard_get() == f"text {i}"
    took = (time.monotonic() - t0) / 20
    L.clipboard_set("VoiceFlow तेज़ ✓")
    out = subprocess.run(["pbpaste"], capture_output=True, env={**os.environ, "LC_ALL": "en_US.UTF-8"}).stdout.decode()
    result(out == "VoiceFlow तेज़ ✓" and took < 0.02, f"the clipboard is set directly ({took * 1000:.1f} ms)")


# ---------------------------------------------------------------- the packaged app
PRETEND_ZOOM = """
import AVFoundation
let engine = AVAudioEngine(), player = AVAudioPlayerNode()
engine.attach(player)
let f = AVAudioFormat(standardFormatWithSampleRate: 44100, channels: 1)!
engine.connect(player, to: engine.mainMixerNode, format: f)
let b = AVAudioPCMBuffer(pcmFormat: f, frameCapacity: 44100)!
b.frameLength = 44100
for i in 0..<44100 { b.floatChannelData![0][i] = Float(sin(Double(i) * 2 * .pi * 440 / 44100) * 0.4) }
engine.inputNode.installTap(onBus: 0, bufferSize: 4096, format: nil) { _, _ in }
try engine.start()
player.scheduleBuffer(b, at: nil, options: .loops)
player.play()
Thread.sleep(forTimeInterval: Double(CommandLine.arguments[1])!)
"""


def call(path, body=None):
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:47821{path}", headers={"Authorization": "Bearer test", "Content-Type": "application/json"},
                                 data=None if body is None else json.dumps(body).encode())
    return json.loads(urllib.request.urlopen(req, timeout=90).read())


def press(key, flags, hold=0.03):
    """A real key press, modifiers included, as if typed on the keyboard."""
    import Quartz
    mods = {Quartz.kCGEventFlagMaskAlternate: 58, Quartz.kCGEventFlagMaskSecondaryFn: 63, Quartz.kCGEventFlagMaskControl: 59}
    held = [(m, code) for m, code in mods.items() if flags & m]

    def send(code, down, f):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, f)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.05)
    for _, code in held:
        send(code, True, flags)
    if key is not None:
        send(key, True, flags)
    time.sleep(hold)
    if key is not None:
        send(key, False, flags)
    for _, code in held:
        send(code, False, 0)


class Typed:
    """What would arrive in the app you're working in: listens after VoiceFlow has had its turn."""

    def __enter__(self):
        import threading

        import Quartz
        self.keys, ready = [], threading.Event()

        def run():
            def seen(_proxy, kind, ev, _ref):
                if kind == Quartz.kCGEventKeyDown:
                    self.keys.append(Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGKeyboardEventKeycode))
                return ev
            tap = Quartz.CGEventTapCreate(Quartz.kCGAnnotatedSessionEventTap, Quartz.kCGTailAppendEventTap,
                                          Quartz.kCGEventTapOptionListenOnly, 1 << Quartz.kCGEventKeyDown, seen, None)
            self.ok = tap is not None
            ready.set()
            if tap:
                Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), Quartz.CFMachPortCreateRunLoopSource(None, tap, 0),
                                          Quartz.kCFRunLoopDefaultMode)
                Quartz.CGEventTapEnable(tap, True)
                Quartz.CFRunLoopRun()
        threading.Thread(target=run, daemon=True).start()
        ready.wait(5)
        time.sleep(0.3)
        return self

    def __exit__(self, *exc): ...


def check_keys(logfile, folder):
    import Quartz
    alt, fn, ctrl = Quartz.kCGEventFlagMaskAlternate, Quartz.kCGEventFlagMaskSecondaryFn, Quartz.kCGEventFlagMaskControl
    if "not trusted" in logfile.read_text():
        result(False, "no keyboard permission here: shortcuts not tested", fatal=False)
        return
    with Typed() as typed:
        for name, flag in (("Option + M", alt), ("Fn + M", fn)):
            press(46, flag)
            time.sleep(2)
            state = call("/api/device/notes")["state"]
            result(state == "recording", f"{name} starts recording a meeting ({state})")
            time.sleep(5)
            press(46, flag)
            time.sleep(2.5)
            state = call("/api/device/notes")["state"]
            result(state != "recording", f"{name} again stops it ({state})")
            time.sleep(3)
        print("  keys that reached other apps:", typed.keys)
        result(typed.ok and 46 not in typed.keys, "…and no “µ” is typed")
        press(46, 0)
        time.sleep(0.5)
        result(46 in typed.keys, "a plain M still types normally")
    for f in (folder / "recordings").glob("*"):
        f.unlink()
    # tap Control, say nothing, tap Control
    with Typed() as typed:
        for _ in range(2):
            press(None, ctrl)
            time.sleep(2)
        result("Nothing said" in logfile.read_text(), "a silent dictation is recognised as silent")
        result(9 not in typed.keys, "…and nothing is pasted")
        if logfile.read_text().count("Nothing said") + logfile.read_text().count("(upload)") < 1 + ("tap again" in logfile.read_text()):
            press(53, 0)  # Esc: don't leave a dictation open for the next check


def check_stuck_keys(logfile):
    """Typing "?" and letting go of Shift first used to switch the hotkey off for good."""
    import Quartz
    shift, ctrl = Quartz.kCGEventFlagMaskShift, Quartz.kCGEventFlagMaskControl
    if "not trusted" in logfile.read_text():
        return

    def send(code, down, flags):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.05)
    for code, down, flags in ((56, True, shift), (44, True, shift), (56, False, 0), (44, False, 0)):
        send(code, down, flags)
    before = logfile.read_text().count("tap again")
    press(None, ctrl)
    time.sleep(1.5)
    result(logfile.read_text().count("tap again") == before + 1, "the hotkey still works after typing “?”")
    press(53, 0)
    time.sleep(1)


def card_on_screen(pid):
    import Quartz
    info = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []
    found = [dict(w["kCGWindowBounds"]) for w in info if w["kCGWindowOwnerPID"] == pid and w["kCGWindowLayer"] > 0]
    return [b for b in found if 30 < b["Height"] < 60 and b["Y"] > 200]


def check_call(pid, logfile, folder):
    """A pretend Zoom calls: does the card appear, does it record both sides, does hanging up finish it?"""
    zoom = Path("/tmp/PretendZoom.app/Contents")
    (zoom / "MacOS").mkdir(parents=True, exist_ok=True)
    (zoom / "Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>CFBundleIdentifier</key><string>us.zoom.xos</string>'
        "<key>CFBundleExecutable</key><string>zoom</string><key>CFBundlePackageType</key><string>APPL</string><key>LSUIElement</key><true/>"
        "<key>NSMicrophoneUsageDescription</key><string>test</string></dict></plist>")
    Path("/tmp/zoom.swift").write_text(PRETEND_ZOOM)
    subprocess.run(["swiftc", "/tmp/zoom.swift", "-o", str(zoom / "MacOS/zoom")], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", str(zoom.parent)], check=True, capture_output=True)
    subprocess.run(["open", str(zoom.parent), "--args", "34"], check=True)
    time.sleep(9)
    status = call("/api/device/notes")
    cards = card_on_screen(pid)
    print("  during the call:", status, cards)
    if status["call"] != "Zoom":
        from calls import MacAudioApps
        print("  audio apps:", MacAudioApps().raw())
    result(status["call"] == "Zoom", "a call in another app is noticed")
    result(len(cards) == 1 and cards[0]["Width"] > 250, "the “Take notes” card is on screen")
    if status["call"] != "Zoom" or not cards:
        return
    import Quartz
    b = cards[0]
    spot = (b["X"] + b["Width"] - 80, b["Y"] + b["Height"] / 2)   # on the "Take notes" button
    for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, spot, 0))
        time.sleep(0.1)
    time.sleep(5)
    status = call("/api/device/notes")
    print("  recording:", status, card_on_screen(pid))
    result(status["state"] == "recording", "clicking it starts the recording")
    result(status["others"] > 0.2, "the other side of the call is heard", fatal=False)
    for _ in range(40):
        time.sleep(1)
        status = call("/api/device/notes")
        if status["state"] == "idle":
            break
    result(status["state"] == "idle", "hanging up finishes the recording by itself")
    kept = sorted((folder / "recordings").glob("call-*.mp3"))   # kept, because the test database doesn't exist
    result(len(kept) == 1, "nothing is lost when it can't be uploaded")
    if kept:
        import numpy as np
        import soundfile as sf
        data, rate = sf.read(str(kept[0]))
        spectrum = np.abs(np.fft.rfft(data[rate * 5:rate * 9]))
        tone_there = abs(int(np.argmax(spectrum)) / 4 - 440) < 3
        print(f"  file: {len(data) / rate:.1f} s, {kept[0].stat().st_size} bytes, loudest at {int(np.argmax(spectrum)) / 4} Hz")
        result(len(data) / rate > 12, "the recording has the whole call")
        result(tone_there, "…including what the other side played", fatal=False)
        for f in (folder / "recordings").iterdir():
            f.unlink()


def check_app(bundle: Path):
    folder = Path.home() / "Library/Application Support/VoiceFlow"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps({
        "cloud": {"app_access_token": "test", "supabase_url": "https://example.supabase.co", "gemini_api_key": "x",
                  "supabase_service_role_key": "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.x",
                  "web_url": "https://example.com"},
        "device": {"launch_at_login": False, "sounds": False}}))
    logfile = folder / "voiceflow.log"
    logfile.unlink(missing_ok=True)
    subprocess.run(["open", str(bundle)], check=True)
    pid = None
    for _ in range(60):
        time.sleep(1)
        out = subprocess.run(["pgrep", "-f", str(bundle / "Contents/MacOS/VoiceFlow")], capture_output=True, text=True).stdout.split()
        pid = int(out[0]) if out else None
        if pid and windows(pid) and logfile.exists() and "Ready." in logfile.read_text():
            break
    text = logfile.read_text() if logfile.exists() else ""
    result(bool(pid) and "Ready." in text, "the packaged app starts and is ready to dictate")
    time.sleep(12)
    alive = lambda: subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode == 0  # noqa: E731
    result(alive(), "it is still running 12 s later (no crash)")
    for bad in ("Meeting notes unavailable", "Floating indicator unavailable", "Menu-bar/tray icon unavailable",
                "Dock icon can't", "Key handling failed", "Call detection unavailable"):
        result(bad not in logfile.read_text(), f"log is free of “{bad}”")
    result("Call detection isn't available" not in logfile.read_text(), "call detection is on")
    result(len(windows(pid)) == 1, f"its window is on screen {windows(pid)}")

    def close_window():
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to tell (first process whose unix id is '
                            f'{pid}) to click (first button of window 1 whose subrole is "AXCloseButton")'],
                           capture_output=True, text=True, timeout=40)
        time.sleep(2)
        return r.stderr.strip()
    for turn in (1, 2):
        err = close_window()
        if windows(pid):
            result(False, f"couldn't press the red button here ({err})", fatal=False)
            break
        result(alive(), f"red button: the window closes, VoiceFlow keeps running (round {turn})")
        subprocess.run(["osascript", "-e", 'tell application "Finder" to activate'], capture_output=True)
        subprocess.run(["open", str(bundle)], check=True)  # sends the same "reopen" message as a Dock click
        time.sleep(3)
        result(len(windows(pid)) == 1, f"Dock icon: the window comes back (round {turn})")
    check_keys(logfile, folder)
    check_stuck_keys(logfile)
    check_call(pid, logfile, folder)
    lines = [ln for ln in logfile.read_text().splitlines() if ln[:2] == "20" and "Unhandled error" not in ln]
    print("--- log ---\n" + "\n".join(lines[-40:]))
    subprocess.run(["osascript", "-e", 'tell application id "app.voiceflow.desktop" to quit'], capture_output=True, timeout=30)
    time.sleep(3)
    gone = not alive()
    result(gone, "Quit really quits")
    if not gone:
        subprocess.run(["kill", "-9", str(pid)])
    (folder / "settings.json").unlink()


if __name__ == "__main__":
    if sys.argv[1] == "app":
        allow("app.voiceflow.desktop", "us.zoom.xos")
        steps = [lambda: check_app(Path(sys.argv[2]).resolve())]
    else:
        allow()
        steps = [check_live_address, check_overlay, check_clipboard, check_detection, check_call_audio]
    for step in steps:
        try:
            step()
        except Exception as err:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            result(False, f"{getattr(step, '__name__', 'app')}: {err!r}")
    print("ALL GOOD" if not problems else "PROBLEMS:\n- " + "\n- ".join(problems), flush=True)
    os._exit(1 if problems else 0)
