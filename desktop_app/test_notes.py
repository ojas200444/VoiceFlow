"""Tests for call detection, the recorder and the "take notes" card.  python test_notes.py"""
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notes as N  # noqa: E402
from calls import MAC_APPS, WIN_APPS, Activity, CallWatcher, identify  # noqa: E402

# ---------------------------------------------------------------- which app is it?
assert identify("com.microsoft.teams2.modulehost", MAC_APPS)[0] == "Microsoft Teams"
assert identify("us.zoom.xos", MAC_APPS) == ("Zoom", "call")
assert identify("net.whatsapp.WhatsApp", MAC_APPS) == ("WhatsApp", "chat")
assert identify("com.google.Chrome.helper", MAC_APPS) == ("Chrome", "browser")
assert identify("com.apple.VoiceMemos", MAC_APPS) is None and identify("com.electron.wispr-flow", MAC_APPS) is None
assert identify("MSTeams_8wekyb3d8bbwe", WIN_APPS)[0] == "Microsoft Teams"
assert identify("5319275A.WhatsAppDesktop_cv1g1gvanyjgm", WIN_APPS)[0] == "WhatsApp"


# ---------------------------------------------------------------- when does a call start and end?
class World:
    def __init__(self):
        self.t, self.apps, self.log = 0.0, [], []
        self.w = CallWatcher(lambda: self.apps, lambda n: self.log.append(("start", n)),
                             lambda n, sure: self.log.append(("quiet", n)), lambda n: self.log.append(("end", n)),
                             clock=lambda: self.t)

    def run(self, seconds, *apps):
        self.apps = list(apps)
        for _ in range(int(seconds / 1.5)):
            self.t += 1.5
            self.w.tick()
        return self.log


teams = Activity("Microsoft Teams", "call", True, True)
w = World()
assert w.run(6, teams) == [("start", "Microsoft Teams")]
w.run(600, teams)
w.run(9, Activity("Microsoft Teams", "call", False, True))     # muted for a moment: nothing happens
w.run(60, teams)
assert w.log == [("start", "Microsoft Teams")]
assert w.run(20)[-1] == ("end", "Microsoft Teams") and len(w.log) == 2
assert w.run(6, Activity("Zoom", "call", True, True))[-1] == ("start", "Zoom")   # the next call is noticed too

w = World()   # voice note, dictating in a browser, watching a video: not calls
w.run(30, Activity("WhatsApp", "chat", True, False))
w.run(30, Activity("Chrome", "browser", True, False), Activity("Safari", "browser", False, True))
assert w.log == []
assert w.run(9, Activity("WhatsApp", "chat", True, True)) == [("start", "WhatsApp")]   # a WhatsApp call is
w.run(60, Activity("WhatsApp", "chat", False, True))
assert w.log[-1] == ("quiet", "WhatsApp")                       # microphone released for long: ask

w = World()   # Windows: no word on sound, so chats and browsers need longer unless the title gives it away
w.run(9, Activity("Chrome", "browser", True, None))
assert w.log == []
assert w.run(9, Activity("Edge", "browser", True, None, hint=True)) == [("start", "Edge")]
w.run(30)
assert w.log[-1] == ("quiet", "Edge") and w.w.current is None

# ---------------------------------------------------------------- resampling and mixing
for rate, channels in ((48000, 2), (44100, 2), (16000, 1), (48000, 1)):
    t = np.arange(rate * 2) / rate
    tone = (np.sin(2 * np.pi * 440 * t) * 12000).astype(np.int16)
    raw = np.repeat(tone, channels).tobytes()
    conv, out = N.Resampler(rate, channels), []
    for i in range(0, len(raw), 1764 * channels):
        out.append(conv(raw[i:i + 1764 * channels]))
    y = np.concatenate(out)
    assert abs(y.size - 32000) < 100, (rate, y.size)
    peak = np.argmax(np.abs(np.fft.rfft(y[:16000].astype(float))))
    assert abs(peak - 440) <= 1 and y.max() > 10000, (rate, channels, peak, y.max())

tr = N.Track()
tr.add(np.full(1000, 7, np.int16))
got = tr.take(1500)
assert got[:1000].min() == 7 and got[1000:].max() == 0          # gaps become silence
tr.add(np.full(N.RATE * 5, 9, np.int16))
tr.take(1600)
assert tr.size <= N.Track.KEEP                                   # a backlog doesn't build up into a delay


# ---------------------------------------------------------------- a whole call, with a pretend backend
class Backend(BaseHTTPRequestHandler):
    up, got, polls = True, [], 0

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.reply(200 if Backend.up else 503, {"id": "m1"})
        if Backend.up:
            Backend.got.append((self.headers["Authorization"], body))

    def do_GET(self):
        Backend.polls += 1
        self.reply(200, {"status": "completed" if Backend.polls > 1 else "processing", "title": "Contract review"})

    def reply(self, code, obj):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def log_message(self, *a): ...


srv = HTTPServer(("127.0.0.1", 0), Backend)
threading.Thread(target=srv.serve_forever, daemon=True).start()


