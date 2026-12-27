"""Tests for call detection, the recorder and the "take notes" card.  python test_notes.py"""
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "desktop_daemon")]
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
lulls = []
w.w.on_lull = lambda: lulls.append(w.t)
over = w.t
assert w.run(20)[-1] == ("end", "Microsoft Teams") and len(w.log) == 2
assert len(lulls) == 1 and lulls[0] - over <= 4.5               # a head start before we're sure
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


# ---------------------------------------------------------------- Windows: microphone from the privacy record, sound from the mixer
from calls import WindowsMicApps  # noqa: E402


class PretendWindows(World):
    """using / playing are changed by the test, as apps would."""

    def __init__(self):
        super().__init__()
        self.using, self.chains, self.broken = [], [], False
        me = self

        class Mixer:
            def playing(self):
                if me.broken:
                    raise OSError("no mixer")
                return me.chains
        self.apps_now = WindowsMicApps(Mixer(), clock=lambda: self.t)
        self.apps_now._in_use, self.apps_now._titles = (lambda: self.using), (lambda: "")
        self.w.source = self.apps_now

    def live(self, seconds, using=(), playing=()):
        self.using, self.chains = list(using), list(playing)
        for _ in range(int(seconds / 1.5)):
            self.t += 1.5
            self.w.tick()
        return self.log


TEAMS, HELPER = "MSTeams_8wekyb3d8bbwe", ["msedgewebview2.exe", "ms-teams.exe", "svchost.exe"]
p = PretendWindows()
assert p.live(6, [TEAMS], [HELPER]) == [("start", "Microsoft Teams")]
p.live(300, [TEAMS], [HELPER])
p.live(30, [], [HELPER])                         # microphone let go while muted: the call still has sound
assert len(p.log) == 1
assert p.live(12)[-1] == ("end", "Microsoft Teams") and len(p.log) == 2          # hung up: over within seconds, no question
p = PretendWindows()                             # sound only starts later (waiting in the lobby)
p.live(30, [TEAMS])
assert p.live(30, [TEAMS], [HELPER]) == [("start", "Microsoft Teams")] and p.live(12)[-1] == ("end", "Microsoft Teams")
p = PretendWindows()                             # the mixer never answers: careful, as before
p.broken = True
assert p.live(60, [TEAMS]) == [("start", "Microsoft Teams")] and p.live(30)[-1] == ("quiet", "Microsoft Teams")
p = PretendWindows()                             # VoiceFlow's own window recording isn't "Edge"; a WhatsApp voice note isn't a call
assert p.live(60, [r"C:#Edge#msedgewebview2.exe".rsplit("#", 1)[-1]], [["msedgewebview2.exe", "VoiceFlow.exe"]]) == []
assert p.live(9, ["5319275A.WhatsAppDesktop_cv1g1gvanyjgm"]) == []
p.live(6)
assert p.live(9, ["5319275A.WhatsAppDesktop_cv1g1gvanyjgm"], [["msedgewebview2.exe", "WhatsApp.Root.exe"]]) == [("start", "WhatsApp")]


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

    parts, transcripts, parts_ok = [], [], True

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/meetings/part":
            Backend.parts.append(body)
            offset = float(body.split(b'name="offset"')[1].split(b"\r\n")[2])
            self.reply(200 if Backend.parts_ok else 503, {"text": f"[{offset:.0f}] words {len(Backend.parts)}"})
            return
        if self.path == "/api/meetings/transcript":
            Backend.transcripts.append(json.loads(body))
            self.reply(200, {"id": "m2"})
            return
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
    """Pretend voice, delivered in real time."""

    def __init__(self, sink, amp=8000):
        self.sink, self.amp, self.on = sink, amp, False

    def start(self):
        self.on = True

        def feed():
            t0, sent = time.monotonic(), 0
            while self.on:
                due = int((time.monotonic() - t0) * N.RATE)
                at = np.arange(sent, due)   # goes up and down like syllables do
                self.sink((np.sin(at * 0.2) * (0.15 + 0.85 * np.abs(np.sin(at * 0.0004))) * self.amp).astype(np.int16))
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
c.do("start")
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

# transcribed while it's going on: at the end only the last bit is left, and no recording is uploaded
class PartsRecorder(FakeMicRecorder):
    PART, PART_MAX, PART_MIN = 2, 3, 1


c._hide()
c.make_recorder = lambda: PartsRecorder(folder, FakeSource, transcribe=c.transcribe_part)
Backend.got, Backend.polls = [], 0
c.do("toggle")                                       # the keyboard shortcut
assert wait_for(lambda: c.recorder is not None) and not c._auto
c.call_started("Zoom")                               # …pressed before joining: still ends with the call
assert c._auto and wait_for(lambda: len(Backend.parts) >= 2, 12), len(Backend.parts)
time.sleep(1.5)
n = len(Backend.parts)
c.call_lull()
assert wait_for(lambda: len(Backend.parts) == n + 1, 2), "the lull should send what's there"
c.call_ended("Zoom")
assert wait_for(lambda: Backend.transcripts), "no transcript sent"
sent = Backend.transcripts[0]
lines = sent["transcript"].splitlines()
offsets = [int(x[1:x.index("]")]) for x in lines]
assert len(lines) >= 3 and offsets == sorted(offsets) and offsets[0] == 0 and sent["duration"] > 5, sent
assert b"words 1" in Backend.parts[1], "each part should know what came before"
assert wait_for(lambda: not c.busy) and Backend.got == [] and not list(folder.glob("call-*"))

# a part that can't be transcribed: the whole recording is sent instead, nothing is lost
Backend.parts_ok, Backend.transcripts = False, []
c.do("toggle")
assert wait_for(lambda: c.recorder is not None)
time.sleep(5.5)
c.do("toggle")
assert wait_for(lambda: Backend.got, 15) and Backend.transcripts == []
Backend.parts_ok = True
assert wait_for(lambda: not c.busy)

# Windows isn't sure the call is over and nobody answers: finished once it has been silent for a while
c.ASK_FOR, c.SILENCE = 0.4, 0.6
c.call_started("Slack")
c.do("start")
assert wait_for(lambda: c.recorder is not None)
r = c.recorder
type(r).silent_for = property(lambda self: getattr(self, "quiet", 0.0))
c.call_quiet("Slack", sure=False)
assert c.card()["title"] == "Has the call ended?"
time.sleep(1.5)
assert c.recorder is r                                # someone is still talking: it goes on
r.quiet = 99
assert wait_for(lambda: c.recorder is None)
c.call_started("Slack")
c.do("start")
assert wait_for(lambda: c.recorder is not None)
c.recorder.quiet = 99
c.call_quiet("Slack", sure=False)
c.do("dismiss")                                       # "Keep going"
time.sleep(1.5)
assert c.recorder is not None
c.do("discard")
assert wait_for(lambda: c.recorder is None)
time.sleep(1)
c._hide()
c._offered.clear()

# discarded: nothing more leaves this computer
Backend.got, Backend.parts = [], []
c.do("start")
assert wait_for(lambda: c.recorder is not None)
time.sleep(1.2)
c.do("discard")
time.sleep(1)
assert Backend.parts == [] and Backend.got == [] and not list(folder.glob("call-*"))

# pressed twice by accident
c.do("toggle")
assert wait_for(lambda: c.recorder is not None)
c.do("toggle")
assert wait_for(lambda: c.card() and c.card()["title"] == "Recording stopped"), c.card()
c._hide()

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
