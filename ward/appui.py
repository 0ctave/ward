"""ward application windows — GTK 4 + libadwaita, native Wayland.

Two windows share one shell (`_Shell`): the enrollment window and the emitter-check window.
Both implement the display protocol used by `ward.gui` step functions:

    screen.run(step)      GTK owns the main thread; `step()` runs on a worker thread and returns
                          a *snapshot dict* (see gui.py) or None when finished.
    screen.keys()         key events for the step function: "enter" | "esc" | "q"
    screen.snapshot       True — this display consumes snapshots, not pre-drawn canvases.

Rendering: camera frames are uploaded as Gdk.MemoryTexture (GPU-composited); everything else
(face outline, coverage map) is Cairo on DrawingAreas that redraw only when their data changed.
Colours follow the libadwaita theme (light/dark, accent); semantic colours are used only for
the face-light state and the emitter verdict.
"""
from __future__ import annotations

import math
import os
import queue
import threading
import time

import numpy as np

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
import cairo  # noqa: E402  (pycairo, part of python3-gi's dependencies)
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from . import coach as coachmod  # noqa: E402
from .engine import pose as posemod  # noqa: E402

KEY_ENTER, KEY_ESC, KEY_Q = "enter", "esc", "q"

CSS = b"""
.fu-surface { border-radius: 14px; }
.fu-card { background: alpha(currentColor, 0.04); border-radius: 14px; padding: 20px; }
.fu-eyebrow { font-size: 11px; font-weight: 700; letter-spacing: 0.08em; opacity: 0.55; }
.fu-hint { font-size: 17px; font-weight: 600; line-height: 1.3; }
.fu-dim { opacity: 0.55; }
.fu-sep { background: alpha(currentColor, 0.10); min-height: 1px; }
.fu-pill { border-radius: 999px; padding: 3px 10px; font-size: 12px; font-weight: 600;
           background: alpha(currentColor, 0.08); }
.fu-pill.ok   { background-color: @success_bg_color; color: @success_fg_color; }
.fu-pill.warn { background-color: @warning_bg_color; color: @warning_fg_color; }
.fu-pill.bad  { background-color: @error_bg_color; color: @error_fg_color; }
.fu-pill.accent { background-color: @accent_bg_color; color: @accent_fg_color; }
.fu-kbd { font-family: monospace; font-size: 10.5px; border-radius: 5px; padding: 1px 6px;
          border: 1px solid alpha(currentColor, 0.22); opacity: 0.8; }
.fu-banner { border-radius: 10px; padding: 10px 14px; font-weight: 600; }
.fu-banner.ok   { background-color: @success_bg_color; color: @success_fg_color; }
.fu-banner.bad  { background-color: @error_bg_color; color: @error_fg_color; }
.fu-banner.warn { background-color: @warning_bg_color; color: @warning_fg_color; }
.fu-banner.info { background-color: alpha(currentColor, 0.06); }
.fu-progress trough { min-height: 4px; }
.fu-progress progress { min-height: 4px; }
.fu-cue-word { font-size: 22px; font-weight: 700; color: white; text-shadow: 0 1px 6px rgba(0,0,0,0.7);
               background: alpha(black, 0.35); border-radius: 999px; padding: 6px 18px; }
.fu-dot { font-size: 10px; opacity: 0.35; }
.fu-dot-now { font-size: 13px; opacity: 1; }
.fu-pill.accent { }
"""

_css_loaded = False


def _load_css() -> None:
    global _css_loaded
    if _css_loaded:
        return
    prov = Gtk.CssProvider()
    prov.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _css_loaded = True


def _rgba(widget: Gtk.Widget, fallback=(0.21, 0.52, 0.89)) -> tuple[float, float, float]:
    """Foreground colour of a widget as (r, g, b) — used to read the theme's accent."""
    try:
        c = widget.get_color()
        if c.alpha > 0:
            return (c.red, c.green, c.blue)
    except Exception:
        pass
    return fallback


def _texture(frame: np.ndarray) -> Gdk.Texture:
    h, w = frame.shape[:2]
    data = np.ascontiguousarray(frame).tobytes()
    return Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(data), w * 3)