class FakeSource:
    """Pretend sound of the call: a tone, delivered in real time."""

    def __init__(self, sink, amp=8000):
        self.sink, self.amp, self.on = sink, amp, False

    def start(self):
        self.on = True

        def feed():
            t0, sent = time.monotonic(), 0
            while self.on:
                due = int((time.monotonic() - t0) * N.RATE)
                self.sink((np.sin(np.arange(sent, due) * 0.2) * self.amp).astype(np.int16))
                sent = due
                time.sleep(0.05)
        threading.Thread(target=feed, daemon=True).start()

    def stop(self):
        self.on = False

    restart = start


class FakeMicRecorder(N.CallRecorder):
    def _open_mic(self, look_again=False):
        self.src = FakeSource(self.mic.add, 3000)
        self.src.start()

    def _close_mic(self):
        self.src.stop()


def wait_for(what, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


folder, opened = Path(tempfile.mkdtemp()), []
c = N.NotesController(folder, lambda: f"http://127.0.0.1:{srv.server_port}", lambda: "tok",
                      lambda: FakeMicRecorder(folder, FakeSource), opened.append)
ready = c._tell_when_ready
c._tell_when_ready = lambda mid: ready(mid, every=0.1)

assert c.card() is None
c.call_started("Microsoft Teams")
assert c.card()["title"] == "Microsoft Teams call" and [b[0] for b in c.card()["buttons"]] == ["start", "dismiss"]
c.do("dismiss")
assert wait_for(lambda: c.card() is None)
c.call_started("Microsoft Teams")                    # same call: don't nag
assert c.card() is None and c.recorder is None
c.call_ended("Microsoft Teams")
c.call_started("Microsoft Teams")                    # a new call: ask again
c.do("start")                                        # …"Take notes"
assert wait_for(lambda: c.recorder is not None and c.recorder.elapsed > 0)
assert wait_for(lambda: c.card() and c.card().get("compact")), c.card()
c.do("mark", note="price agreed")
time.sleep(6)
st = c.status()
assert st["state"] == "recording" and st["mic"] > 0.2 and st["others"] > 0.4 and not st["only_you"], st
c.call_quiet("Microsoft Teams")
assert c.card()["title"] == "Has the call ended?"
c.call_started("Microsoft Teams")
assert wait_for(lambda: c.card()["compact"], 1)
c.call_ended("Microsoft Teams")                      # hanging up finishes by itself
assert wait_for(lambda: Backend.got), "nothing uploaded"
auth, body = Backend.got[0]
assert auth == "Bearer tok" and b"price agreed" in body and b'filename="call-' in body
mp3 = body[body.index(b"audio/mp3") + 13:]
Path(folder / "check.mp3").write_bytes(mp3)
import soundfile as sf  # noqa: E402

info = sf.info(str(folder / "check.mp3"))
assert 5.5 < info.duration < 8.5 and info.samplerate == 16000, info
data, _ = sf.read(str(folder / "check.mp3"))
assert 0.25 < np.abs(data).max() < 0.5               # both voices are in there (3000 + 8000)
(folder / "check.mp3").unlink()
assert wait_for(lambda: c.card() and c.card()["title"] == "Your notes are ready"), c.card()
c.do("open")
assert wait_for(lambda: opened == ["/meetings/m1"]) and not c.busy
assert not list(folder.glob("call-*")), "local copy should be gone once it's saved"

# offline: the recording stays on this computer and goes up later
Backend.up, Backend.got = False, []
c.do("start", auto=False)
assert wait_for(lambda: c.recorder is not None)
time.sleep(5.6)
c.do("stop")
assert wait_for(lambda: c.card() and c.card()["title"] == "Saved on this computer"), c.card()
kept = list(folder.glob("call-*.mp3"))
assert len(kept) == 1 and wait_for(lambda: not c.busy)
import os  # noqa: E402

os.utime(kept[0], (time.time() - 600,) * 2)
Backend.up = True
c.start_recovery()
assert wait_for(lambda: Backend.got) and wait_for(lambda: not list(folder.glob("call-*")))

# news about finished notes waits for its turn: it must not cover the question about a new call
c._hide()
c._offered.clear()
c.call_started("Webex")
threading.Thread(target=c._show_when_free, args=({"title": "Your notes are ready", "buttons": []}, 5), daemon=True).start()
time.sleep(1.3)
assert c.card()["title"] == "Webex call"
c.do("dismiss")
assert wait_for(lambda: c.card() and c.card()["title"] == "Your notes are ready")
c.call_ended("Webex")
time.sleep(1.2)

# pop-up switched off: calls are noticed (tray menu) but nothing appears
c.enabled = lambda: False
c._hide()
c.call_started("Zoom")
assert c.card() is None and c.status()["call"] == "Zoom"

# a broken microphone is reported, not crashed on
c._tell_when_ready = lambda mid: None
c._hide()
c.make_recorder = lambda: type("Bad", (N.CallRecorder,), {"_open_mic": lambda self, look_again=False: 1 / 0})(folder, None)
c.do("start")
assert wait_for(lambda: c.card() and c.card()["title"] == "Couldn't start recording") and c.recorder is None
print("calls + notes OK")
