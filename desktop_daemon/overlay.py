"""Floating "listening" pill at the bottom-centre of the screen (Wispr Flow style).

* listening  → live waveform bars + red recording dot
* hands-free → same, with a pulsing ring around the dot
* processing → bars ripple quietly + spinner
* error      → turns red for a moment

The pill never takes keyboard focus, so pasting still goes to the app you were typing
in. While listening, the red dot is a stop button: click it to finish the dictation.

The same panel also shows small cards in the same spot ("Teams call — take notes?", the
recording timer…). A card is a plain dict, see `render_card`; dictation always comes first.  One renderer (Pillow) draws every frame; a thin
native shim shows it — an NSPanel on macOS, a layered Tk window on Windows.
"""
from __future__ import annotations

import io
import math
import platform
import threading
import time
from collections import deque
from typing import Callable

from PIL import Image, ImageDraw, ImageFont

W, H = 112, 36            # size in points
BARS, BAR_W, BAR_GAP = 11, 2.6, 3.2
MARGIN_BOTTOM = 14        # gap above the Dock / taskbar

Snapshot = Callable[[], tuple[str, float]]   # returns (state, mic level 0..1)
STOP_HIT = 40             # the right-most 40 pt of the pill (around the red dot) is the stop button


class PillRenderer:
    def __init__(self, scale: float = 2.0):
        self.s = scale
        self.levels: deque[float] = deque([0.0] * BARS, maxlen=BARS)
        self.smoothed = 0.0
        self.t0 = time.monotonic()

    def push_level(self, level: float) -> None:
        # quick attack, slower release — feels like a real VU meter
        a = 0.6 if level > self.smoothed else 0.25
        self.smoothed += (level - self.smoothed) * a
        self.levels.append(self.smoothed)

    def render(self, state: str) -> Image.Image:
        s, t = self.s, time.monotonic() - self.t0
        img = Image.new("RGBA", (round(W * s), round(H * s)), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        bg = (176, 32, 38, 245) if state == "error" else (18, 18, 18, 240)
        d.rounded_rectangle((0, 0, W * s - 1, H * s - 1), radius=H * s / 2, fill=bg,
                            outline=(255, 255, 255, 46), width=max(1, round(s)))

        # waveform bars
        x0 = 15 * s
        cy = H * s / 2
        for i in range(BARS):
            if state in ("listening", "handsfree"):
                lvl = list(self.levels)[i]
                # centre bars a little taller so it reads as a voice shape
                shape = 0.55 + 0.45 * math.sin(math.pi * (i + 0.5) / BARS)
                h = 3 + 19 * min(1.0, lvl * shape * 1.4)
            elif state == "processing":
                h = 3 + 3.5 * (0.5 + 0.5 * math.sin(t * 7 - i * 0.6))
            else:
                h = 3
            x = x0 + i * (BAR_W + BAR_GAP) * s
            d.rounded_rectangle((x, cy - h * s / 2, x + BAR_W * s, cy + h * s / 2),
                                radius=BAR_W * s / 2, fill=(255, 255, 255, 235))

        # right-hand indicator
        cx = (W - 18) * s
        if state in ("listening", "handsfree"):
            # red stop button: click it to finish
            pulse = 0.5 + 0.5 * math.sin(t * 5)
            if state == "handsfree":
                rr = (9.5 + 1.0 * pulse) * s
                d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=(255, 69, 58, 140), width=round(1.2 * s))
            r = 7.2 * s
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 69, 58, 255))
            q = (2.3 + 0.25 * pulse) * s
            d.rounded_rectangle((cx - q, cy - q, cx + q, cy + q), radius=0.8 * s, fill=(255, 255, 255, 245))
        elif state == "processing":
            for k in range(8):  # rotating dot spinner
                ang = 2 * math.pi * k / 8
                fade = ((k - t * 10) % 8) / 8
                r = 1.25 * s
                px, py = cx + 5.6 * s * math.cos(ang), cy + 5.6 * s * math.sin(ang)
                d.ellipse((px - r, py - r, px + r, py + r), fill=(255, 255, 255, int(60 + 195 * fade)))
        elif state == "error":
            d.rounded_rectangle((cx - 1.2 * s, cy - 6 * s, cx + 1.2 * s, cy + 2 * s), radius=1.2 * s, fill="white")
            d.ellipse((cx - 1.4 * s, cy + 3.6 * s, cx + 1.4 * s, cy + 6.4 * s), fill="white")
        return img