# ------------------------------------------------------------------ widgets ----
class Preview(Gtk.Overlay):
    """Camera picture with a soft rounded face outline drawn on top."""

    def __init__(self, width: int, height: int):
        super().__init__()
        self.w, self.h = width, height
        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.COVER)
        self.picture.set_size_request(width, height)
        self.picture.add_css_class("fu-surface")
        self.picture.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_child(self.picture)
        self.area = Gtk.DrawingArea()
        self.area.set_can_target(False)
        self.area.set_draw_func(self._draw)
        self.add_overlay(self.area)
        self.box = None            # (x, y, w, h) in frame pixels
        self.frame_size = (width, height)
        self.state = "track"       # track | sampled | dark | none
        self._sampled_t = 0.0
        self.accent = (0.21, 0.52, 0.89)
        self.cue = None            # None | "centre" "down" "left" "right" "closer" "away" "tilt" "light"
        self.cue_ok = False
        self.cue_progress = 0.0
        self.cue_pose = None       # (yaw, pitch) display space, live head angle
        self.cue_target = None     # (yaw, pitch) display space, where to bring the head
        self.cue_ring = None       # segmented-coverage-ring state (style="ring"), else None
        self.plain = False         # a self-view chip (coach carries guidance): draw no box/cue overlay
        self._anim = None

    def set_cue(self, cue, ok: bool, progress: float, pose=None, target=None, ring=None) -> None:
        if cue != getattr(self, "cue", None) or target != getattr(self, "cue_target", None):
            self._arrow_dir = None                          # a new pass starts without a held direction
        self.cue, self.cue_ok, self.cue_progress = cue, ok, progress
        self.cue_pose, self.cue_target = pose, target
        self.cue_ring = ring            # {segs, done, active, hub_done} when the ring style is on, else None
        self.area.queue_draw()
        if cue is not None and self._anim is None:
            self._anim = GLib.timeout_add(40, lambda: (self.area.queue_draw(), True)[1])
        elif cue is None and self._anim is not None:
            GLib.source_remove(self._anim); self._anim = None

    def stop(self) -> None:
        if self._anim is not None:
            GLib.source_remove(self._anim); self._anim = None

    def set_frame(self, frame: np.ndarray) -> None:
        self.frame_size = (frame.shape[1], frame.shape[0])
        # A Gtk.Picture's natural size follows its paintable, and Gtk.Overlay allocates a non-FILL
        # overlay child (the camera chip in CalibrateWindow) its NATURAL size — so a full-res frame
        # would balloon the "chip" to 640x360 and cover the coach. Cap the natural size by scaling an
        # oversized frame down to the widget's own size (frame_size stays original, so the box overlay
        # math is unchanged). A full-size Preview (frame <= widget) is untouched.
        fh, fw = frame.shape[:2]
        if fw > self.w or fh > self.h:
            import cv2
            frame = cv2.resize(frame, (self.w, self.h), interpolation=cv2.INTER_AREA)
        self.picture.set_paintable(_texture(frame))

    def set_box(self, box, state: str) -> None:
        changed = (box != self.box) or (state != self.state)
        self.box, self.state = box, state
        if state == "sampled":
            self._sampled_t = time.monotonic()
        if changed or state == "sampled":
            self.area.queue_draw()

    def _draw(self, area, cr, W, H):
        if self.plain:
            return                            # a clean self-view chip: the coach carries all guidance
        if self.cue is not None:
            self._draw_cue(cr, W, H)          # the ring frames the face; no separate box (cleaner)
        else:
            self._draw_box(cr, W, H)

    def _draw_cue(self, cr, W, H):
        """Clean, face-anchored guidance: one ring frames the face (faint track, fills green with
        progress), a single arrow just outside it points the way to move, green when the pose is
        held. Lean in/out use converging/diverging chevrons on the ring; the light pass a small sun.
        Only blue (guide) and green (progress/done); no box, no marker, minimal text."""
        import math as _m
        t = time.monotonic()
        pulse = 0.5 + 0.5 * _m.sin(t * 3.0)
        bob = _m.sin(t * 3.0) * 0.5 + 0.5
        green = (0.24, 0.82, 0.48)
        col = green if self.cue_ok else self.accent
        if self.box is not None:
            fw, fh = self.frame_size
            sc = max(W / fw, H / fh); ox, oy = (W - fw * sc) / 2, (H - fh * sc) / 2
            bx, by, bw, bh = self.box
            cx, cy = ox + (bx + bw / 2) * sc, oy + (by + bh / 2) * sc
            R = max(bw, bh) * sc / 2 * 1.12
        else:
            cx, cy, R = W / 2, H / 2, min(W, H) * 0.26
        TOP = 60.0                                   # the word chip lives above this line: glyphs stay below
        # the frame ring: a dark halo under a brighter track, readable on any frame (review A15)
        cr.set_source_rgba(0, 0, 0, 0.45); cr.set_line_width(7.0)
        cr.arc(cx, cy, R, 0, 2 * _m.pi); cr.stroke()
        cr.set_source_rgba(*col, 0.6); cr.set_line_width(3.0)
        cr.arc(cx, cy, R, 0, 2 * _m.pi); cr.stroke()

        def arrow(ang):
            s0 = R + R * 0.16
            reach = R * (0.42 + 0.28 * bob)
            if _m.sin(ang) < 0:                      # pointing up: keep the arrow out of the word chip
                s0 = min(s0, max(R * 0.6, (cy - TOP - R * 0.3) / -_m.sin(ang) - reach))
            sx, sy = cx + _m.cos(ang) * s0, cy + _m.sin(ang) * s0
            ex, ey = cx + _m.cos(ang) * (s0 + reach), cy + _m.sin(ang) * (s0 + reach)
            cr.set_source_rgba(*self.accent, 0.96); cr.set_line_width(7.0)
            cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.move_to(sx, sy); cr.line_to(ex, ey); cr.stroke()
            hd = R * 0.24
            for side in (-1, 1):
                cr.move_to(ex, ey); cr.line_to(ex - _m.cos(ang + side * 0.5) * hd, ey - _m.sin(ang + side * 0.5) * hd)
            cr.stroke()

        ring = self.cue_ring
        if ring is not None:
            self._draw_ring(cr, cx, cy, R, green, pulse)
        ring_active = ring.get("active") if ring is not None else None
        if not self.cue_ok and ring_active is not None:
            # ring mode: point a single arrow straight at the active segment (a true diagonal, not
            # the 4-way cue_direction) — direction is still derived from target−pose, no new sign
            segs = ring.get("segs") or []
            if 0 <= ring_active < len(segs):
                ty, tp = segs[ring_active]
                dx = ty - (self.cue_pose[0] if self.cue_pose is not None else 0.0)
                dy = -(tp - (self.cue_pose[1] if self.cue_pose is not None else 0.0))   # +pitch = up = −y
                arrow(_m.atan2(dy, dx))
        elif not self.cue_ok:
            self._arrow_dir = cue_direction(self.cue, self.cue_pose, self.cue_target, getattr(self, "_arrow_dir", None))
            if self._arrow_dir is not None:
                arrow(ARROW_ANGLE[self._arrow_dir])
            elif self.cue in ("closer", "away"):
                # a dashed target ring the solid face-ring should grow into (lean in) or shrink to
                # (lean back) — "make the circle match the dashed one", no ambiguous arrowheads
                tr = min(R * 1.6, cx - 4, W - cx - 4, cy - TOP, H - cy - 4) if self.cue == "closer" else R * 0.6
                tr = max(tr, R * 1.15) if self.cue == "closer" else tr
                cr.save(); cr.set_dash([10, 9]); cr.set_source_rgba(*self.accent, 0.85); cr.set_line_width(3.0)
                cr.arc(cx, cy, tr, 0, 2 * _m.pi); cr.stroke(); cr.restore()
                for k in range(4):                          # four small marks showing which way to go
                    a = k * _m.pi / 2 + _m.pi / 4
                    d = 1 if self.cue == "closer" else -1
                    r0 = R + d * R * (0.18 + 0.12 * bob)
                    tip = cx + _m.cos(a) * (r0 + d * R * 0.2), cy + _m.sin(a) * (r0 + d * R * 0.2)
                    cr.set_source_rgba(*self.accent, 0.9); cr.set_line_width(5.0); cr.set_line_cap(cairo.LINE_CAP_ROUND)
                    for side in (-1, 1):
                        cr.move_to(*tip); cr.line_to(tip[0] - _m.cos(a + side * 0.6) * R * 0.16 * d, tip[1] - _m.sin(a + side * 0.6) * R * 0.16 * d)
                    cr.stroke()
            elif self.cue == "light":
                lr = R * 0.34
                lx, ly = cx, max(cy - R - R * 0.5, TOP + lr * 2.3)
                if ly + lr * 2.3 > cy - R * 0.2:            # no room above the face: put the sun beside it
                    lx, ly = min(W - lr * 2.4, cx + R + lr * 2.6), cy - R * 0.5
                cr.set_source_rgba(*self.accent, 0.85 + 0.15 * pulse); cr.set_line_width(4.0)
                cr.arc(lx, ly, lr, 0, 2 * _m.pi); cr.stroke()
                for k in range(8):
                    a = k * _m.pi / 4 + t * 0.6
                    cr.move_to(lx + _m.cos(a) * lr * 1.6, ly + _m.sin(a) * lr * 1.6); cr.line_to(lx + _m.cos(a) * lr * 2.2, ly + _m.sin(a) * lr * 2.2)
                cr.set_line_width(3.0); cr.stroke()
        # progress fills the ring; a soft glow when held
        if self.cue_progress > 0 or self.cue_ok:
            cr.set_source_rgba(*green, 0.98); cr.set_line_width(5.0)
            cr.arc(cx, cy, R, -_m.pi / 2, -_m.pi / 2 + 2 * _m.pi * (1.0 if self.cue_ok else min(1.0, self.cue_progress))); cr.stroke()
        if self.cue_ok:
            cr.set_source_rgba(*green, 0.16 + 0.16 * pulse); cr.set_line_width(9.0)
            cr.arc(cx, cy, R, 0, 2 * _m.pi); cr.stroke()

    def _draw_ring(self, cr, cx, cy, R, green, pulse):
        """Segmented coverage ring (style='ring'): a tick per direction around the face, lit green
        once that segment is captured and pulsing while it is the active one — so the user always
        sees how much of the circle is left to fill (the Face-ID 'complete the ring' idea)."""
        import math as _m
        ring = self.cue_ring or {}
        segs = ring.get("segs") or []
        done = ring.get("done") or []
        active = ring.get("active")
        Rseg = R * 1.32
        for k, seg in enumerate(segs):
            yaw, pitch = seg
            ang = _m.atan2(-pitch, yaw)                       # display→screen: +yaw right, +pitch up (−y)
            a0, a1 = ang - 0.26, ang + 0.26                   # a ~30° arc centred on the direction
            if k == active:
                col, alpha, lw = self.accent, 0.55 + 0.45 * pulse, 7.0
            elif k < len(done) and done[k]:
                col, alpha, lw = green, 0.95, 6.0
            else:
                col, alpha, lw = self.accent, 0.28, 5.0
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_source_rgba(0, 0, 0, 0.35); cr.set_line_width(lw + 3)   # halo: legible on any frame
            cr.arc(cx, cy, Rseg, a0, a1); cr.stroke()
            cr.set_source_rgba(*col, alpha); cr.set_line_width(lw)
            cr.arc(cx, cy, Rseg, a0, a1); cr.stroke()

    @staticmethod
    def _face_glyph(cr, x, y, r, col):
        import math as _m
        cr.set_source_rgba(*col, 0.96); cr.set_line_width(max(2.0, r * 0.14))
        cr.arc(x, y, r, 0, 2 * _m.pi); cr.stroke()
        cr.arc(x - r * 0.35, y - r * 0.12, max(1.2, r * 0.11), 0, 2 * _m.pi); cr.fill()
        cr.arc(x + r * 0.35, y - r * 0.12, max(1.2, r * 0.11), 0, 2 * _m.pi); cr.fill()
        cr.set_line_width(max(1.5, r * 0.1)); cr.arc(x, y + r * 0.25, r * 0.4, 0.15 * _m.pi, 0.85 * _m.pi); cr.stroke()

    def _draw_box(self, cr: cairo.Context, W: int, H: int) -> None:
        if self.box is None:
            return
        fw, fh = self.frame_size
        s = max(W / fw, H / fh)                 # picture uses COVER: uniform scale, centred crop
        ox, oy = (W - fw * s) / 2, (H - fh * s) / 2
        x, y, w, h = self.box
        x, y, w, h = ox + x * s, oy + y * s, w * s, h * s
        r = min(w, h) * 0.18
        col = {"dark": (0.88, 0.11, 0.14), "sampled": (0.15, 0.64, 0.41)}.get(self.state, self.accent)
        glow = 1.0
        if self.state == "sampled":
            glow = max(0.0, 1.0 - (time.monotonic() - self._sampled_t) / 0.5)
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(*col, 0.35 + 0.4 * glow)
        cr.set_line_width(6.0); cr.stroke_preserve()
        cr.set_source_rgba(*col, 0.95)
        cr.set_line_width(1.6); cr.stroke()
        t = min(w, h) * 0.12                    # corner ticks for a "viewfinder" feel
        cr.set_line_width(2.2)
        for (cx, cy, dx, dy) in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
            cr.move_to(cx, cy + dy * t); cr.line_to(cx, cy); cr.line_to(cx + dx * t, cy)
        cr.stroke()


class CoachView(Gtk.DrawingArea):
    """The enrol coach: a shield-headed guide that demonstrates the target pose for the user to
    copy (see `ward.coach`). A thin shell — all drawing is the pure-Cairo `coach.draw`, so it is
    verified by rendering to PNG, not through this widget. Theme-adaptive: `accent` + `dark` come
    from libadwaita at realize. Driven by `set_pose(yaw, pitch, cue, progress, ok)` each frame."""

    def __init__(self, width: int, height: int):
        super().__init__()
        self.set_size_request(width, height)
        self.set_draw_func(self._draw)
        self.accent = (0.21, 0.52, 0.89)
        self.dark = True
        self.yaw = self.pitch = 0.0                   # the DISPLAYED angle (eased toward the target)
        self._tyaw = self._tpitch = 0.0              # the target angle the next pose asks for
        self._vyaw = self._vpitch = 0.0              # spring velocity → a small snap into place
        self.cue = "centre"
        self.progress = 0.0
        self.ok = False
        self.ring = None             # merged scan: {segs, done, active}; else a demonstrated pose
        self.lean_scale = None       # live face-width ratio for the depth (lean) passes
        self._pops = []              # [(seg_index, t)] recent segment-complete pops
        self._prev_done = []
        self._ok_since = None        # when `ok` began (draw-on check on the done card)
        self._bob_t = -9.0           # time of the last "earned a segment" happy bob
        self._t0 = time.monotonic()
        self._anim = None            # frame-clock tick handle (perf: vsync, auto-throttled when hidden)
        self._idle = 0

    def _now(self) -> float:
        return time.monotonic() - self._t0

    def set_pose(self, yaw, pitch, cue="centre", progress: float = 0.0, ok: bool = False, ring=None,
                 lean_scale=None) -> None:
        # the head springs toward the live head estimate (dead-banded against ±2° jitter so it's steady
        # when still, snappy on real moves); cue/progress/ok/ring are immediate. lean_scale (the live
        # face-width ratio) is low-passed so the depth head doesn't flicker.
        now = self._now()
        if ring is not None:                          # a newly-covered segment → a pop + a happy bob
            done = ring.get("done") or []
            for i, d in enumerate(done):
                if d and not (i < len(self._prev_done) and self._prev_done[i]):
                    self._pops.append((i, now)); self._bob_t = now
            self._prev_done = list(done)
        self._ok_since = (self._ok_since or now) if ok else None
        self._tyaw = yaw or 0.0
        self._tpitch = pitch or 0.0
        self.cue = cue or "centre"
        self.progress = progress or 0.0
        self.ok = bool(ok)
        self.ring = ring
        if lean_scale is None:
            self.lean_scale = None
        else:
            self.lean_scale = lean_scale if self.lean_scale is None else self.lean_scale + (lean_scale - self.lean_scale) * 0.3
        self._idle = 0
        if self._anim is None:
            self._anim = self.add_tick_callback(self._on_tick)
        self.queue_draw()

    def _on_tick(self, widget, clock) -> bool:
        # vsync-aligned frame clock (replaces a perpetual 60fps GLib timeout): auto-throttles when the
        # window is hidden, and STOPS when the coach is fully static — no idle 60fps spin on weak CPUs.
        now = self._now()
        moving = False
        # Smooth RAMPED ease (not a fast spring): the enroll loop only sends ~14-18 pose updates/s, so a
        # follow that snaps in ~2 frames just sits between updates and reads as stutter. A gentle factor
        # for small deltas (steady against the ±2° jitter) ramping up for real turns keeps the head GLIDING
        # between the sparse updates — smooth, not laggy. (Dropped the spring overshoot for this reason.)
        for a, t in (("yaw", "_tyaw"), ("pitch", "_tpitch")):
            cur, tgt = getattr(self, a), getattr(self, t)
            d = tgt - cur
            mag = abs(d)
            factor = 0.10 + 0.40 * min(1.0, max(0.0, (mag - 1.4) / 4.0))
            if mag >= 0.05:
                setattr(self, a, tgt if mag < 0.1 else cur + d * factor)
                moving = moving or mag > 0.25
        self._pops = [(i, ts) for (i, ts) in self._pops if now - ts < 0.6]
        live = (self.ring is not None) or self.ok or (0.0 < self.progress < 1.0)   # pulse/throb layers animate
        if moving or self._pops or live:
            self.queue_draw(); self._idle = 0
            return True
        self._idle += 1
        if self._idle <= 2:
            self.queue_draw(); return True
        self._anim = None                              # fully idle → stop the clock (resumes on the next set_pose)
        return False

    def stop(self) -> None:
        if self._anim is not None:
            self.remove_tick_callback(self._anim); self._anim = None

    def _draw(self, area, cr, W, H):
        now = self._now()
        # blink every ~4.5s while scanning (not on the done card)
        blink = 0.0
        if self.ring is not None and not self.ok:
            ph = now % 4.5
            if ph < 0.16:
                blink = math.sin(ph / 0.16 * math.pi)
        # a small damped happy-bob the instant a segment is earned
        bob, ba = 0.0, now - self._bob_t
        if 0.0 <= ba < 0.5:
            bob = -math.sin(ba / 0.5 * math.pi) * math.exp(-ba * 4.0) * min(W, H) * 0.022
        # the eyes glance toward the next target (friendly "look here")
        gx = gy = 0.0
        act = self.ring.get("active") if self.ring else None
        if act is not None and self.ring.get("segs") and 0 <= act < len(self.ring["segs"]):
            seg = self.ring["segs"][act]
            gx = max(-1.0, min(1.0, seg[0] / 28.0)) * 5.0
            gy = -max(-1.0, min(1.0, seg[1] / 24.0)) * 5.0
        done_all = self.ok and self.ring is None
        check_age = (now - self._ok_since) if (done_all and self._ok_since is not None) else None
        pops = [(i, now - ts) for (i, ts) in self._pops]
        coachmod.draw(cr, W, H, yaw=self.yaw, pitch=self.pitch, cue=self.cue, progress=self.progress,
                      ok=self.ok, accent=self.accent, dark=self.dark, t=now, ring=self.ring,
                      lean_scale=self.lean_scale, done_all=done_all, pops=pops, check_age=check_age,
                      blink=blink, bob=bob, glance=(gx, gy))


