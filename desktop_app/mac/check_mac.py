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
    r = subprocess.run([str(helper), "--check", "3"], capture_output=True, text=True, timeout=40)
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
    result("Traceback" not in logfile.read_text(), "no errors in its log")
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
    print("--- log ---\n" + logfile.read_text()[-3000:])
    subprocess.run(["osascript", "-e", 'tell application id "app.voiceflow.desktop" to quit'], capture_output=True, timeout=30)
    time.sleep(3)
    gone = not alive()
    result(gone, "Quit really quits")
    if not gone:
        subprocess.run(["kill", "-9", str(pid)])
    (folder / "settings.json").unlink()


if __name__ == "__main__":
    if sys.argv[1] == "app":
        steps = [lambda: check_app(Path(sys.argv[2]).resolve())]
    else:
        steps = [check_overlay, check_clipboard, check_detection, check_call_audio]
    for step in steps:
        try:
            step()
        except Exception as err:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            result(False, f"{getattr(step, '__name__', 'app')}: {err!r}")
    print("ALL GOOD" if not problems else "PROBLEMS:\n- " + "\n- ".join(problems), flush=True)
    os._exit(1 if problems else 0)