# ---------------------------------------------------------------------- cards
_FONTS = {
    "Darwin": (["/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc"],
               ["/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc"]),
    "Windows": (["segoeui.ttf", "arial.ttf"], ["seguisb.ttf", "segoeuib.ttf", "arialbd.ttf"]),
}
_LINUX = (["DejaVuSans.ttf"], ["DejaVuSans-Bold.ttf"])
_font_cache: dict[tuple, ImageFont.FreeTypeFont] = {}


def _font(px: float, bold: bool = False):
    key = (round(px), bold)
    if key not in _font_cache:
        font = None
        for name in _FONTS.get(platform.system(), _LINUX)[1 if bold else 0]:
            try:
                font = ImageFont.truetype(name, round(px))
                if name.endswith("SFNS.ttf"):  # one variable font holds every weight
                    try:
                        axes = font.get_variation_axes()
                        font.set_variation_by_axes([
                            (600 if bold else 400) if b"eight" in a["name"]
                            else min(max(17, a["minimum"]), a["maximum"]) if b"ptical" in a["name"] else a["default"]
                            for a in axes])
                    except Exception:  # noqa: BLE001 — regular weight is fine
                        pass
                break
            except OSError:
                continue
        _font_cache[key] = font or ImageFont.load_default(round(px))
    return _font_cache[key]


CARD_H = 52
AA = 2  # drawn this much larger, then scaled down: smooth edges