class CoverageView(Gtk.DrawingArea):
    """2-D pose map. The coverage field (a 2° Gaussian grid) is upsampled to pixel resolution
    with bicubic interpolation and drawn as a soft luminous accent field with one faint
    iso-contour at the "covered" threshold; a hairline marks the required ellipse; the
    current pose is an eased white dot with a roll tick; the target a blinking accent dot with a breathing shadow.
    Everything handed in is display space already — no sign handling here."""
    PULSE_PERIOD = 1.2       # s
    FADE = 0.25              # s, cross-fade when the field changes

    def __init__(self, width: int, height: int):
        super().__init__()
        self.set_size_request(width, height)
        self.set_draw_func(self._draw)
        self.cov = None
        self.pose = None
        self.shown = None
        self.target = None
        self.accent = (0.21, 0.52, 0.89)
        self.fg = (0.5, 0.5, 0.5)
        self._surf = None            # current field surface
        self._surf_key = None
        self._prev_surf = None       # previous field, for the cross-fade
        self._fade_t0 = 0.0
        self._anim = None
        self._t0 = time.monotonic()

    def update(self, cov, pose, target, sgn: float = 1.0) -> None:
        self.cov, self.pose, self.target = cov, pose, target
        if pose is not None and self.shown is None:
            self.shown = pose
        if self._anim is None:
            self._anim = GLib.timeout_add(16, self._tick)
        self.queue_draw()

    def _tick(self) -> bool:
        if self.pose is not None and self.shown is not None:
            y, p, r = self.shown; ty, tp, tr = self.pose
            self.shown = (y + 0.3 * (ty - y), p + 0.3 * (tp - p), r + 0.3 * (tr - r))
        elif self.pose is None:
            self.shown = None
        self.queue_draw()
        return True

    def stop(self) -> None:
        if self._anim is not None:
            GLib.source_remove(self._anim); self._anim = None

    def _to_px(self, yaw, pitch, W, H, pad):
        y0, y1 = posemod.YAW_EDGES[0], posemod.YAW_EDGES[-1]
        p0, p1 = posemod.PITCH_EDGES[0], posemod.PITCH_EDGES[-1]
        return pad + (yaw - y0) / (y1 - y0) * (W - 2 * pad), pad + (p1 - pitch) / (p1 - p0) * (H - 2 * pad)

    def _field(self, cov, iw: int, ih: int):
        """Pixel-resolution ARGB32 surface of the coverage field; cached on a cheap map hash.
        The raw (unclipped) Gaussian field is upsampled bicubically, so there is no plateau
        edge to alias; the ellipse mask is analytic at pixel resolution and feathered."""
        import cv2
        raw = (cov.map / cov.FULL)[::-1].astype(np.float32)                 # pitch "up" at the top
        key = (round(float(raw.sum()), 3), round(float(raw.max()), 3), iw, ih, self.accent)
        if self._surf is not None and self._surf_key == key:
            return self._surf
        big = np.maximum(cv2.resize(raw, (iw, ih), interpolation=cv2.INTER_CUBIC), 0.0)
        # analytic, feathered ellipse mask in pixel space
        y0, y1 = posemod.YAW_EDGES[0], posemod.YAW_EDGES[-1]
        p0, p1 = posemod.PITCH_EDGES[0], posemod.PITCH_EDGES[-1]
        yaws = y0 + (np.arange(iw) + 0.5) / iw * (y1 - y0)
        pitches = p1 - (np.arange(ih) + 0.5) / ih * (p1 - p0)
        cy, cp = cov.centre; ay, ap = cov.axes
        d = np.sqrt(((yaws[None, :] - cy) / ay) ** 2 + ((pitches[:, None] - cp) / ap) ** 2)
        inside = np.clip((1.06 - d) / 0.12, 0.0, 1.0)                       # 1 inside, feathered ~1.5° at the rim
        inside = inside * inside * (3 - 2 * inside)
        # luminous ramp without plateau: asymptotic in the field value; quieter outside the ellipse
        lum = 1.0 - np.exp(-1.4 * big)
        alpha = (0.05 + 0.50 * lum) * inside + (0.20 * lum) * (1.0 - inside)
        # one faint iso-line where the field crosses "covered" (value 1)
        contour = np.exp(-((big - 1.0) / 0.06) ** 2) * (big > 0.5)
        alpha = np.clip(alpha + 0.16 * contour * inside, 0.0, 0.9).astype(np.float32)
        r, g, b = self.accent
        buf = np.empty((ih, iw, 4), np.uint8)
        buf[..., 0] = (b * 255 * alpha).astype(np.uint8)                   # premultiplied BGRA
        buf[..., 1] = (g * 255 * alpha).astype(np.uint8)
        buf[..., 2] = (r * 255 * alpha).astype(np.uint8)
        buf[..., 3] = (255 * alpha).astype(np.uint8)
        surf = cairo.ImageSurface.create_for_data(bytearray(buf.tobytes()), cairo.FORMAT_ARGB32, iw, ih, iw * 4)
        if self._surf is not None:
            self._prev_surf, self._fade_t0 = self._surf, time.monotonic()
        self._surf, self._surf_key = surf, key
        return surf

    def _draw(self, area, cr: cairo.Context, W: int, H: int) -> None:
        pad = 20
        fr, fg, fb = self.fg
        cr.set_source_rgba(fr, fg, fb, 0.04); cr.rectangle(0, 0, W, H); cr.fill()
        if self.cov is None:
            return
        cov = self.cov
        iw, ih = W - 2 * pad, H - 2 * pad
        surf = self._field(cov, iw, ih)
        t = time.monotonic()
        k = min(1.0, (t - self._fade_t0) / self.FADE) if self._prev_surf is not None else 1.0
        cr.save(); cr.rectangle(pad, pad, iw, ih); cr.clip()
        if self._prev_surf is not None and k < 1.0:
            cr.set_source_surface(self._prev_surf, pad, pad); cr.paint_with_alpha(1.0 - k)
        cr.set_source_surface(surf, pad, pad); cr.paint_with_alpha(k)
        cr.restore()
        if k >= 1.0:
            self._prev_surf = None
        # required ellipse: hairline
        ecx, ecy = self._to_px(cov.centre[0], cov.centre[1], W, H, pad)
        ax = cov.axes[0] / (posemod.YAW_EDGES[-1] - posemod.YAW_EDGES[0]) * iw
        ay = cov.axes[1] / (posemod.PITCH_EDGES[-1] - posemod.PITCH_EDGES[0]) * ih
        cr.new_path(); cr.save(); cr.translate(ecx, ecy); cr.scale(ax, ay); cr.arc(0, 0, 1, 0, 2 * math.pi); cr.restore()
        cr.set_source_rgba(fr, fg, fb, 0.38); cr.set_line_width(1.0); cr.stroke()
        # quiet captions
        cr.set_source_rgba(fr, fg, fb, 0.42)
        cr.select_font_face("Cantarell", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL); cr.set_font_size(10)
        for text, (tx, ty) in (("left", (8, H / 2 + 3)), ("right", (W - 30, H / 2 + 3)), ("up", (W / 2 - 6, 13)), ("down", (W / 2 - 13, H - 6))):
            cr.move_to(tx, ty); cr.show_text(text)
        r, g, b = self.accent
        # target: a blinking accent dot with a breathing soft shadow ("look here")
        if self.target is not None:
            tx, ty = self._to_px(self.target[0], self.target[1], W, H, pad)
            pulse = 0.5 + 0.5 * math.sin((t - self._t0) / self.PULSE_PERIOD * 2 * math.pi)   # 0..1
            halo = 14 + 8 * pulse
            grad = cairo.RadialGradient(tx, ty, 2, tx, ty, halo)
            grad.add_color_stop_rgba(0.0, r, g, b, 0.45 * pulse + 0.10)
            grad.add_color_stop_rgba(1.0, r, g, b, 0.0)
            cr.new_path(); cr.set_source(grad); cr.arc(tx, ty, halo, 0, 2 * math.pi); cr.fill()
            cr.new_path(); cr.set_source_rgba(r, g, b, 0.35 + 0.65 * pulse)                # the blink
            cr.arc(tx, ty, 5.5, 0, 2 * math.pi); cr.fill()
            cr.new_path(); cr.set_source_rgba(1, 1, 1, 0.55 * pulse); cr.set_line_width(1.0)
            cr.arc(tx, ty, 5.5, 0, 2 * math.pi); cr.stroke()
        # pose dot with roll tick
        if self.shown is not None:
            y, p, roll = self.shown
            px, py = self._to_px(y, p, W, H, pad)
            cr.new_path(); cr.set_source_rgba(1, 1, 1, 0.85); cr.arc(px, py, 6.5, 0, 2 * math.pi); cr.fill()
            cr.new_path(); cr.set_source_rgba(r, g, b, 1.0); cr.arc(px, py, 4.8, 0, 2 * math.pi); cr.fill()
            a = math.radians(roll)
            cr.set_source_rgba(r, g, b, 0.9); cr.set_line_width(1.8)
            cr.move_to(px + 6 * math.cos(a), py + 6 * math.sin(a)); cr.line_to(px + 13 * math.cos(a), py + 13 * math.sin(a)); cr.stroke()


