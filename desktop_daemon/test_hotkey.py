"""Headless test of the hotkey state machine (stubs out OS-specific modules)."""
import sys, time, types

for name in ("sounddevice", "pyperclip", "pystray"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["sounddevice"].InputStream = object
pyn = types.ModuleType("pynput"); kbm = types.ModuleType("pynput.keyboard")
class Key:
    def __init__(self, name): self.name = name
for n in ("alt", "alt_r", "alt_gr", "cmd", "ctrl", "shift", "space"):
    setattr(Key, n, Key(n))
class KeyCode:
    def __init__(self, char=None, vk=None): self.char, self.vk = char, vk
kbm.Key, kbm.KeyCode, kbm.Controller = Key, KeyCode, lambda: None
pyn.keyboard = kbm; sys.modules["pynput"] = pyn; sys.modules["pynput.keyboard"] = kbm

import listener as L
L.active_window = lambda: ("WhatsApp", "Chat")
L.chime = lambda *a: None

class FakeRec:
    def __init__(self, *a): self.started = 0; self.on = False
    def start(self): self.on = True; self.started = time.monotonic()
    def stop(self): self.on = False; return b"wav", 1.0
    level = 0.0
L.Recorder = FakeRec

cfg = dict(L.DEFAULTS, access_token="x", hotkey_mac="alt_r", hotkey_windows="alt_r", tap_to_toggle=False)
app = L.App(cfg); sent = []
app._finish = lambda: (sent.append(app.state), app.rec.stop(), app._reset())

def tap(hold=0.05, key=Key.alt_r):
    app.on_press(key); time.sleep(hold); app.on_release(key)

# 1. hold to talk
tap(0.4); assert sent == ["holding"], sent
# 2. single short tap = nothing
sent.clear(); tap(); time.sleep(0.6); assert sent == [] and app.state == "idle"
# 3. double tap -> hands-free, then tap to finish
tap(); tap(); assert app.state == "hands_free", app.state
time.sleep(0.3); app.on_press(Key.alt_r); assert sent == ["hands_free"], sent; app.on_release(Key.alt_r)
# 4. Right-Option + e (accent) cancels
sent.clear(); time.sleep(0.6)
app.on_press(Key.alt_r); app.on_press(KeyCode("e")); app.on_release(KeyCode("e")); time.sleep(0.4); app.on_release(Key.alt_r)
assert sent == [] and app.state == "idle"
# 5. AltGr is treated as Right Alt
tap(0.4, Key.alt_gr); assert sent == ["holding"]
# 6. combos
assert L.matches({"ctrl_l", "shift", "space"}, L.parse_hotkey("ctrl+shift+space"))
assert not L.matches({"ctrl_l", "space"}, L.parse_hotkey("ctrl+shift+space"))
# 7. Fn as hotkey (delivered via mac_intercept -> _key_down/_key_up)
app2 = L.App(dict(cfg, hotkey_mac="fn", hotkey_windows="fn")); sent2 = []
app2._finish = lambda: (sent2.append(app2.state), app2.rec.stop(), app2._reset())
app2._key_down("fn"); assert app2.overlay_snapshot()[0] == "listening"
time.sleep(0.4); app2._key_up("vk63"); app2._key_up("fn"); assert sent2 == ["holding"], sent2
assert app2.overlay_snapshot()[0] == "hidden"
app2.state = "busy"; assert app2.overlay_snapshot()[0] == "processing"
app2.error_until = time.monotonic() + 1; assert app2.overlay_snapshot()[0] == "error"
# 8. Left Option only (macOS reports it as plain "alt")
app3 = L.App(dict(cfg, hotkey_mac="alt_l", hotkey_windows="alt_l")); sent3 = []
app3._finish = lambda: (sent3.append(app3.state), app3.rec.stop(), app3._reset())
app3.on_press(Key.alt); time.sleep(0.4); app3.on_release(Key.alt); assert sent3 == ["holding"], sent3
app3.on_press(Key.alt_r); time.sleep(0.4); app3.on_release(Key.alt_r); assert sent3 == ["holding"], "right option must not trigger"
# Cmd held first, then Option (e.g. Cmd+Option+Esc) must not start dictation
app3.on_press(Key.cmd); app3.on_press(Key.alt); assert app3.state == "idle"; app3.on_release(Key.alt); app3.on_release(Key.cmd)
# 9. Tap-to-toggle with Control: tap starts, tap finishes, Esc cancels
app4 = L.App(dict(cfg, hotkey_mac="ctrl", hotkey_windows="ctrl", tap_to_toggle=True)); sent4 = []
app4._finish = lambda: (sent4.append(app4.state), app4.rec.stop(), app4._reset())
app4.on_press(Key.ctrl); app4.on_release(Key.ctrl)
assert app4.state == "hands_free" and app4.overlay_snapshot()[0] == "handsfree"
time.sleep(0.2); app4.on_press(Key.ctrl); assert sent4 == ["hands_free"], sent4; app4.on_release(Key.ctrl)
app4.on_press(Key.ctrl); app4.on_release(Key.ctrl); assert app4.state == "hands_free"
app4._key_down("esc"); app4._key_up("esc"); assert app4.state == "idle" and sent4 == ["hands_free"]
app4.on_press(Key.ctrl); time.sleep(0.4); app4.on_release(Key.ctrl); assert sent4 == ["hands_free", "holding"]  # hold still works
app4.on_press(Key.ctrl); app4.on_press(KeyCode("c")); app4.on_release(KeyCode("c")); app4.on_release(Key.ctrl)
assert app4.state == "idle"  # Ctrl+C does not start dictation
# 10. Red stop button on the pill finishes a hands-free dictation exactly once
app5 = L.App(dict(cfg, hotkey_mac="fn", hotkey_windows="fn", tap_to_toggle=True)); sent5 = []
app5._finish = lambda: (sent5.append(app5.state), app5.rec.stop(), setattr(app5, "state", "busy"))
app5._key_down("fn"); app5._key_up("fn"); assert app5.state == "hands_free"
app5.stop_from_pill(); assert sent5 == ["hands_free"] and app5.state == "busy"
app5.stop_from_pill(); app5._key_down("fn"); app5._key_up("fn"); assert sent5 == ["hands_free"], sent5  # no second paste
# 11. Missed key-up: the watchdog notices the key isn't held any more and finishes
import threading as _t
app6 = L.App(dict(cfg, hotkey_mac="fn", hotkey_windows="fn", tap_to_toggle=True)); sent6 = []
app6._finish = lambda: (sent6.append(app6.state), app6.rec.stop(), app6._reset())
physical = {"fn": True}
app6._physically_down = lambda k: physical.get(k)
_t.Thread(target=app6._release_watchdog, daemon=True).start()
app6._key_down("fn"); time.sleep(0.5)            # held (watchdog sees it down)
physical["fn"] = False; time.sleep(0.8)           # released, but the key-up event never arrives
assert sent6 == ["holding"] and app6.state == "idle", (sent6, app6.state)
# …but a key the OS never reports as held is never cut short
app7 = L.App(dict(cfg, hotkey_mac="fn", hotkey_windows="fn", tap_to_toggle=True)); sent7 = []
app7._finish = lambda: (sent7.append(app7.state), app7.rec.stop(), app7._reset())
app7._physically_down = lambda k: False
_t.Thread(target=app7._release_watchdog, daemon=True).start()
app7._key_down("fn"); time.sleep(1.0); assert sent7 == [] and app7.state == "holding"
app7._key_up("fn"); assert sent7 == ["holding"]

# 12. Pill: stop button drawn; only clicks near the red dot, only while listening, stop it
import overlay as O
r = O.PillRenderer(2.0)
for st in ("listening", "handsfree", "processing", "error"):
    assert r.render(st).size == (224, 72)
stops = []
a = O._Animator(lambda: ("listening", 0.3), 2.0, on_stop=lambda: stops.append(1))
a.step(); a.clicked(15); a.clicked(90); assert stops == [1], stops
a.last_state = "processing"; a.clicked(15); assert stops == [1]

# 13. Meeting shortcut: exact combinations only; never leaves a dictation behind when Fn/Option is the dictation key
app8 = L.App(dict(cfg, hotkey_mac="fn", hotkey_windows="fn", tap_to_toggle=True)); sent8, meet = [], []
app8._finish = lambda: (sent8.append(app8.state), app8.rec.stop(), app8._reset())
app8.on_meeting_key = lambda: meet.append(1)
assert app8._meeting_combo({"alt"}) and app8._meeting_combo({"fn"})
assert not any(app8._meeting_combo(x) for x in (set(), {"cmd"}, {"alt", "cmd"}, {"alt", "shift"}, {"fn", "ctrl"}))
app8.cfg["meeting_hotkey"] = "alt"; assert app8._meeting_combo({"alt"}) and not app8._meeting_combo({"fn"})
app8.cfg["meeting_hotkey"] = "off"; assert not app8._meeting_combo({"alt"})
app8._key_down("fn"); assert app8.state == "holding"
app8._meeting_key(); time.sleep(0.4); app8._key_up("fn")
assert meet == [1] and sent8 == [] and app8.state == "idle", (meet, sent8, app8.state)
# 14. Nothing said: nothing is sent or pasted
import numpy as np, io, wave
def wav(x):
    b = io.BytesIO(); w = wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(x.astype("int16").tobytes()); w.close(); return b.getvalue()
class Live:
    said = []; cancelled = 0; timing = {}
    def finish(self, dur, app, title, speech): Live.said.append(speech); return "hello"
    def cancel(self): Live.cancelled += 1
app9 = L.App(dict(cfg)); pasted = []; app9._insert = pasted.append
app9.rec.speech = None; L.Recorder.speech = staticmethod(lambda w, r: L.speech_seconds(np.frombuffer(w[44:], dtype="int16"), r))
app9._process(wav(np.random.default_rng(0).normal(0, 25, 32000)), 2.0, Live()); assert pasted == [] and Live.cancelled == 1 and app9.state == "idle"
t = np.arange(32000) / 16000; app9._process(wav(3000 * np.sin(2 * np.pi * 300 * t) * np.abs(np.sin(9 * t))), 2.0, Live()); assert pasted == ["hello"] and Live.said[0] > 0.5

# 14b. What is pasted ends with a space (once), and your own clipboard comes back
board = {"now": "mine"}; app10 = L.App(dict(cfg)); seen10 = []
L.clipboard_get, L.clipboard_set = (lambda: board["now"]), (lambda t: board.update(now=t))
import contextlib
class Kb:
    @contextlib.contextmanager
    def pressed(self, _): yield
    def press(self, _): seen10.append(board["now"])
    def release(self, _): ...
app10.kb = Kb()
app10._insert("Hello there."); app10._insert("And again\n"); assert seen10 == ["Hello there. ", "And again\n"], seen10
time.sleep(1); assert board["now"] == "mine", board
app10.cfg["paste"] = False; app10._insert("Copied only"); assert board["now"] == "Copied only"

# 15. A missed release must never leave the hotkey dead (it used to need a restart, or changing the key)
def fresh(spec, really=None):
    a = L.App(dict(cfg, hotkey_mac=spec, hotkey_windows=spec, tap_to_toggle=True, live=False)); a.done = []
    a._finish = lambda: (a.done.append(a.state), a.rec.stop(), a._reset())
    a._really_held = really or (lambda code: None)
    return a
def works(a, key):
    """Tap to start, tap to finish."""
    n, seen = len(a.done), []
    for _ in range(2):
        if key == "fn": a._fn_down(); a._key_up("fn")
        else: a.on_press(key); a.on_release(key)
        seen.append(a.state)
    return seen == ["hands_free", "idle"] and len(a.done) == n + 1 and a.state == "idle"
# typing "?" quickly: Shift is let go first, so the same key comes back up as "/"
for spec, key in (("ctrl", Key.ctrl), ("fn", "fn"), ("alt_r", Key.alt_r)):
    a = fresh(spec)
    a.on_press(Key.shift); a.on_press(KeyCode("?", 44)); a.on_release(Key.shift); a.on_release(KeyCode("/", 44))
    assert works(a, key) and not a.pressed and not a._codes, (spec, a.pressed)
    a.on_press(KeyCode("e", 14)); a.on_press(KeyCode("\u00b4", 14)); a.on_release(KeyCode("e", 14)); assert works(a, key)
# a release that never arrives (password field, lock screen): the keyboard itself says it isn't held
a = fresh("ctrl", lambda code: False); a.on_press(KeyCode("x", 7)); a.on_press(Key.cmd); a._codes[55] = "cmd_l"
assert works(a, Key.ctrl) and not a.pressed
a = fresh("ctrl"); a.on_press(KeyCode("x", 7)); a._down_at["x"] -= 6; assert works(a, Key.ctrl)   # …or it was very long ago
# but a key that really is held still means "not a dictation"
a = fresh("ctrl", lambda code: True); a.on_press(KeyCode("x", 7)); a.on_press(Key.ctrl); assert a.state == "idle"
a.on_release(Key.ctrl); a.on_release(KeyCode("x", 7)); assert works(a, Key.ctrl)
# the hotkey's own release is missed: at the second tap, after the stop button, and during a quick first tap
for spec, name in (("fn", "fn"), ("ctrl", "ctrl_l")):
    down = {"now": False}
    a = fresh(spec); a._physically_down = lambda k, d=down: d["now"]
    _t.Thread(target=a._release_watchdog, daemon=True).start()
    a._key_down(name); a._key_up(name); a._key_down(name); assert a.done == ["hands_free"] and a.active
    time.sleep(0.9); assert not a.active and not a.pressed
    a._key_down(name); a.stop_from_pill(); time.sleep(0.9); assert not a.pressed and not a.active and a.state == "idle"
    down["now"] = True; a._key_down(name); time.sleep(0.4); down["now"] = False; time.sleep(0.9)
    assert a.done[-1] == "holding" and a.state == "idle" and not a.pressed, (spec, a.done, a.state)   # held, then let go: finished
    n = len(a.done); a._key_down(name); time.sleep(0.9)                                     # a quick tap: still listening
    assert a.state == "hands_free" and len(a.done) == n and not a.active, (spec, a.state)
    a._key_down(name); a._key_up(name); assert a.done[-1] == "hands_free" and a.state == "idle"
a = fresh("fn"); a.pressed.add("fn"); assert works(a, "fn")

print("hotkey state machine OK")