def render_card(card: dict, scale: float, blink: bool = True):
    """Draw a card. Returns (image, width, height, hits); hits = [(action, x0, y0, x1, y1)] in points.

    card = {"title": str, "sub": str | None, "icon": "mic" | "rec" | "spin" | "ok" | "warn",
            "buttons": [(action, label, "primary" | "plain" | "stop" | "close")]}
    """
    k = scale * AA
    title, sub, buttons = card.get("title", ""), card.get("sub") or "", card.get("buttons") or []
    f_title, f_sub, f_btn = _font(13 * k, True), _font(11.5 * k), _font(12.5 * k, True)
    compact = card.get("compact", False)
    h = 36 if compact else CARD_H
    text_w = max(f_title.getlength(title), f_sub.getlength(sub) if sub else 0) / k

    x = 14 + (14 if compact else 30) + (8 if compact else 10) + text_w + (10 if compact else 16)
    placed = []
    for action, label, style in buttons:
        w = 24 if style in ("stop", "close") else f_btn.getlength(label) / k + 26
        placed.append((action, label, style, x, w))
        x += w + (4 if style == "stop" else 6)
    width = math.ceil(x + (4 if buttons else 0))

    img = Image.new("RGBA", (round(width * k), round(h * k)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def box(x0, y0, x1, y1, r, **kw):
        d.rounded_rectangle((x0 * k, y0 * k, x1 * k - 1, y1 * k - 1), radius=r * k, **kw)

    def dot(cx, cy, r, **kw):
        d.ellipse(((cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k), **kw)

    box(0, 0, width, h, h / 2 if compact else 18, fill=(18, 18, 18, 244), outline=(255, 255, 255, 46), width=round(k))

    cy, icon = h / 2, card.get("icon", "mic")
    if compact:
        color = {"rec": (255, 69, 58), "warn": (255, 176, 32)}.get(icon, (255, 255, 255))
        dot(21, cy, 4.5, fill=(*(color if blink else tuple(c // 3 + 12 for c in color)), 255))
        tx = 36
    else:
        tint = {"rec": (255, 69, 58), "ok": (52, 199, 89), "warn": (255, 176, 32)}.get(icon, (124, 92, 255))
        box(14, cy - 15, 44, cy + 15, 9, fill=(*tint, 255))
        if icon == "ok":
            d.line([(22.5 * k, cy * k), (27.5 * k, (cy + 5) * k), (36 * k, (cy - 5) * k)], fill="white",
                   width=round(2.4 * k), joint="curve")
        elif icon == "warn":
            box(27.8, cy - 8, 30.2, cy + 2.5, 1.2, fill="white")
            dot(29, cy + 6, 1.5, fill="white")
        else:  # little waveform, like the VoiceFlow icon
            for i, bar in enumerate((7, 14, 18, 10)):
                bx = 20.5 + i * 5
                box(bx, cy - bar / 2, bx + 2.6, cy + bar / 2, 1.3, fill="white")
        tx = 54
    if sub:
        d.text((tx * k, (cy - 8.5) * k), title, font=f_title, fill=(255, 255, 255, 255), anchor="lm")
        d.text((tx * k, (cy + 8.5) * k), sub, font=f_sub, fill=(176, 176, 176, 255), anchor="lm")
    else:
        d.text((tx * k, cy * k), title, font=f_title, fill=(255, 255, 255, 255), anchor="lm")

    hits = []
    for action, label, style, bx, w in placed:
        mid = bx + w / 2
        if style == "primary":
            box(bx, cy - 15, bx + w, cy + 15, 15, fill=(255, 255, 255, 255))
            d.text((mid * k, cy * k), label, font=f_btn, fill=(18, 18, 18, 255), anchor="mm")
        elif style == "plain":
            box(bx, cy - 15, bx + w, cy + 15, 15, fill=(62, 62, 62, 255))
            d.text((mid * k, cy * k), label, font=f_btn, fill=(245, 245, 245, 255), anchor="mm")
        elif style == "stop":
            dot(mid, cy, 9, fill=(255, 69, 58, 255))
            box(mid - 3, cy - 3, mid + 3, cy + 3, 1, fill=(255, 255, 255, 250))
        else:  # close
            r = 4
            for a, b in (((-r, -r), (r, r)), ((-r, r), (r, -r))):
                d.line([((mid + a[0]) * k, (cy + a[1]) * k), ((mid + b[0]) * k, (cy + b[1]) * k)],
                       fill=(176, 176, 176, 255), width=round(1.7 * k))
        hits.append((action, bx - 3, 0, bx + w + 3, h))
    img = img.resize((round(width * scale), round(h * scale)), Image.LANCZOS)
    return img, width, h, hits


class _Animator:
    """Shared show/hide + fade logic; platforms only implement _show/_hide/_draw."""
    FPS = 30

    def __init__(self, snapshot: Snapshot, scale: float, on_stop: Callable[[], None] | None = None):
        self.snapshot = snapshot
        self.on_stop = on_stop
        self.card: Callable[[], dict | None] = lambda: None   # what to show when not dictating
        self.on_action: Callable[[str], None] = lambda _a: None
        self.r = PillRenderer(scale)
        self.scale = scale
        self.alpha = 0.0
        self.visible = False
        self.last_state = "hidden"
        self.size = (W, H)
        self.hits: list[tuple] = []
        self._drawn: tuple | None = None   # what is on screen, so a still card isn't redrawn 30×/s
        self._shown_card: dict | None = None

    def step(self) -> None:
        state, level = self.snapshot()
        card = self.card() if state == "hidden" else None
        target = 0.0 if state == "hidden" and card is None else 1.0
        if state != "hidden":
            self.last_state, self._shown_card = state, None
            self.r.push_level(level if state in ("listening", "handsfree") else 0.0)
        elif card is not None:
            self.last_state, self._shown_card = "card", card
        self.alpha += (target - self.alpha) * 0.35
        if abs(self.alpha - target) < 0.02:
            self.alpha = target
        if self.alpha > 0:
            if self.last_state == "card" and self._shown_card:
                blink = time.monotonic() % 1.6 < 0.9
                key = (repr(self._shown_card), blink if self._shown_card.get("icon") == "rec" else True)
                if self._drawn is None or self._drawn[0] != key:
                    img, w, h, self.hits = render_card(self._shown_card, self.scale, key[1])
                    self._frame(w, h)
                    self._draw(img, self.alpha)
                    self._drawn = (key, self.alpha)
                elif self._drawn[1] != self.alpha:
                    self._fade(self.alpha)
                    self._drawn = (key, self.alpha)
            else:
                self.hits, self._drawn = [], None
                self._frame(W, H)
                self._draw(self.r.render(self.last_state), self.alpha)
            if not self.visible:
                self.visible = True
                self._show()
        elif self.visible:
            self._hide()
            self.visible, self._drawn, self.hits = False, None, []

    def _frame(self, w: float, h: float) -> None:
        if (w, h) != self.size:
            self.size = (w, h)
            if self.visible:
                self._show()  # re-centre at the new size

    @property
    def listening(self) -> bool:
        return self.visible and self.last_state in ("listening", "handsfree")

    def clicked(self, x_from_right: float) -> None:
        """A click on the pill (x measured in points from its right edge)."""
        if self.on_stop and self.listening and x_from_right <= STOP_HIT:
            self.on_stop()

    def clicked_at(self, x: float, y: float) -> None:
        """A click anywhere on the panel, in points from its top-left corner."""
        if self.last_state != "card":
            self.clicked(self.size[0] - x)
            return
        if self.alpha < 0.5:
            return  # already on its way out
        for action, x0, y0, x1, y1 in self.hits:
            if x0 <= x <= x1 and y0 <= y <= y1:
                self.on_action(action)
                return

    def _show(self): ...
    def _hide(self): ...
    def _draw(self, img: Image.Image, alpha: float): ...
    def _fade(self, alpha: float): ...


# ---------------------------------------------------------------------- macOS
class MacOverlay(_Animator):
    """Call from the main thread before the run loop starts (i.e. before pystray's icon.run())."""

    def __init__(self, snapshot: Snapshot, on_stop: Callable[[], None] | None = None):
        import objc
        from AppKit import (NSApplication, NSBackingStoreBuffered, NSColor, NSImageView, NSPanel,
                            NSScreen, NSStatusWindowLevel, NSWindowCollectionBehaviorCanJoinAllSpaces,
                            NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorStationary,
                            NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel)
        from Foundation import NSMakeRect, NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer

        NSApplication.sharedApplication()
        screen = NSScreen.mainScreen()
        super().__init__(snapshot, float(screen.backingScaleFactor()) if screen else 2.0, on_stop)
        self.NSScreen = NSScreen

        self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
            NSBackingStoreBuffered, False)
        p = self.panel
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(True)
        p.setLevel_(NSStatusWindowLevel)
        p.setIgnoresMouseEvents_(on_stop is None)  # clickable (stop button), but never takes focus
        p.setBecomesKeyOnlyIfNeeded_(True)
        p.setHidesOnDeactivate_(False)
        p.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces
                                 | NSWindowCollectionBehaviorFullScreenAuxiliary
                                 | NSWindowCollectionBehaviorStationary)
        animator = self

        class VoiceFlowPillView(NSImageView):
            def acceptsFirstMouse_(self, _event):
                return True  # react to the first click without activating VoiceFlow

            def mouseDown_(self, event):
                try:
                    pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                    animator.clicked_at(pt.x, animator.size[1] - pt.y)
                except Exception:  # noqa: BLE001
                    pass

        self.view = VoiceFlowPillView.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        p.setContentView_(self.view)

        class VoiceFlowTicker(NSObject):
            @objc.typedSelector(b"v@:@")
            def tick_(self, _timer):
                try:
                    animator.step()
                except Exception:  # noqa: BLE001 — never let drawing crash the helper
                    pass

        self._ticker = VoiceFlowTicker.alloc().init()
        timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            1 / self.FPS, self._ticker, "tick:", None, True)
        NSRunLoop.mainRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)

    def _position(self):
        # the screen with the active window, just above the Dock
        screen = self.NSScreen.mainScreen() or self.NSScreen.screens()[0]
        vf = screen.visibleFrame()
        w, h = self.size
        x = vf.origin.x + (vf.size.width - w) / 2
        y = vf.origin.y + MARGIN_BOTTOM
        self.panel.setFrame_display_(((x, y), (w, h)), True)

    def _show(self):
        self._position()
        self.panel.orderFrontRegardless()

    def _hide(self):
        self.panel.orderOut_(None)

    def _draw(self, img, alpha):
        from AppKit import NSImage
        from Foundation import NSData
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=1)
        data = buf.getvalue()
        ns = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(data, len(data)))
        ns.setSize_(self.size)
        self.view.setImage_(ns)
        self.panel.setAlphaValue_(alpha)

    def _fade(self, alpha):
        self.panel.setAlphaValue_(alpha)


# -------------------------------------------------------------------- Windows
class WinOverlay(_Animator):
    """Runs its own Tk loop on a background thread."""
    KEY = (0, 0, 1)  # colour-key for transparency (pill is drawn on top of it)

    def __init__(self, snapshot: Snapshot, on_stop: Callable[[], None] | None = None):
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            pass
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:  # noqa: BLE001
            dpi = 96
        super().__init__(snapshot, dpi / 96, on_stop)
        self.ready = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="overlay").start()
        self.ready.wait(3)

    def _loop(self):
        import ctypes
        import tkinter as tk

        from PIL import ImageTk

        self.ImageTk = ImageTk
        u32 = ctypes.windll.user32
        self.u32 = u32
        root = tk.Tk()
        self.root = root
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        key = "#%02x%02x%02x" % self.KEY
        root.configure(bg=key)
        root.attributes("-transparentcolor", key)
        pw, ph = round(W * self.r.s), round(H * self.r.s)
        self.label = tk.Label(root, bd=0, bg=key, cursor="hand2")
        self.label.pack()
        self.label.bind("<Button-1>", lambda e: self.clicked_at(e.x / self.r.s, e.y / self.r.s))
        root.geometry(f"{pw}x{ph}+0+0")
        root.update_idletasks()
        self.hwnd = u32.GetParent(root.winfo_id())
        GWL_EXSTYLE = -20
        style = u32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
        # layered | no taskbar button | never activates (clicks don't steal focus) | topmost
        style |= 0x80000 | 0x80 | 0x08000000 | 0x8
        if self.on_stop is None:
            style |= 0x20  # click-through
        u32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, style)
        root.withdraw()
        self.ready.set()

        def tick():
            try:
                self.step()
            except Exception:  # noqa: BLE001
                pass
            root.after(int(1000 / self.FPS), tick)

        tick()
        root.mainloop()

    def _position(self):
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        self.u32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
        pw, ph = round(self.size[0] * self.r.s), round(self.size[1] * self.r.s)
        x = rect.left + (rect.right - rect.left - pw) // 2
        y = rect.bottom - ph - round(MARGIN_BOTTOM * self.r.s)
        return x, y, pw, ph

    def _show(self):
        x, y, pw, ph = self._position()
        self.root.geometry(f"{pw}x{ph}+{x}+{y}")
        self.u32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
        # HWND_TOPMOST, SWP_NOACTIVATE | SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
        self.u32.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x10 | 0x1 | 0x2 | 0x40)

    def _hide(self):
        self.u32.ShowWindow(self.hwnd, 0)

    def _draw(self, img, alpha):
        flat = Image.new("RGBA", img.size, self.KEY + (255,))
        flat.alpha_composite(img)
        self._photo = self.ImageTk.PhotoImage(flat.convert("RGB"))
        self.label.configure(image=self._photo)
        self.root.attributes("-alpha", max(0.01, alpha))

    def _fade(self, alpha):
        self.root.attributes("-alpha", max(0.01, alpha))


def create_overlay(snapshot: Snapshot, on_stop: Callable[[], None] | None = None):
    """Returns an overlay for this OS, or None if it can't be created."""
    system = platform.system()
    if system == "Darwin":
        return MacOverlay(snapshot, on_stop)
    if system == "Windows":
        return WinOverlay(snapshot, on_stop)
    return None