def _pill(text: str = "", cls: str = "") -> Gtk.Label:
    lbl = Gtk.Label(label=text)
    lbl.add_css_class("fu-pill")
    if cls:
        lbl.add_css_class(cls)
    return lbl


ARROW_ANGLE = {"left": math.pi, "right": 0.0, "up": -math.pi / 2, "down": math.pi / 2}


def _pose_err(cue, pose, target) -> float:
    """How far the live head is from the target along the cue's axis, in arrival-band units
    (0 = on target, 1 = at the band edge). inf when there is no live pose, so callers treat
    'unknown' as 'far'."""
    if pose is None or target is None:
        return float("inf")
    from .engine.calibration import pose_tolerance
    ty, tp = pose_tolerance(target)
    ex, ey = abs(target[0] - pose[0]) / ty, abs(target[1] - pose[1]) / tp
    if cue in ("left", "right"):
        return ex
    if cue in ("up", "down"):
        return ey
    return max(ex, ey)


def cue_direction(cue, pose=None, target=None, prev=None):
    """Which way the arrow points: 'left' | 'right' | 'up' | 'down' | None. Both poses are DISPLAY
    space (golden rule 5: no sign here — display yaw < 0 is screen-left in the mirrored preview).

    Kept deliberately coarse so it reads at a glance and never spins: one of four directions,
    along the axis the pass is about (yaw for left/right, pitch for up/down, the worse one for the
    centre pass); it reverses only on a clear overshoot; the other axis is corrected only once the
    main one is satisfied; and `prev` is kept while its own error still points the same way
    (hysteresis), so pose-estimator jitter near the target cannot flip it. Without a pose, the
    cue's own direction. (The first pose-driven version pointed along atan2 of the raw error —
    small errors near the target swung it in every direction.)"""
    if cue not in ARROW_ANGLE and cue != "centre":
        return None
    if pose is None or target is None:
        return cue if cue in ARROW_ANGLE else None
    from .engine.calibration import pose_tolerance
    ty, tp = pose_tolerance(target)
    ex, ey = target[0] - pose[0], target[1] - pose[1]          # + → toward screen-right / up

    def along(axis):
        return ("right" if ex > 0 else "left") if axis == "yaw" else ("up" if ey > 0 else "down")

    def err(axis):
        return abs(ex) / ty if axis == "yaw" else abs(ey) / tp

    if prev in ARROW_ANGLE:                                    # hysteresis: hold while still clearly needed
        axis = "yaw" if prev in ("left", "right") else "pitch"
        if along(axis) == prev and err(axis) > 0.5:
            return prev
    main = "yaw" if cue in ("left", "right") else "pitch" if cue in ("up", "down") else \
        ("yaw" if err("yaw") >= err("pitch") else "pitch")
    other = "pitch" if main == "yaw" else "yaw"
    opposite = {"left": "right", "right": "left", "up": "down", "down": "up"}
    # reversing the pass's own direction (an overshoot) needs clearer evidence than continuing it;
    # that evidence is a fixed ~13.6° of overshoot (≈ 3.4σ of the ±4° jitter, so a 3σ spike near the
    # target can't reverse the arrow), independent of the arrival band so widening the band does not
    # push the reversal point out with it.
    need = (13.6 / ty) if along(main) == opposite.get(cue) else 1.0
    if err(main) > need:
        return along(main)
    if err(other) > 1.3:                                       # stricter: the other axis is a nudge
        return along(other)
    return None


def _set_pill(lbl: Gtk.Label, text: str, cls: str) -> None:
    lbl.set_label(text)
    lbl.set_visible(bool(text))           # a pill hidden by one state must come back in the next (review A7)
    for c in ("ok", "warn", "bad", "accent"):
        lbl.remove_css_class(c)
    if cls:
        lbl.add_css_class(cls)


# -------------------------------------------------------------------- shell ----
class _Shell:
    """Common window plumbing: Adw window + header, key queue, worker thread driving `step`."""
    snapshot = True

    def __init__(self, title: str, subtitle: str, width: int, height: int):
        from .display import user_wayland_env
        for k, v in user_wayland_env().items():
            os.environ.setdefault(k, v)
        # the GL renderer was renamed "ngl" -> "gl" in GTK 4.14; use the new name where it exists
        os.environ.setdefault("GSK_RENDERER",
                              "gl" if (Gtk.get_major_version(), Gtk.get_minor_version()) >= (4, 14) else "ngl")
        if os.geteuid() == 0:
            os.environ.setdefault("GTK_A11Y", "none")
        if not Gtk.init_check():
            from .display import DisplayUnavailable
            raise DisplayUnavailable("GTK could not open a display")
        Adw.init()
        _load_css()
        self.win = Adw.Window(title=title)
        self.win.set_default_size(width, height)
        self.win.set_resizable(False)
        self.header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title=title, subtitle=subtitle)
        self.header.set_title_widget(self.title)
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.root.append(self.header)
        self.win.set_content(self.root)
        self._keys: queue.Queue = queue.Queue()
        self._pending = False
        self._loop = GLib.MainLoop()
        ctl = Gtk.EventControllerKey(); ctl.connect("key-pressed", self._on_key); self.win.add_controller(ctl)
        self._t_open = time.monotonic()
        self.win.connect("close-request", self._on_close_request)
        self.backend = "?"
        self.name = "adwaita"

    def _on_close_request(self, *_) -> bool:
        if os.environ.get("WARD_DEBUG"):
            print(f"[ui] close-request after {time.monotonic() - self._t_open:.2f}s", flush=True)
        self._keys.put(KEY_ESC)
        return False

    def _on_key(self, _c, keyval, _code, _state) -> bool:
        if os.environ.get("WARD_DEBUG"):
            print(f"[ui] key {Gdk.keyval_name(keyval)} after {time.monotonic() - self._t_open:.2f}s", flush=True)
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._keys.put(KEY_ENTER)
        elif keyval == Gdk.KEY_Escape:
            self._keys.put(KEY_ESC)
        elif keyval in (Gdk.KEY_q, Gdk.KEY_Q):
            self._keys.put(KEY_Q)
        return True

    def keys(self) -> list[str]:
        out = []
        while True:
            try:
                out.append(self._keys.get_nowait())
            except queue.Empty:
                return out

    def push_key(self, k: str) -> None:
        self._keys.put(k)

    def _apply(self, snap) -> bool:      # overridden
        self._pending = False
        return False

    def run(self, step) -> None:
        self.win.present()
        self.win.set_focus(None)          # no widget grabs focus on open (a stray keystroke replaced the subject text)
        try:
            self.backend = self.win.get_display().get_name()
        except Exception:
            pass

        self.error = None

        def worker():
            try:
                while True:
                    snap = step()
                    if snap is None:
                        break
                    if not self._pending:
                        self._pending = True
                        GLib.idle_add(self._apply, snap, priority=GLib.PRIORITY_HIGH_IDLE)
            except BaseException as e:                 # surfaced after the loop instead of a silent close
                self.error = e
            finally:
                GLib.idle_add(self._loop.quit)

        threading.Thread(target=worker, daemon=True, name="ward-ui-step").start()
        self._loop.run()
        self.on_close()
        self.win.close()
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)
        if self.error is not None:
            raise self.error

    def on_close(self) -> None:
        pass


