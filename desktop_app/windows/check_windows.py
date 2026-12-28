"""Uses VoiceFlow on a real Windows computer the way a friend would, from the installer to a finished meeting.

    python desktop_app/windows/check_windows.py dist/VoiceFlow-Setup.exe

The website and Google are stand-ins on this computer (Google's answer is always the same sentence);
everything else is real: installer, window, keyboard, microphone, clipboard, Notepad.
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "desktop_app"), str(ROOT / "desktop_daemon"), str(ROOT / "backend")]
SETUP = Path(sys.argv[1]).resolve()
EXE = Path(os.environ["LOCALAPPDATA"]) / "Programs/VoiceFlow/VoiceFlow.exe"
DATA = Path(os.environ["APPDATA"]) / "VoiceFlow"
LOG = DATA / "voiceflow.log"
SITE, GOOGLE = 9100, 9200
SAID = "Let's meet Thursday at 3 PM with Binge Labs."
GOOGLE_KEY = "AIzaSyFriendsOwnGoogleKey0123456789"
problems: list[str] = []
user32 = ctypes.windll.user32
user32.SetProcessDPIAware()


def result(ok, text, fatal=True):
    print(("PASS " if ok else "FAIL " if fatal else "NOTE ") + text, flush=True)
    if not ok and fatal:
        problems.append(text)
    return ok


def picture(name):
    from PIL import ImageGrab
    buf = io.BytesIO()
    ImageGrab.grab().quantize(64).save(buf, "PNG")
    print(f"PICTURE {name} {base64.b64encode(buf.getvalue()).decode()}", flush=True)


def log_text() -> str:
    return LOG.read_text(encoding="utf-8", errors="replace") if LOG.exists() else ""


def wait_for(what, seconds, every=0.25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            got = what()
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
        time.sleep(every)
    return None


# ---------------------------------------------------------------- stand-ins
def serve(app, port):
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    wait_for(lambda: server.started, 20, 0.05)


def pretend_google():
    api = FastAPI()
    api.state.asked = []

    @api.get("/{rest:path}")
    async def about(rest: str):
        return {"name": rest.split("/", 1)[-1]}

    @api.post("/{rest:path}")
    async def generate(rest: str, request: Request):
        body = await request.json()
        api.state.asked.append((rest, request.headers.get("x-goog-api-key")))
        text = json.dumps(body)
        if '"responseMimeType": "application/json"' in text:
            out = json.dumps({"title": "Weekly plan", "executive_summary": ["Meet on Thursday."], "topics": [], "decisions": [],
                              "action_items": [{"item": "Book the room", "owner": "Vansh", "timeline": "Thursday"}], "follow_up_email": ""})
        elif "00:0" in text or "transcri" in text.lower()[-6000:] and "Dictation audio" not in text:
            out = f"[00:02] Vansh (You): {SAID}"
        else:
            out = SAID
        return {"candidates": [{"content": {"role": "model", "parts": [{"text": out}]}, "finishReason": "STOP"}]}
    serve(api, GOOGLE)
    return api


def pretend_website():
    import app.main as main
    from app.config import Settings
    from tests.test_app import FakeGemini, FakeRepo

    async def key_problem(key, _model):
        return "" if key == GOOGLE_KEY else "Google doesn't accept that key."
    main.key_problem = key_problem
    repo = FakeRepo()
    s = Settings(owner_name="Ojas", app_access_token="owner-key", gemini_api_key="OWNERS-GOOGLE-KEY", frontend_dist="/nonexistent",
                 public_base_url=f"http://127.0.0.1:{SITE}", _env_file=None)
    web = main.create_app(repo=repo, gemini=FakeGemini(), settings=s)

    async def upload_link(self, path):
        return f"http://127.0.0.1:{SITE}/upload/{path}"
    FakeRepo.recording_upload_url = upload_link

    @web.put("/upload/{path}")
    async def upload(path: str, request: Request):
        FakeRepo.files[path] = await request.body()
        return {}
    serve(web, SITE)
    return repo


def call(port, path, key, body=None, method=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                                 data=None if body is None else json.dumps(body).encode())
    return json.loads(urllib.request.urlopen(req, timeout=60).read())


# ---------------------------------------------------------------- windows, keys, mouse, sound
def window(title, visible=True):
    h = user32.FindWindowW(None, title)
    return h if h and (not visible or user32.IsWindowVisible(h)) else 0


def rect(h):
    from ctypes import wintypes
    r = wintypes.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def click(x, y):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.1)
    user32.mouse_event(2, 0, 0, 0, 0)
    user32.mouse_event(4, 0, 0, 0, 0)
    time.sleep(0.2)


def front(h):
    left, top, right, _ = rect(h)
    click((left + right) // 2, top + 12)   # its title bar


def keys():
    from pynput.keyboard import Controller, Key
    return Controller(), Key


def tap(*combo, hold=0.05):
    kb, _ = keys()
    for k in combo:
        kb.press(k)
        time.sleep(0.03)
    time.sleep(hold)
    for k in reversed(combo):
        kb.release(k)
    time.sleep(0.1)


def set_clipboard(text):
    import pyperclip
    pyperclip.copy(text)


def get_clipboard():
    import pyperclip
    return pyperclip.paste()


def speech_file():
    path = Path(os.environ["TEMP"]) / "speech.wav"
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$s.SetOutputToWaveFile('{path}'); $s.Speak('Let us meet on Thursday at three P M with Binge Labs, and bring the plan for next week.'); $s.Dispose()"],
                   check=True)
    return path


def microphone() -> bool:
    try:
        import sounddevice as sd
        print("  sound devices:", [(d["name"], d["max_input_channels"]) for d in sd.query_devices()])
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16"):
            return True
    except Exception as err:  # noqa: BLE001
        print("  no microphone:", err)
        return False


def say(path):
    """Plays into the virtual cable, which is also the microphone."""
    import winsound
    winsound.PlaySound(str(path), winsound.SND_FILENAME)


# ---------------------------------------------------------------- the check
def running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq VoiceFlow.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
    return [int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"VoiceFlow.exe"')]


def start(*args):
    env = {**os.environ, "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{GOOGLE}"}
    return subprocess.Popen([str(EXE), *args], env=env, cwd=EXE.parent)


def why_not(p):
    print("  still running:", p.poll() is None, "exit code:", p.poll(), "| log file:", LOG.exists(), "| processes:", running())
    print("  files:", len(list(EXE.parent.rglob("*"))), "| settings folder:", [f.name for f in DATA.glob("*")] if DATA.exists() else None)
    for args in (["--selftest"], []):
        try:
            r = subprocess.run([str(EXE), *args], capture_output=True, text=True, timeout=60, cwd=EXE.parent)
            print("  run", args, "->", r.returncode, r.stdout[-3000:], r.stderr[-3000:])
        except subprocess.TimeoutExpired as err:
            print("  run", args, "-> kept running", (err.stdout or b"")[-3000:], (err.stderr or b"")[-3000:])
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-WinEvent -FilterHashtable @{LogName='Application';Level=1,2} -MaxEvents 5 | "
                        "Format-List TimeCreated,ProviderName,Message"], capture_output=True, text=True)
    print(r.stdout[-4000:])


def install():
    t0 = time.monotonic()
    code = subprocess.run([str(SETUP), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=600).returncode
    result(code == 0 and EXE.exists(), f"the installer works without admin rights ({time.monotonic() - t0:.0f} s)")


def set_up(repo) -> str:
    link = call(SITE, "/api/friends", "owner-key", {"name": "Vansh"})["link"]
    key = link.split("#")[1]
    set_clipboard(f"Hi Vansh! Try VoiceFlow. Open this on your laptop:\n{link}")
    t0 = time.monotonic()
    p = start()
    h = wait_for(lambda: window("VoiceFlow"), 60)
    result(bool(h), f"VoiceFlow opens its window ({time.monotonic() - t0:.0f} s)")
    if not h:
        picture("no_window")
        why_not(p)
        raise SystemExit("VoiceFlow doesn't open")
    time.sleep(6)
    left, top, right, bottom = rect(h)
    area = (ctypes.c_long * 4)()
    user32.SystemParametersInfoW(0x30, 0, area, 0)
    result(left >= -8 and top >= -8 and right <= area[2] + 8 and bottom <= area[3] + 8, f"the whole window fits on a small screen {rect(h)} of {list(area)}")
    from pynput.keyboard import Key
    middle_x, middle_y = (left + right) // 2, (top + bottom) // 2 + 15
    front(h)
    time.sleep(1)
    picture("setup")
    click(middle_x, middle_y + 88)     # Connect: the link was filled in from the clipboard
    time.sleep(6)
    picture("google_key")
    set_clipboard(GOOGLE_KEY)
    click(middle_x, middle_y + 95)     # the box for the Google key
    tap(Key.ctrl_l, "v")
    tap(Key.enter)
    ok = wait_for(lambda: json.loads(urllib.request.urlopen("http://127.0.0.1:47821/api/health", timeout=2).read())["ok"], 90)
    result(bool(ok), "it connects with the invite link and the friend's own Google key")
    if not ok:
        picture("not_connected")
    wait_for(lambda: "Ready." in log_text(), 30)
    result("Ready." in log_text(), "it is ready to dictate")
    time.sleep(5)
    picture("welcome")
    cloud = json.loads((DATA / "settings.json").read_text(encoding="utf-8")).get("cloud", {})
    result(not any("supabase" in k for k in cloud) and "OWNERS" not in json.dumps(cloud), f"no database keys on this computer ({sorted(cloud)})")
    return key


def check_log():
    for bad in ("Meeting notes unavailable", "Floating indicator unavailable", "Menu-bar/tray icon unavailable", "Key handling failed",
                "Call detection unavailable", "Call detection isn't available", "Can't tell which apps play sound", "Can't record the other people",
                "Traceback"):
        result(bad not in log_text(), f"log is free of “{bad}”")


def notepad():
    subprocess.Popen(["notepad.exe"])
    h = wait_for(lambda: user32.FindWindowW("Notepad", None), 20)
    time.sleep(2)
    left, top, right, bottom = rect(h)
    click((left + right) // 2, (top + bottom) // 2)
    return h


def typed_text():
    from pynput.keyboard import Key
    set_clipboard("")
    tap(Key.ctrl_l, "a")
    tap(Key.ctrl_l, "c")
    time.sleep(0.4)
    return get_clipboard()


def check_dictation(key, mic, speech, google):
    from pynput.keyboard import Key
    notepad()
    if not mic:
        result(False, "no microphone here: dictation not tested", fatal=False)
        return
    set_clipboard("what I had copied")
    tap(Key.ctrl_r)
    time.sleep(1.0)
    say(speech)
    picture("listening")
    tap(Key.ctrl_r)
    wait_for(lambda: "characters" in log_text(), 40)
    time.sleep(1.5)
    kept = get_clipboard()
    got = typed_text()
    picture("notepad")
    result(got.strip() == SAID, f"tap Right Ctrl, talk, tap again: the text lands in Notepad ({got!r})")
    result(kept == "what I had copied", f"…and what you had copied is still on the clipboard ({kept!r})", fatal=False)
    result(all(k == GOOGLE_KEY for _, k in google.state.asked), "only the friend's own Google key is used")
    day = wait_for(lambda: (d := call(SITE, "/api/dictations/recent", key)) and d, 20)
    result(bool(day) and day[0]["app_context"] == "Notepad", f"it's saved on the website under their name ({day and day[0]['app_context']})")

    # say nothing
    tap(Key.end)
    before = typed_text()
    tap(Key.right)
    tap(Key.ctrl_r)
    time.sleep(1.5)
    tap(Key.ctrl_r)
    time.sleep(7)
    result(typed_text() == before, "a silent dictation pastes nothing")
    # hold to talk
    kb, _ = keys()
    tap(Key.right)
    count = log_text().count("characters")
    kb.press(Key.ctrl_r)
    time.sleep(0.8)
    say(speech)
    kb.release(Key.ctrl_r)
    wait_for(lambda: log_text().count("characters") > count, 40)
    time.sleep(1.5)
    got = typed_text()
    result(got.count("Thursday") == 2, "holding the key works too, and pastes once")
    result(got == f"{SAID} {SAID} ", f"two dictations in a row have a space between and after them ({got!r})")


def check_stuck_keys(mic):
    """Typing "?" and letting go of Shift first used to switch the hotkey off for good."""
    if not mic:
        return
    from pynput.keyboard import Key
    for vk, up in ((0x10, 0), (0xBF, 0), (0x10, 2), (0xBF, 2)):   # Shift, the /? key
        user32.keybd_event(vk, 0, up, 0)
        time.sleep(0.05)
    before = log_text().count("tap again")
    tap(Key.ctrl_r)
    time.sleep(1.5)
    result(log_text().count("tap again") == before + 1, "the hotkey still works after typing “?”")
    tap(Key.esc)
    time.sleep(0.5)


def state(key):
    return call(47821, "/api/device/notes", key)


def loudest(key, seconds):
    top, end = {"mic": 0.0, "others": 0.0}, time.monotonic() + seconds
    while time.monotonic() < end:
        s = state(key)
        top = {k: max(v, round(s[k], 2)) for k, v in top.items()}
        time.sleep(0.1)
    return top


def check_meeting(key, mic, speech):
    if not mic:
        return
    from pynput.keyboard import Key
    before = typed_text()
    tap(Key.right)
    tap(Key.alt_l, "m")
    got = wait_for(lambda: state(key)["state"] == "recording", 10)
    result(bool(got), "Alt + M starts recording a meeting")
    threading.Thread(target=say, args=(speech,)).start()
    heard = loudest(key, 6)
    picture("recording")
    result(heard["mic"] > 0.2, f"your voice is heard {heard}")
    tap(Key.alt_l, "m")
    t0 = time.monotonic()
    done = wait_for(lambda: next((m for m in call(SITE, "/api/activity", key)["meetings"] if m["status"] == "completed"), None), 90, 0.5)
    result(bool(done) and done["title"] == "Weekly plan", f"Alt + M again: the minutes are ready {time.monotonic() - t0:.0f} s later ({done and done['title']})")
    time.sleep(2)
    picture("minutes")
    result(typed_text() == before, "…and no “m” is typed")


def pretend_zoom(seconds, speech):
    """A program called Zoom.exe that uses the microphone and plays the other side of the call."""
    import shutil
    zoom = Path(sys.base_prefix) / "Zoom.exe"
    shutil.copy(Path(sys.base_prefix) / "python.exe", zoom)
    code = ("import sys, time, winsound, sounddevice as sd\n"
            "with sd.InputStream(samplerate=16000, channels=1, dtype='int16', callback=lambda *a: None):\n"
            "    winsound.PlaySound(sys.argv[2], winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)\n"
            "    time.sleep(float(sys.argv[1]))\n")
    return subprocess.Popen([str(zoom), "-c", code, str(seconds), str(speech)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def check_call(key, mic, speech):
    if not mic:
        return
    p = pretend_zoom(32, speech)
    seen = wait_for(lambda: state(key)["call"], 15)
    if not seen:
        from calls import WindowsMicApps
        print("  using the microphone:", WindowsMicApps()._in_use(), "| playing:", WindowsMicApps().mixer.playing(), "| Zoom running:", p.poll() is None)
        r = subprocess.run(["reg", "query", "HKCU\\" + WindowsMicApps.KEY, "/s"], capture_output=True, text=True)
        print(r.stdout[-2500:])
    if not result(seen == "Zoom", f"a call in another app is noticed ({seen})"):
        print("  Zoom said:", p.communicate()[0])
        return
    time.sleep(1.5)
    picture("call_card")
    call(47821, "/api/device/notes/start", key, {})
    heard = loudest(key, 8)
    print("  on the call:", state(key))
    result(state(key)["state"] == "recording", "taking notes of it starts")
    result(heard["others"] > 0.2, f"the other side of the call is heard {heard}")
    p.wait()
    over = time.monotonic()
    ended = wait_for(lambda: state(key)["state"] == "idle", 45, 0.5)
    result(bool(ended), f"hanging up finishes the recording by itself ({time.monotonic() - over:.0f} s)")
    print("  after:", state(key))


def check_window():
    h = window("VoiceFlow")
    user32.PostMessageW(h, 0x10, 0, 0)   # the X button
    time.sleep(2)
    result(not window("VoiceFlow") and bool(running()), "closing the window keeps VoiceFlow running")
    n = len(running())
    start()
    back = wait_for(lambda: window("VoiceFlow"), 30)
    time.sleep(3)
    result(bool(back), "opening it again brings the window back")
    result(len(running()) <= n, f"…without starting it twice ({n} → {len(running())})")


def check_update():
    """The automatic update: swap in the new version while VoiceFlow is closed, then start it again."""
    from updater import Updater
    old = running()
    folder = DATA / "updates"
    folder.mkdir(exist_ok=True)
    (folder / "pending.json").write_text("{}")
    u = Updater("0.0.1", "", DATA, None)
    real_exe, real_pid = sys.executable, os.getpid
    sys.executable, os.getpid = str(EXE), lambda: old[0]
    try:
        u._install_windows(SETUP, quietly=True)
    finally:
        sys.executable, os.getpid = real_exe, real_pid
    time.sleep(3)
    result(running() == old, "an update waits until VoiceFlow has closed")
    stamp = len(log_text())
    for pid in old:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    fresh = wait_for(lambda: "Ready." in log_text()[stamp:], 180, 1)
    if not fresh:
        for name in ("apply.log", "install.log"):
            f = folder / name
            print(f"--- {name} ---\n", f.read_text(encoding="utf-8", errors="replace")[-5000:] if f.exists() else "missing")
        print("  processes:", running())
    result(bool(fresh) and running() and running() != old, "then it installs, starts again and is ready")
    result(not (folder / "pending.json").exists(), "…and is marked as done")
    result(not window("VoiceFlow"), "…in the tray, without a window popping up")


def main():
    for cls in ("CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass"):   # the build machine's own terminal is in the way
        while h := user32.FindWindowW(cls, None):
            if user32.IsIconic(h) or not user32.IsWindowVisible(h):
                break
            user32.ShowWindow(h, 6)
            time.sleep(0.5)
    install()
    google, repo = pretend_google(), pretend_website()
    mic = microphone()
    result(mic, "there is a (virtual) microphone to test with", fatal=False)
    speech = speech_file()
    key = set_up(repo)
    for step in (check_log, lambda: check_dictation(key, mic, speech, google), lambda: check_stuck_keys(mic),
                 lambda: check_meeting(key, mic, speech),
                 lambda: check_call(key, mic, speech), check_window, check_log, check_update):
        try:
            step()
        except Exception as err:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            result(False, f"{getattr(step, '__name__', 'step')}: {err!r}")
            picture("error")


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit) as err:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        problems.append(repr(err))
        picture("error")
    print("--- log ---\n" + "\n".join(ln[:300] for ln in log_text().splitlines()[-90:] if "httpx" not in ln))
    print("ALL GOOD" if not problems else "PROBLEMS:\n- " + "\n- ".join(problems), flush=True)
    subprocess.run(["taskkill", "/F", "/IM", "VoiceFlow.exe"], capture_output=True)
    os._exit(1 if problems else 0)