# --------------------------------------------------------------- enrollment ----
class EnrollWindow(_Shell):
    """Enrollment: preview and pose map on the left (same width and radius), one guidance card
    on the right with the coverage progress, and the actions at the bottom."""

    def __init__(self, title: str = "ward", width: int = 640, height: int = 360, sgn: float = 1.0):
        super().__init__(title, "Enrollment", 960, 640)
        pw, ph = 600, int(600 * height / width)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        for side in ("top", "bottom", "start", "end"):
            getattr(body, f"set_margin_{side}")(24)
        body.set_margin_top(16)
        self.root.append(body)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.preview = Preview(pw, ph)
        left.append(self.preview)
        self.coverage = CoverageView(pw, 190)
        self.coverage.add_css_class("fu-surface"); self.coverage.set_overflow(Gtk.Overflow.HIDDEN)
        left.append(self.coverage)
        body.append(left)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        right.set_size_request(264, -1)
        body.append(right)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); card.add_css_class("fu-card")
        self.phase_lbl = Gtk.Label(xalign=0); self.phase_lbl.add_css_class("fu-eyebrow")
        self.hint_lbl = Gtk.Label(xalign=0, wrap=True); self.hint_lbl.add_css_class("fu-hint")
        self.hint_lbl.set_max_width_chars(22)
        self.calib_bar = Gtk.ProgressBar(); self.calib_bar.add_css_class("fu-progress"); self.calib_bar.set_visible(False)
        sep = Gtk.Box(); sep.add_css_class("fu-sep"); sep.set_margin_top(4); sep.set_margin_bottom(4)
        cov_row = Gtk.Box(spacing=8)
        cov_lbl = Gtk.Label(xalign=0, label="Coverage"); cov_lbl.add_css_class("fu-dim")
        self.cov_val = Gtk.Label(xalign=1, label="0 %"); self.cov_val.add_css_class("title-3"); self.cov_val.set_hexpand(True)
        cov_row.append(cov_lbl); cov_row.append(self.cov_val)
        self.cov_bar = Gtk.ProgressBar(); self.cov_bar.add_css_class("fu-progress")
        pill_row = Gtk.Box(spacing=8)
        self.p_light = _pill("Looking for your face")
        pill_row.append(self.p_light)
        self.detail = Gtk.Label(xalign=0); self.detail.add_css_class("caption"); self.detail.add_css_class("fu-dim")
        for wdg in (self.phase_lbl, self.hint_lbl, self.calib_bar, sep, cov_row, self.cov_bar, pill_row, self.detail):
            card.append(wdg)
        right.append(card)

        spacer = Gtk.Box(); spacer.set_vexpand(True); right.append(spacer)
        keys = Gtk.Box(spacing=8)
        for k, t in (("Enter", "finish"), ("Esc", "cancel")):
            kb = Gtk.Label(label=k); kb.add_css_class("fu-kbd"); keys.append(kb)
            tl = Gtk.Label(label=t); tl.add_css_class("fu-dim"); tl.add_css_class("caption"); tl.set_margin_end(6); keys.append(tl)
        right.append(keys)
        actions = Gtk.Box(spacing=8)
        self.btn_cancel = Gtk.Button(label="Cancel"); self.btn_cancel.connect("clicked", lambda *_: self.push_key(KEY_ESC))
        self.btn_finish = Gtk.Button(label="Finish"); self.btn_finish.connect("clicked", lambda *_: self.push_key(KEY_ENTER))
        self.btn_finish.set_hexpand(True); self.btn_cancel.set_hexpand(True)
        actions.append(self.btn_cancel); actions.append(self.btn_finish)
        right.append(actions)

        probe = Gtk.Label(); probe.add_css_class("accent"); probe.set_visible(False); right.append(probe)
        self._probe = probe
        self.win.connect("realize", lambda *_: self._read_theme())

    def _read_theme(self) -> None:
        self.preview.accent = self.coverage.accent = _rgba(self._probe)
        self.coverage.fg = _rgba(self.hint_lbl, (0.5, 0.5, 0.5))

    def _apply(self, s: dict) -> bool:
        try:
            self.preview.set_frame(s["frame"])
            light = s.get("light", "")
            box_state = "dark" if light == "dark" else ("sampled" if s.get("sampled") else ("track" if s.get("box") else "none"))
            self.preview.set_box(s.get("box"), box_state)
            self.coverage.update(s["coverage"], s.get("pose"), s.get("target"))
            phase = s.get("phase", "enrolling")
            frac = s.get("fraction", 0.0)
            self.title.set_subtitle({"calibrating": "Calibrating your neutral pose", "enrolling": "Move your head slowly",
                                     "done": "Coverage complete"}.get(phase, phase))
            if phase == "calibrating":
                self.phase_lbl.set_label("STEP 1 OF 2 · NEUTRAL POSE")
                self.hint_lbl.set_label("Look at the middle of the screen, not the camera, and hold still.")
                self.calib_bar.set_visible(True); self.calib_bar.set_fraction(s.get("calib_progress", 0.0))
            elif phase == "done":
                self.phase_lbl.set_label("DONE")
                self.hint_lbl.set_label("Every direction is covered. Finish to save your face models.")
                self.calib_bar.set_visible(False)
            else:
                self.phase_lbl.set_label("STEP 2 OF 2 · COVERAGE")
                self.hint_lbl.set_label(s.get("hint", ""))
                self.calib_bar.set_visible(False)
            self.cov_val.set_label(f"{frac * 100:.0f} %"); self.cov_bar.set_fraction(min(1.0, frac))
            if frac >= 0.97:
                self.btn_finish.add_css_class("suggested-action")
            else:
                self.btn_finish.remove_css_class("suggested-action")
            light_txt = {"ok": "Face well lit", "dim": "Face a little dim", "bright": "Face a little bright",
                         "dark": "Face too dark", "blown": "Face overexposed"}.get(light)
            gate = s.get("gate", "")
            if light_txt is None:
                light_txt = {"no face": "Looking for your face", "too far": "Come a little closer", "moving": "Hold still a moment"}.get(gate, "Looking for your face")
            light_cls = {"ok": "ok", "dim": "warn", "bright": "warn", "dark": "bad", "blown": "bad"}.get(light, "")
            _set_pill(self.p_light, light_txt, light_cls)
            self.detail.set_label(f"{s.get('n_models', 0)} poses stored  ·  {s.get('spectrum', 'ir').upper()} brightness {s.get('ir_mean', 0):.0f}  ·  {s.get('fps', 0):.0f} fps")
        finally:
            self._pending = False
        return False

    def on_close(self) -> None:
        self.coverage.stop()


# ------------------------------------------------------------------ emitter ----
class EmitterWindow(_Shell):
    """IR and RGB side by side with their brightness, and the verdict as a banner."""

    def __init__(self, title: str = "ward", width: int = 1280, height: int = 360):
        super().__init__(title, "IR emitter check", 980, 520)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(14); body.set_margin_bottom(16); body.set_margin_start(18); body.set_margin_end(18)
        self.root.append(body)
        intro = Gtk.Label(xalign=0, wrap=True, label="Turn the room lights off. If the colour camera goes dark while the IR camera still shows your face, the emitter is working.")
        intro.add_css_class("fu-dim"); body.append(intro)
        row = Gtk.Box(spacing=12)
        self.ir = Preview(460, 259); self.rgb = Preview(460, 259)
        for prev, name in ((self.ir, "IR"), (self.rgb, "RGB")):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            head = Gtk.Box(spacing=8)
            head.append(Gtk.Label(label=name, xalign=0))
            pill = _pill("–"); head.append(pill)
            prev.pill = pill
            col.append(head); col.append(prev); row.append(col)
        body.append(row)
        self.banner = Gtk.Label(xalign=0, wrap=True); self.banner.add_css_class("fu-banner"); self.banner.add_css_class("info")
        self.banner.set_label("Waiting for the cameras…")
        body.append(self.banner)
        foot = Gtk.Box(spacing=10)
        kb = Gtk.Label(label="Esc"); kb.add_css_class("fu-kbd"); foot.append(kb)
        fl = Gtk.Label(label="close"); fl.add_css_class("fu-dim"); fl.add_css_class("caption"); foot.append(fl)
        sp = Gtk.Box(); sp.set_hexpand(True); foot.append(sp)
        btn = Gtk.Button(label="Done"); btn.add_css_class("suggested-action"); btn.connect("clicked", lambda *_: self.push_key(KEY_Q)); foot.append(btn)
        body.append(foot)

    def _apply(self, s: dict) -> bool:
        try:
            if s.get("ir") is not None:
                self.ir.set_frame(s["ir"]); self.ir.set_box(s.get("box"), "track" if s.get("box") else "none")
                _set_pill(self.ir.pill, f"mean {s.get('ir_mean', 0):.0f}", "ok" if s.get("ir_mean", 0) >= 45 else "warn")
            if s.get("rgb") is not None:
                self.rgb.set_frame(s["rgb"])
                _set_pill(self.rgb.pill, f"mean {s.get('rgb_mean', 0):.0f}", "")
            state = s.get("state", "unknown")
            cls = {"ok": "ok", "dead": "bad", "inconclusive": "warn"}.get(state, "info")
            for c in ("ok", "bad", "warn", "info"):
                self.banner.remove_css_class(c)
            self.banner.add_css_class(cls)
            self.banner.set_label(s.get("msg", ""))
        finally:
            self._pending = False
        return False


# ---------------------------------------------------------------------- lab ----
class MetricBar(Gtk.DrawingArea):
    """A thin horizontal bar for one distance: the value as an accent bar, the gate as a mark,
    optionally a hard cap as a second (dimmer) mark. `ratio=True` draws a 0..2 scale with the
    threshold at 1 (whitened distance / threshold: < 1 accepts)."""

    def __init__(self, ratio: bool = False):
        super().__init__()
        self.set_size_request(-1, 10)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)
        self.ratio = ratio
        self.value: float | None = None
        self.gate: float | None = None
        self.cap: float | None = None
        self.scale_max = 2.0 if ratio else 0.8
        self.accent = (0.21, 0.52, 0.89)
        self.fg = (0.5, 0.5, 0.5)

    def set(self, value, gate=None, cap=None) -> None:
        self.value, self.gate, self.cap = value, gate, cap
        self.queue_draw()

    def _x(self, v: float, W: float) -> float:
        return max(0.0, min(1.0, v / self.scale_max)) * W

    def _draw(self, area, cr: cairo.Context, W: int, H: int) -> None:
        fr, fg, fb = self.fg
        y, h = H / 2 - 2, 4
        cr.set_source_rgba(fr, fg, fb, 0.12)
        cr.rectangle(0, y, W, h); cr.fill()
        if self.value is not None:
            ok = (self.value <= (self.gate if self.gate is not None else 1.0)) if not self.ratio else self.value <= 1.0
            r, g, b = (0.15, 0.64, 0.41) if ok else (0.88, 0.11, 0.14)
            cr.set_source_rgba(r, g, b, 0.85)
            cr.rectangle(0, y, self._x(self.value, W), h); cr.fill()
        marks = [(1.0, 0.9)] if self.ratio else [(self.gate, 0.9), (self.cap, 0.4)]
        for v, a in marks:
            if v is None:
                continue
            x = self._x(v, W)
            cr.set_source_rgba(fr, fg, fb, a)
            cr.rectangle(x - 0.75, 0, 1.5, H); cr.fill()


class LabWindow(_Shell):
    """Live evaluation instrument: the decision under three unlock policies on the same frames,
    every distance the engine sees, liveness votes, threshold sliders, and a recorded-session
    summary per subject (yourself, other people, a photo…)."""

    def __init__(self, title: str = "ward lab", width: int = 640, height: int = 360, evaluator=None):
        super().__init__(title, "Live evaluation", 1080, 700)
        from .engine import lab as labmod
        self.labmod = labmod
        self.ev = evaluator
        pw, ph = 470, int(470 * height / width)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        for side in ("bottom", "start", "end"):
            getattr(body, f"set_margin_{side}")(20)
        body.set_margin_top(12)
        self.root.append(body)

        # ---- left: preview + pose caption + light pill
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.preview = Preview(pw, ph)
        left.append(self.preview)
        under = Gtk.Box(spacing=8)
        # camera switch: which stream the preview shows (the engine always evaluates both)
        self.view = "ir"
        sw = Gtk.Box(); sw.add_css_class("linked")
        self.btn_ir = Gtk.ToggleButton(label="IR"); self.btn_rgb = Gtk.ToggleButton(label="RGB", group=self.btn_ir)
        self.btn_ir.set_active(True)
        for b, sp in ((self.btn_ir, "ir"), (self.btn_rgb, "rgb")):
            b.add_css_class("flat"); b.connect("toggled", lambda w, sp=sp: setattr(self, "view", sp) if w.get_active() else None)
            sw.append(b)
        under.append(sw)
        self.brighten = Gtk.CheckButton(label="Brighten dark frames"); self.brighten.set_active(True)
        self.brighten.add_css_class("caption"); under.append(self.brighten)
        self.p_light = _pill("Looking for a face"); under.append(self.p_light)
        self.pose_lbl = Gtk.Label(xalign=0); self.pose_lbl.add_css_class("caption"); self.pose_lbl.add_css_class("fu-dim")
        self.pose_lbl.set_hexpand(True); under.append(self.pose_lbl)
        self.fps_lbl = Gtk.Label(xalign=1); self.fps_lbl.add_css_class("caption"); self.fps_lbl.add_css_class("fu-dim"); under.append(self.fps_lbl)
        left.append(under)

        # ---- session card (under the preview: it belongs to the operator, not the measurement)
        sess = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); sess.add_css_class("fu-card")
        eyebrow = Gtk.Label(xalign=0, label="SESSION"); eyebrow.add_css_class("fu-eyebrow"); sess.append(eyebrow)
        row = Gtk.Box(spacing=8)
        self.subject = Gtk.Entry(); self.subject.set_placeholder_text("Subject (me, a friend, phone photo…)")
        self.subject.set_text("me"); self.subject.set_hexpand(True); row.append(self.subject)
        self.btn_rec = Gtk.ToggleButton(label="Record"); self.btn_rec.connect("toggled", self._on_record); row.append(self.btn_rec)
        sess.append(row)
        self.rec_lbl = Gtk.Label(xalign=0, wrap=True); self.rec_lbl.add_css_class("caption"); self.rec_lbl.add_css_class("fu-dim")
        self.rec_lbl.set_label("Not recording. Tag who is in front of the camera, then record a few seconds per pose and lighting.")
        sess.append(self.rec_lbl)
        self.summary_grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        sess.append(self.summary_grid)
        srow = Gtk.Box(spacing=8)
        self.btn_copy = Gtk.Button(label="Copy summary"); self.btn_copy.connect("clicked", self._copy_summary); srow.append(self.btn_copy)
        self.copied = Gtk.Label(xalign=0); self.copied.add_css_class("caption"); self.copied.add_css_class("fu-dim"); srow.append(self.copied)
        sess.append(srow)
        left.append(sess)
        body.append(left)

        # ---- right column
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        right.set_size_request(520, -1)
        body.append(right)

        # decision strip
        dec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); dec.add_css_class("fu-card")
        eb = Gtk.Label(xalign=0, label="DECISION"); eb.add_css_class("fu-eyebrow"); dec.append(eb)
        self.dec_rows = {}
        for key, name in (("strict", "Strict"), ("whitened", "Whitened"), ("whitened+liveness", "Whitened + liveness")):
            r = Gtk.Box(spacing=12)
            state = Gtk.Label(label="—", xalign=0); state.add_css_class("title-2"); state.set_size_request(118, -1)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            nm = Gtk.Label(xalign=0, label=name); nm.add_css_class("heading")
            cap = Gtk.Label(xalign=0, wrap=True, label=labmod.POLICY_TEXT[key]); cap.add_css_class("caption"); cap.add_css_class("fu-dim")
            col.append(nm); col.append(cap); col.set_hexpand(True)
            r.append(state); r.append(col)
            dec.append(r)
            self.dec_rows[key] = state
        self.reason_lbl = Gtk.Label(xalign=0); self.reason_lbl.add_css_class("caption"); self.reason_lbl.add_css_class("fu-dim")
        dec.append(self.reason_lbl)
        right.append(dec)

        # metrics
        met = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); met.add_css_class("fu-card")
        eb2 = Gtk.Label(xalign=0, label="MEASUREMENTS"); eb2.add_css_class("fu-eyebrow"); met.append(eb2)
        grid = Gtk.Grid(column_spacing=10, row_spacing=6)
        for c, text in enumerate(("", "raw distance", "nearest pose", "whitened / threshold")):
            h = Gtk.Label(xalign=0, label=text); h.add_css_class("caption"); h.add_css_class("fu-dim"); grid.attach(h, c, 0, 1, 1)
        self.metric_rows = {}
        for i, sp in enumerate(("ir", "rgb")):
            name = Gtk.Label(xalign=0, label=sp.upper()); name.add_css_class("heading"); grid.attach(name, 0, 1 + i, 1, 1)
            rawbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            rawval = Gtk.Label(xalign=0, label="–"); rawval.add_css_class("caption")
            rawbar = MetricBar(); rawbox.append(rawval); rawbox.append(rawbar); rawbox.set_size_request(150, -1)
            grid.attach(rawbox, 1, 1 + i, 1, 1)
            lab = Gtk.Label(xalign=0, label="–"); lab.add_css_class("caption"); lab.set_size_request(86, -1); grid.attach(lab, 2, 1 + i, 1, 1)
            wbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            wval = Gtk.Label(xalign=0, label="–"); wval.add_css_class("caption")
            wbar = MetricBar(ratio=True); wbox.append(wval); wbox.append(wbar); wbox.set_size_request(150, -1)
            grid.attach(wbox, 3, 1 + i, 1, 1)
            self.metric_rows[sp] = (rawval, rawbar, lab, wval, wbar, name)
        met.append(grid)
        vrow = Gtk.Box(spacing=8)
        vl = Gtk.Label(xalign=0, label="Liveness"); vl.add_css_class("caption"); vl.add_css_class("fu-dim"); vrow.append(vl)
        self.votes_box = Gtk.Box(spacing=6); vrow.append(self.votes_box)
        met.append(vrow)
        self.votes_caption = Gtk.Label(xalign=0, wrap=True); self.votes_caption.add_css_class("caption"); self.votes_caption.add_css_class("fu-dim")
        met.append(self.votes_caption)
        sep = Gtk.Box(); sep.add_css_class("fu-sep"); met.append(sep)
        self.scales = {}
        for key, text, lo, hi in (("certainty", "Certainty (raw gate)", 0.25, 0.60), ("hard_cap", "Hard cap (whitened path)", 0.40, 0.70)):
            srow = Gtk.Box(spacing=10)
            sl = Gtk.Label(xalign=0, label=text); sl.add_css_class("caption"); sl.set_size_request(170, -1); srow.append(sl)
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, 0.01); sc.set_hexpand(True); sc.set_draw_value(False)
            sc.set_value(float(self.ev.thresholds[key]) if self.ev else (0.4 if key == "certainty" else 0.55))
            val = Gtk.Label(xalign=1, label=f"{sc.get_value():.2f}"); val.add_css_class("caption"); val.set_size_request(36, -1)
            sc.connect("value-changed", self._on_scale, key, val)
            srow.append(sc); srow.append(val); met.append(srow)
            self.scales[key] = sc
        arow = Gtk.Box(spacing=8)
        self.btn_apply = Gtk.Button(label="Apply to config"); self.btn_apply.connect("clicked", self._apply_config); arow.append(self.btn_apply)
        self.apply_lbl = Gtk.Label(xalign=0); self.apply_lbl.add_css_class("caption"); self.apply_lbl.add_css_class("fu-dim"); arow.append(self.apply_lbl)
        met.append(arow)
        right.append(met)

        spacer = Gtk.Box(); spacer.set_vexpand(True); right.append(spacer)
        foot = Gtk.Box(spacing=10)
        kb = Gtk.Label(label="Esc"); kb.add_css_class("fu-kbd"); foot.append(kb)
        fl = Gtk.Label(label="close · summary is printed in the terminal"); fl.add_css_class("fu-dim"); fl.add_css_class("caption"); foot.append(fl)
        sp = Gtk.Box(); sp.set_hexpand(True); foot.append(sp)
        btn = Gtk.Button(label="Close"); btn.connect("clicked", lambda *_: self.push_key(KEY_Q)); foot.append(btn)
        right.append(foot)

        probe = Gtk.Label(); probe.add_css_class("accent"); probe.set_visible(False); right.append(probe)
        self._probe = probe
        self.win.connect("realize", lambda *_: self._read_theme())
        self._last_sample = None
        self._summary_t = 0.0
        self._n_rec = 0
        devs = getattr(self.ev, "devices", None) or {}
        if devs and "rgb" not in devs:                     # single-camera machine: no RGB view to switch to
            self.btn_rgb.set_sensitive(False); self.btn_rgb.set_tooltip_text("no RGB camera configured")
        if devs and "ir" not in devs:
            self.btn_ir.set_sensitive(False); self.btn_rgb.set_active(True); self.view = "rgb"

    # -- theme / helpers
    def _read_theme(self) -> None:
        acc = _rgba(self._probe); fg = _rgba(self.reason_lbl, (0.5, 0.5, 0.5))
        self.preview.accent = acc
        for rawval, rawbar, lab, wval, wbar, name in self.metric_rows.values():
            rawbar.accent = wbar.accent = acc; rawbar.fg = wbar.fg = fg

    def _on_scale(self, scale, key, val_lbl) -> None:
        v = float(scale.get_value()); val_lbl.set_label(f"{v:.2f}")
        if self.ev is not None:
            self.ev.thresholds[key] = v
            if self._last_sample is not None:
                self._last_sample.decisions, self._last_sample.reason = self.ev.decide(self._last_sample)
                self._show_decisions(self._last_sample)
        self.apply_lbl.set_label("")

    def _apply_config(self, *_):
        try:
            from .engine import config as cfgmod
            cfg = cfgmod.load()
            cfg["recognition"]["certainty"] = round(float(self.scales["certainty"].get_value()), 3)
            cfg["recognition"]["hard_cap"] = round(float(self.scales["hard_cap"].get_value()), 3)
            cfgmod.save(cfg)
            self.apply_lbl.set_label(f"Saved: certainty {cfg['recognition']['certainty']}, hard cap {cfg['recognition']['hard_cap']}")
        except Exception as e:
            self.apply_lbl.set_label(f"Could not save: {e}")

    def _on_record(self, btn) -> None:
        if self.ev is None:
            return
        if btn.get_active():
            subject = self.subject.get_text().strip() or "me"
            path = self.ev.start_recording(subject)
            btn.set_label("Stop"); btn.add_css_class("destructive-action")
            self.rec_lbl.set_label(f"Recording “{subject}” → {path}")
        else:
            self.ev.stop_recording()
            btn.set_label("Record"); btn.remove_css_class("destructive-action")
            self.rec_lbl.set_label(f"Stopped. {len(self.ev.records)} samples in this session.")

    def _copy_summary(self, *_):
        if self.ev is None:
            return
        text = self.labmod.format_summary(self.ev.summary())
        try:
            self.win.get_clipboard().set(text)
            self.copied.set_label("Copied")
        except Exception as e:
            self.copied.set_label(str(e))

    def _show_decisions(self, s) -> None:
        no_face = s is None or not any(s.faces.values())
        for key, lbl in self.dec_rows.items():
            for c in ("success", "error"):
                lbl.remove_css_class(c)
            if no_face or s.raw.get(s.primary) is None and s.raw.get("rgb") is None:
                lbl.set_label("—")
            elif s.decisions.get(key):
                lbl.set_label("ACCEPT"); lbl.add_css_class("success")
            else:
                lbl.set_label("REJECT"); lbl.add_css_class("error")
        self.reason_lbl.set_label("" if s is None else s.reason)

    def _refresh_summary(self) -> None:
        grid = self.summary_grid
        child = grid.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling(); grid.remove(child); child = nxt
        rows = self.ev.summary() if self.ev else []
        heads = ("subject", "n", "strict", "whitened", "w+live", "raw med", "raw min", "w/thr")
        for c, h in enumerate(heads):
            l = Gtk.Label(label=h, xalign=0 if c == 0 else 1); l.add_css_class("caption"); l.add_css_class("fu-dim"); grid.attach(l, c, 0, 1, 1)
        if not rows:
            l = Gtk.Label(label="No recorded samples yet.", xalign=0); l.add_css_class("caption"); l.add_css_class("fu-dim"); grid.attach(l, 0, 1, len(heads), 1)
            return
        fmt = lambda v, f="{:.2f}": "–" if v is None else f.format(v)
        for i, r in enumerate(rows, start=1):
            cells = (r["subject"], str(r["n"]), f"{r['strict']*100:.0f} %", f"{r['whitened']*100:.0f} %", f"{r['whitened+liveness']*100:.0f} %",
                     fmt(r["raw_median"]), fmt(r["raw_min"]), fmt(r["w_median"]))
            for c, text in enumerate(cells):
                l = Gtk.Label(label=text, xalign=0 if c == 0 else 1)
                l.add_css_class("caption"); l.add_css_class("numeric")
                grid.attach(l, c, i, 1, 1)

    # -- run: the evaluator IS the step source
    def run(self, ev) -> None:
        self.ev = ev
        lab = self.labmod

        def step():
            for k in self.keys():
                if k in (KEY_ESC, KEY_Q):
                    return None
            s = ev.step()
            if s is None:
                return {}
            view = self.view if self.view in ev.devices else ev.primary
            fr = ev.last_frames.get(view)
            if fr is None:                                   # the other camera's frame was not in this set
                obs_v = ev.last_obs.get(view) or []
                fr = obs_v[-1].frame if obs_v else None
            frame = None
            if fr is not None:
                rgb = fr.rgb
                if self.brighten.get_active() and fr.gray.mean() < 60:
                    from .engine import brightness
                    rgb = brightness.normalise_rgb(rgb, fr.gray) if view == "rgb" else \
                        np.repeat(brightness.normalise(fr.gray, float(fr.gray.mean()))[:, :, None], 3, axis=2)
                frame = rgb[:, ::-1]
            obs = ev.last_obs.get(view) or []
            box = obs[-1].box if obs and obs[-1].box is not None else None
            if box is not None and frame is not None:
                w = frame.shape[1]
                box = (w - box.x - box.w, box.y, box.w, box.h)
            return {"sample": s, "frame": frame, "box": box, "fps": ev.fps, "n_rec": len(ev.records), "view": view}

        super().run(step)

    def _apply(self, snap: dict) -> bool:
        try:
            if not snap:
                return False
            s = snap.get("sample")
            if snap.get("frame") is not None:
                self.preview.set_frame(np.ascontiguousarray(snap["frame"]))
            view = snap.get("view", s.primary if s else "ir")
            light = s.light.get(view, "") if s else ""
            self.preview.set_box(snap.get("box"), "dark" if light == "dark" else ("track" if snap.get("box") else "none"))
            self._last_sample = s
            self._show_decisions(s)
            if s is not None:
                for sp, (rawval, rawbar, lab, wval, wbar, name) in self.metric_rows.items():
                    present = sp in self.ev.devices
                    for wdg in (rawval, rawbar, lab, wval, wbar, name):
                        wdg.set_opacity(1.0 if present else 0.35)
                    gate = self.ev.thresholds["certainty" if sp == "ir" else "rgb_certainty"]
                    cap = self.ev.thresholds["hard_cap"]
                    r = s.raw.get(sp)
                    rawval.set_label("–" if r is None else f"{r:.2f}  (gate {gate:.2f})")
                    rawbar.set(r, gate, cap)
                    lab.set_label(s.label.get(sp) or "–")
                    w, thr = s.wdist.get(sp), s.wthr.get(sp)
                    if w is None or not thr:
                        wval.set_label("–" if w is None else f"{w:.2f}"); wbar.set(None)
                    else:
                        wval.set_label(f"{w:.2f} / {thr:.2f}"); wbar.set(w / thr)
                # votes
                child = self.votes_box.get_first_child()
                while child is not None:
                    nxt = child.get_next_sibling(); self.votes_box.remove(child); child = nxt
                caps = []
                for voter, res, reason in s.votes:
                    cls = {"PASS": "ok", "FAIL": "bad"}.get(res, "")
                    self.votes_box.append(_pill(f"{voter} {res.lower()}", cls))
                    if reason:
                        caps.append(f"{voter}: {reason}")
                if not s.votes:
                    self.votes_box.append(_pill("no face"))
                self.votes_caption.set_label("  ·  ".join(caps))
                light_txt = {"ok": "Face well lit", "dim": "Face a little dim", "bright": "Face a little bright",
                             "dark": "Face too dark", "blown": "Face overexposed"}.get(light, "Looking for a face" if not any(s.faces.values()) else "Face found")
                _set_pill(self.p_light, light_txt, {"ok": "ok", "dim": "warn", "bright": "warn", "dark": "bad", "blown": "bad"}.get(light, ""))
                self.pose_lbl.set_label("" if s.yaw is None else f"yaw {s.yaw:+.0f}°  pitch {s.pitch:+.0f}°  ·  primary {s.primary.upper()}")
            self.fps_lbl.set_label(f"{snap.get('fps', 0):.0f} fps")
            now = time.monotonic()
            n = snap.get("n_rec", 0)
            if self.btn_rec.get_active():
                self.rec_lbl.set_label(f"Recording “{self.ev.subject}” · {n} samples → {getattr(self.ev, 'record_path', '')}")
            if now - self._summary_t >= 1.0:
                self._summary_t = now
                self._refresh_summary()
        finally:
            self._pending = False
        return False


# -------------------------------------------------------------- calibration ----
class CalibrateWindow(_Shell):
    """Preview-centric calibration: the camera view fills the window with the movement cue drawn
    ON it (a big arrow / target / rings, minimal text); a slim strip underneath holds the pass
    dots, a short label, the progress and a status pill. Intro and a done summary bookend it."""

    CUE_WORD = {"centre": "Look at the centre", "up": "Look up", "down": "Look down", "away": "Lean back",
                "closer": "Lean in", "tilt": "Tilt your head", "left": "Turn left",
                "right": "Turn right", "light": "Change the light",
                "upleft": "Up and left", "upright": "Up and right",
                "downleft": "Down and left", "downright": "Down and right"}

    def __init__(self, title: str = "ward", width: int = 640, height: int = 360, sgn: float = 1.0):
        super().__init__(title, "Calibration", 760, 720)
        pw = 700; ph = int(pw * height / width)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for side in ("top", "bottom", "start", "end"):
            getattr(outer, f"set_margin_{side}")(20)
        self.root.append(outer)

        # the coach demonstrates each pose (big); the live camera is a small chip top-right so the
        # user still sees themselves. Guidance lives on the coach, not drawn over the user's face.
        self.coach = CoachView(pw, ph)
        self.coach.set_hexpand(True)
        self.preview = Preview(max(120, int(pw * 0.28)), max(72, int(ph * 0.28)))
        self.preview.plain = True            # a clean self-view chip; the coach carries all guidance
        self.preview.set_halign(Gtk.Align.END); self.preview.set_valign(Gtk.Align.START)
        self.preview.set_margin_top(12); self.preview.set_margin_end(12)
        self.overlay = Gtk.Overlay(); self.overlay.set_child(self.coach)
        self.overlay.add_overlay(self.preview)
        self.word = Gtk.Label(); self.word.add_css_class("fu-cue-word")
        self.word.set_halign(Gtk.Align.CENTER); self.word.set_valign(Gtk.Align.START); self.word.set_margin_top(14)
        # the intro is a multi-line card; wrap it (harmless in the run phase — the short cue words don't wrap)
        self.word.set_wrap(True); self.word.set_justify(Gtk.Justification.CENTER); self.word.set_max_width_chars(42)
        self.overlay.add_overlay(self.word)
        self.pill_over = _pill(""); self.pill_over.set_halign(Gtk.Align.CENTER); self.pill_over.set_valign(Gtk.Align.END); self.pill_over.set_margin_bottom(14)
        self.overlay.add_overlay(self.pill_over)
        outer.append(self.overlay)

        self.dots = Gtk.Box(spacing=9); self.dots.set_halign(Gtk.Align.CENTER)
        self._dot_widgets = []
        outer.append(self.dots)
        self.count = Gtk.Label(); self.count.add_css_class("caption"); self.count.set_halign(Gtk.Align.CENTER)
        outer.append(self.count)
        self.bar = Gtk.ProgressBar(); self.bar.add_css_class("fu-progress")
        outer.append(self.bar)
        self.summary = Gtk.Label(xalign=0.5, wrap=True); self.summary.add_css_class("caption"); self.summary.set_visible(False)
        outer.append(self.summary)

        spacer = Gtk.Box(); spacer.set_vexpand(True); outer.append(spacer)
        actions = Gtk.Box(spacing=10)
        self.btn_cancel = Gtk.Button(label="Cancel"); self.btn_cancel.connect("clicked", lambda *_: self.push_key(KEY_ESC))
        self.btn_next = Gtk.Button(label="Start"); self.btn_next.add_css_class("suggested-action"); self.btn_next.add_css_class("pill")
        self.btn_next.connect("clicked", lambda *_: self.push_key(KEY_ENTER))
        self.btn_cancel.set_hexpand(True); self.btn_next.set_hexpand(True)
        self.btn_skip = Gtk.Button(label="Skip"); self.btn_skip.connect("clicked", lambda *_: self.push_key(KEY_ENTER)); self.btn_skip.set_visible(False)
        # offered on the done card: a short second sweep with glasses on, in this same window
        self.btn_glasses = Gtk.Button(label="I also wear glasses"); self.btn_glasses.add_css_class("pill")
        self.btn_glasses.connect("clicked", lambda *_: self.push_key("glasses")); self.btn_glasses.set_visible(False)
        self.btn_glasses.set_hexpand(True)
        actions.append(self.btn_cancel); actions.append(self.btn_glasses); actions.append(self.btn_next)
        outer.append(actions)
        self._accent_probe = Gtk.Label(); self._accent_probe.add_css_class("accent"); self._accent_probe.set_visible(False)
        outer.append(self._accent_probe)
        self.body = outer                   # the manager app re-parents this into its own window
        self._phase = None; self._pass_done_t = 0.0; self.sound = True; self._w_samples = []
        self._gsound = None
        self.win.connect("realize", self._themed)

    def _themed(self, *_) -> None:
        """Pick up the user's theme: accent from an .accent-styled probe, dark from libadwaita."""
        acc = _rgba(self._accent_probe)
        self.preview.accent = acc
        self.coach.accent = acc
        try:
            self.coach.dark = Adw.StyleManager.get_default().get_dark()
        except Exception:
            pass

    def _chime(self) -> None:
        """A discreet confirmation chime. Fail-soft: silent if the runtime has no sound library
        (ward's closure currently ships none) — never the harsh system bell."""
        if not getattr(self, "sound", True):
            return
        try:
            import gi as _gi
            _gi.require_version("GSound", "1.0")
            from gi.repository import GSound
            if self._gsound is None:
                self._gsound = GSound.Context(); self._gsound.init()
            self._gsound.play_simple({GSound.ATTR_EVENT_ID: "complete"})
        except Exception:
            pass

    def _ensure_dots(self, n: int) -> None:
        if len(self._dot_widgets) == n:
            return
        for w in self._dot_widgets:
            self.dots.remove(w)
        self._dot_widgets = []
        for _ in range(n):
            d = Gtk.Label(label="\u2b24"); d.add_css_class("fu-dim"); d.add_css_class("fu-dot"); self.dots.append(d); self._dot_widgets.append(d)

    def _set_phase(self, phase: str) -> None:
        if phase == self._phase:
            return
        self._phase = phase
        self.summary.set_visible(phase == "done")
        self.bar.set_visible(False)              # the coach's hold-ring carries progress; no duplicate bar
        # the multi-line intro text sits at the top, so push the coach down during the intro to give the
        # text its own band (it was overlapping the shield/ring); the scan words are short and don't need it
        self.coach.set_margin_top(118 if phase == "intro" else 0)
        self.dots.set_visible(phase != "done")
        self.count.set_visible(phase == "measuring")   # "Step N of M" only during the sweep
        self.btn_next.set_label({"intro": "Start", "measuring": "Skip pass", "done": "Finish"}.get(phase, "Start"))
        (self.btn_next.add_css_class if phase != "measuring" else self.btn_next.remove_css_class)("suggested-action")

    def _apply(self, s: dict) -> bool:
        try:
            if s.get("frame") is not None:
                self.preview.set_frame(s["frame"])
            ok = s.get("ok")
            self.preview.set_box(s.get("box"), "dark" if s.get("light") == "dark" else ("sampled" if s.get("counted") else ("track" if s.get("box") else "none")))
            phase = s.get("phase", "measuring")
            phase = "measuring" if phase == "run" else phase      # guided_setup calls a pass 'run' (review A1)
            self._set_phase(phase)
            n, i = s.get("total", 0), s.get("index", 0)
            self._ensure_dots(n)
            for k, d in enumerate(self._dot_widgets):
                d.remove_css_class("fu-dim"); d.remove_css_class("accent"); d.remove_css_class("fu-dot-now")
                if k < i:
                    d.add_css_class("accent")
                elif k == i and phase == "measuring":
                    d.add_css_class("fu-dot-now")
                else:
                    d.add_css_class("fu-dim")
            if phase == "measuring":
                self.count.set_label(f"Step {i + 1} of {n}")
            self.btn_glasses.set_visible(phase == "done" and bool(s.get("offer_glasses")))
            self.btn_cancel.set_visible(phase != "done")
            if phase == "intro":
                self.preview.set_cue(None, False, 0.0)
                self.coach.set_pose(0.0, 0.0, "centre", 0.0, False)
                self.word.set_label(s.get("intro_text") or "Sit comfortably in your usual light")
                if s.get("manual_start"):
                    _set_pill(self.pill_over, "Press Start when ready", "")
                elif s.get("light") == "dark":
                    _set_pill(self.pill_over, "Face too dark", "bad")
                elif s.get("ready"):
                    cd = s.get("countdown")
                    _set_pill(self.pill_over, f"Starting in {cd:.0f}" if cd and cd > 0.5 else "Starting", "ok")
                elif s.get("waited", 0) > 6:
                    _set_pill(self.pill_over, "Sit in front of the camera", "warn")
                else:
                    _set_pill(self.pill_over, "Looking for you", "")
                return False
            if phase == "done":
                self.preview.set_cue(None, False, 0.0)
                self.coach.set_pose(0.0, 0.0, "centre", 1.0, bool(s.get("ok", True)))
                self.word.set_label(s.get("headline", "Done"))
                self.summary.set_label(s.get("summary", ""))
                left = s.get("closing_in")
                if s.get("ok", True):
                    _set_pill(self.pill_over, f"\u2713 Done · closing in {left:.0f}" if left else "\u2713 Done", "ok")
                else:
                    _set_pill(self.pill_over, "Nothing saved", "bad")
                return False
            if s.get("pass_done"):
                self._pass_done_t = time.monotonic()
                self._chime()
            cue = s.get("cue", "centre")
            # Merged Face-ID scan (ring_segs present): the shield MIRRORS the user's live head estimate
            # (CoachView eases it, smoothing jitter) and the coverage ring shows what's left, with an
            # arrow to the next direction. Classic guided/condition passes (no ring): the shield
            # DEMONSTRATES the target pose for the user to copy.
            # depth (lean) passes: feed the coach the LIVE face-width ratio so the shield mirrors the
            # user's distance. Baseline = median width from the ordinary directional poses.
            box = s.get("box"); box_w = box[2] if box else None
            if box_w and cue not in ("closer", "away", "light") and len(self._w_samples) < 80:
                self._w_samples.append(box_w)
            base_w = sorted(self._w_samples)[len(self._w_samples) // 2] if self._w_samples else None
            lean_scale = (box_w / base_w) if (cue in ("closer", "away") and base_w and box_w) else None
            ring_segs = s.get("ring_segs")
            if ring_segs is not None:
                pose = s.get("pose") or (0.0, 0.0)
                ring = {"segs": ring_segs, "done": s.get("ring_done") or [], "active": s.get("ring_active")}
                self.coach.set_pose(pose[0], pose[1], cue, s.get("progress", 0.0), bool(ok), ring=ring, lean_scale=lean_scale)
            else:
                tgt = s.get("target") or (0.0, 0.0)
                self.coach.set_pose(tgt[0], tgt[1], cue, s.get("progress", 0.0), bool(ok))
            self.preview.set_cue(None, False, 0.0)
            # The sliding shield + the glowing segment + the amber come-back arrow now carry the spatial
            # guidance, so the word stays SHORT and only reinforces the state: "Hold…" on target, "Too
            # far" past it, else the short cue. (rule 5: direction decided only in cue_direction.)
            direction = cue_direction(cue, s.get("pose"), s.get("target"))
            opp = {"left": "right", "right": "left", "up": "down", "down": "up"}
            overshoot = direction is not None and direction == opp.get(cue)
            if ok and 0.0 < s.get("progress", 0.0) < 1.0:
                self.word.set_label("Hold…")
            elif overshoot:
                self.word.set_label("Too far")
            else:
                self.word.set_label(s.get("text") or self.CUE_WORD.get(cue, ""))
            # the arrow + ring convey the guidance; the pill appears only for a problem, else hides
            if (time.monotonic() - self._pass_done_t) < 0.9:
                self.pill_over.set_visible(True); _set_pill(self.pill_over, "\u2713 Got it", "ok")
            elif s.get("camera_stalled"):
                _set_pill(self.pill_over, "Camera not responding\u2026", "bad")
            elif s.get("light") == "dark":
                self.pill_over.set_visible(True); _set_pill(self.pill_over, "Too dark \u2014 turn a light on", "bad")
            elif s.get("small"):
                _set_pill(self.pill_over, "Come a little closer", "warn")
            elif s.get("box") is None:
                self.pill_over.set_visible(True); _set_pill(self.pill_over, "Looking for you", "")
            else:
                self.pill_over.set_visible(False)
        finally:
            self._pending = False
        return False

    def on_close(self) -> None:
        self.preview.stop()
        self.coach.stop()
