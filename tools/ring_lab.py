#!/usr/bin/env python3
"""Try the enrolment ring with your own head. Enrols nothing, saves nothing.

    tools/dev.sh ring-lab            # live camera, as your normal user
    tools/dev.sh ring-lab --demo     # no camera: a scripted head, with an overshoot and a lost face

Keys: 1-4 switch the concept live · S skip a pose · R start over · C re-centre · Esc quit.
Tracking, pose, capture band and guidance are ward's own; only the drawing differs per concept
(tools/coach_variants.py). "Slide" is the coach that ships.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ward import guide as guidemod  # noqa: E402
from ward.engine import calibration as cal, sweep as sweepmod  # noqa: E402

POSES = [p for p in cal.RING_POSES if p[1] in cal.DIRECTIONAL_CUES]
SEGS = [list(p[3]) for p in POSES if p[1] != "centre"]
HOLD_S = 1.0                # accepted time that completes a pose here (enrolment counts samples instead)
SWEEP_TEXT = "Turn your head slowly in a circle"
JOB_S = 0.35                # what one frame costs the enrolment's face processing; imitated here, nothing is embedded


# ------------------------------------------------------------------ session ----
class Follow:
    """How far the camera can follow this head: the furthest reading in each direction since the last
    reset. For "up" also what the camera read when the head was tipped back the most, judged by the
    height of the face (pose.face_span) instead of the pitch itself. A lower reading there means the
    pitch folded over while the head was still up, so a larger up target could not be measured."""
    FOLDED_DEG = 4.0

    def __init__(self):
        self.rest_ratio = None              # resting nose ratio; under cal.UP_SATURATION_RATIO up is left out
        self.reset()

    def reset(self) -> None:
        self.far = {"up": 0.0, "down": 0.0, "left": 0.0, "right": 0.0}
        self.tipped = None                  # (face height against rest, pitch reading there)
        self._up = False

    def feed(self, pose, span=None) -> None:
        if pose is None:
            self._up = False
            return
        yaw, pitch = pose
        for name, v in (("right", yaw), ("left", -yaw), ("up", pitch), ("down", -pitch)):
            self.far[name] = max(self.far[name], v)
        if pitch >= sweepmod.MIN_REACH * sweepmod.UP_DEG:
            self._up = True
        elif span is None or span > sweepmod.SPAN_SHRUNK or pitch < sweepmod.UP_INVERTED_MIN:
            self._up = False                # level again, or looking down
        if self._up and span is not None and (self.tipped is None or span < self.tipped[0]):
            self.tipped = (span, pitch)

    @property
    def folded(self) -> bool:
        return self.tipped is not None and self.tipped[1] < self.far["up"] - self.FOLDED_DEG

    def line(self) -> str:
        up = f"up {self.far['up']:.0f}°"
        if self.tipped is not None:
            up += (f" (fell back to {self.tipped[1]:.0f}° while your head was still up" if self.folded else
                   f" (did not fall back") + f", face height {100 * self.tipped[0]:.0f}%)"
        rest = "" if self.rest_ratio is None else f" · resting nose ratio {self.rest_ratio:.2f}"
        return "Furthest reading: " + " · ".join([up] + [f"{k} {self.far[k]:.0f}°" for k in ("down", "left", "right")]) + rest


class Session:
    """Walks the ring poses and speaks guided_setup's snapshot dialect. `free` = the real sweep
    (engine/sweep.py), one lap, with the face processing imitated."""

    def __init__(self):
        self.free = False
        self.tol = None                     # the coarse band on a machine without dlib, like guided_setup
        self.restart()

    def restart(self) -> None:
        self.i, self.held, self.t, self.since = 0, 0.0, None, None
        self.sweep = sweepmod.Sweep(cal.RING_POSES, laps=1, coarse=self.tol is not None, span0=1.0)
        self.job = None

    def skip(self) -> None:
        self.i, self.held, self.since = min(self.i + 1, len(POSES)), 0.0, self.t

    @property
    def finished(self) -> bool:
        return not self.free and self.i >= len(POSES)

    def step(self, now: float, pose, span=None, slipped: bool = False) -> dict:
        dt = 0.0 if self.t is None else min(0.25, now - self.t)
        self.t = now
        self.since = now if self.since is None else self.since
        if self.free:
            sw = self.sweep
            sw.sample_dt = JOB_S
            reach = sw.feed(now, pose, span, slipped=slipped)
            if self.job and now - self.job[0] >= JOB_S:
                sw.embedded(self.job[1], ["lab"], {"lab"}); self.job = None
            cue = sw.wants(now, 0) if self.job is None else None
            if cue:
                self.job = (now, sw.submitted(cue, now))
            sw.tick(0.0, False)                 # no time limits here
            return {"cue": "centre", "text": SWEEP_TEXT, "pose": pose, "target": sw.rim(), "index": -1,
                    "reach": reach, "progress": 0.0, "complete": not sw.missing,
                    "ring": {"segs": SEGS, "done": [], "active": None, "ticks": sw.ticks, "nose": sw.nose["angle"]}}
        i = min(self.i, len(POSES) - 1)
        _label, cue, text, target = POSES[i]
        reach = cal.reach(pose, target, self.tol)
        progress = min(1.0, self.held / HOLD_S)
        snap = {"cue": cue, "text": text, "pose": pose, "target": target, "index": i, "reach": reach,
                "progress": progress, "ring": {"segs": SEGS, "done": [self.i > k + 1 for k in range(len(SEGS))],
                                               "active": i - 1 if i and not self.finished else None}}
        if reach == "arrived" and not self.finished:
            self.held += dt
            if self.held >= HOLD_S:
                self.skip()
        return snap


# ------------------------------------------------------------------ sources ----
def _ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


class Demo:
    """A scripted head. It turns too far on the first turn until the tracker loses it, and walks
    out of view once on the left turn; the rest are ordinary turns."""
    LOSES_AT = 45.0                         # degrees at which the scripted tracker gives up
    LAP_S = 12.0

    def __init__(self, session: Session, speed: float = 1.0):
        self.s, self.speed = session, speed
        self.follow = Follow()
        self.t0 = time.monotonic()
        self._done_t = None

    def pose_at(self, now: float):
        jitter = (0.5 * math.sin(now * 5.1), 0.4 * math.sin(now * 3.7))
        if self.s.free:
            from ward import coach
            f = ((now - self.t0) / self.LAP_S) % 1.0
            ang = -2 * math.pi * f
            k = 1.0 + 0.8 * math.sin(math.pi * (f - 0.44) / 0.16) if 0.44 < f < 0.60 else 1.0
            r = coach._target_radius(ang, SEGS) * k * _ease((now - self.t0) / 0.8)
            yaw, pitch = r * math.cos(ang), -r * math.sin(ang)
        else:
            i = min(self.s.i, len(POSES) - 1)
            t = 0.0 if self.s.since is None else now - self.s.since
            tgt, frm = POSES[i][3], (POSES[i - 1][3] if i else (0.0, 0.0))
            if self.s.finished:
                tgt, frm = (0.0, 0.0), tgt
            k = _ease(t / 1.0)
            if POSES[i][1] == "right" and not self.s.finished:      # sweeps through the band, out, and back
                k = 1.75 * _ease(t / 2.0) if t < 3.0 else 1.75 - 0.75 * _ease((t - 3.0) / 1.2)
            elif POSES[i][1] == "left" and 0.45 < t < 4.0:          # gone before turning
                return None
            elif POSES[i][1] == "left":
                k = 0.0 if t < 1.0 else _ease((t - 4.0) / 1.0)
            yaw, pitch = (a * (1 - min(k, 1.0)) + b * k for a, b in zip(frm, tgt))
        if math.hypot(yaw, pitch) > self.LOSES_AT:
            return None
        return (yaw + jitter[0], pitch + jitter[1])

    def step(self):
        time.sleep(1 / 30)
        return self.read(time.monotonic())

    def read(self, now: float) -> dict:
        if self.s.finished:
            self._done_t = self._done_t or now
            if now - self._done_t > 3.0:
                self.s.restart(); self._done_t = None
        pose = self.pose_at(now)
        return {"pose": pose, "seen": pose is not None}

    def recentre(self) -> None:
        self.t0 = time.monotonic()

    def close(self) -> None:
        pass


class Camera:
    """The head from the live camera, tracked the way gui.guided_setup does it (detector, landmark
    and pose filters, neutral measured at the start). Frames stay in memory."""
    NEUTRAL_S = 1.5

    def __init__(self, session: Session, role: str = ""):
        from ward import hw
        from ward.engine import config as cfgmod, pose as posemod
        from ward.engine.capture import Capture
        from ward.engine.detect import Models
        hw.apply()
        cfg = cfgmod.load()
        devices, notes = cfgmod.camera_paths(cfg)
        for n in notes:
            print(n, file=sys.stderr)
        role = role or ("ir" if "ir" in devices else "rgb")
        if role not in devices:
            raise SystemExit(f"ring-lab: no {role} camera is connected (found: {', '.join(devices) or 'none'}). Try --demo.")
        self.role, self.cams, self.posemod = role, cfg["cameras"], posemod
        rec = cfg["recognition"]
        self.models = Models("yunet", rec["max_height"], recogniser=rec.get("recogniser", "dlib"))
        session.tol = None if self.models.has_dlib else cal.POSE_TOLERANCE_COARSE_DEG
        session.restart()                   # the sweep takes the coarser threshold from it
        self.em = None
        if role == "ir":
            try:
                from ward.engine import emitter
                ins = emitter.instructions_for(cfg)
                self.em = emitter.Emitter(devices["ir"], ins) if ins else None
                if self.em is not None and self.em.available:
                    self.em.on()
            except Exception:
                self.em = None
        self.cap = Capture({role: devices[role]})
        self.models.preload_pose()
        self.lm, self.pf = posemod.LandmarkFilter(), posemod.PoseFilter()
        self.box, self.seen_t, self.emit_t = None, None, 0.0
        self.follow = Follow()
        self.recentre()

    def recentre(self) -> None:
        self.neutral, self.rest = None, []
        self.follow.reset()

    def step(self):
        import numpy as np
        from ward.engine import brightness
        from ward.engine.enroll import MIN_ENROLL_FACE_PX
        from ward.engine.quality import measure
        from ward.gui import FILTER_GAP_S, to_display
        fr = self.cap.read_one(self.role, flush=0)
        now = time.monotonic()
        if fr is None:
            return {}
        if self.em is not None and self.em.available and now - self.emit_t > 0.8:
            self.em.on(); self.emit_t = now
        h, w = fr.gray.shape[:2]
        q = measure(fr.gray, self.models.max_height)
        gray = brightness.normalise(fr.gray, q.mean)
        blind = q.sharpness < 5.0 and q.mean < self.cams[f"{self.role}_dark_threshold"]
        box = self.box = None if blind else self.models.detect(gray, self.box)
        out = {"frame": fr.rgb[:, ::-1].copy(), "seen": box is not None, "pose": None}
        if box is None:
            return out
        light = self.cap.meter(self.role, fr.gray, box)
        out["dark"] = bool(light and light.state(self.role) == "dark")
        out["small"] = box.w < MIN_ENROLL_FACE_PX
        if out["dark"] or out["small"]:
            return out
        if self.seen_t is not None and now - self.seen_t > FILTER_GAP_S:
            self.lm.reset(); self.pf.reset()
        self.seen_t = now
        seen68 = self.models.landmarks68(gray, box)
        raw = self.posemod.from_detector(box)
        points = raw is not None            # then up cannot fold: no face height or nose ratio to report
        out["slipped"] = points and self.models.recogniser_kind == "dlib" and not self.posemod.points_agree(seen68, box)
        lm = self.lm(seen68 if points else self.models.landmarks68(gray, self.lm.smooth_box(box, now)), now)
        raw = raw or self.posemod.estimate(lm, w, h)
        if raw is None:
            return out
        p = self.pf(raw, now)
        if self.neutral is None:
            self.rest.append((now, p.yaw, p.pitch, *((None, None) if points else (self.posemod.ratios(lm, raw.roll).get("pitch"), self.posemod.face_span(lm)))))
            out["settling"] = True
            if now - self.rest[0][0] >= self.NEUTRAL_S:
                self.neutral = tuple(float(np.median([r[k] for r in self.rest])) for k in (1, 2))
                ratio, span = ([r[k] for r in self.rest if r[k] is not None] for k in (3, 4))
                self.follow.rest_ratio = float(np.median(ratio)) if ratio else None
                self.span0 = float(np.median(span)) if span else None
            return out
        d = to_display(self.posemod.Pose(p.yaw - self.neutral[0], p.pitch - self.neutral[1], p.roll), -1.0)
        out["pose"] = (d.yaw, d.pitch)
        span = None if points else self.posemod.face_span(lm, d.yaw)
        out["span"] = span / self.span0 if span and self.span0 else None
        return out

    def close(self) -> None:
        self.cap.close()
        if self.em is not None:
            self.em.close()


# ------------------------------------------------------------------- window ----
ABOUT = ["The shield slides to the segment and docks there", "The shield stays put; each slice fills as you turn",
         "One continuous circle, no stops", "The segment pulls the shield in and clasps it"]


def ease_of(smoothing: float) -> float:
    """Slider 0 (instant) … 100 (heavy) → CoachView.ease; 50 is what ships."""
    return 2.0 ** ((50.0 - smoothing) / 25.0)


def settings_line(variant: int, travel: float, smoothing: float) -> str:
    from tools.coach_variants import VARIANTS
    return f"{variant + 1} {VARIANTS[variant][0]} · travel {travel:.0f}% · smoothing {smoothing:.0f}"


def make_view(width: int, height: int):
    """A CoachView whose drawing is one of the variants."""
    from tools import coach_variants as cv
    from ward import appui

    class LabView(appui.CoachView):
        def __init__(self):
            super().__init__(width, height)
            self.variant, self.mem, self._drawn = 0, [{} for _ in cv.VARIANTS], None

        def forget(self):
            self.mem = [{} for _ in cv.VARIANTS]

        def _draw(self, area, cr, W, H):
            now = self._now()
            dt = 0.0 if self._drawn is None else min(0.1, now - self._drawn)
            self._drawn = now
            look = self.look(min(W, H))
            magnet, sweep = self.mem[3], self.mem[2]
            cv.magnet_step(magnet, look, dt, (W, H))             # keeps moving while hidden, so a switch never jumps
            if self.variant == 2 and dt:
                cv.sweep_mark(sweep, look, dt)
            cv.VARIANTS[self.variant][1](cr, W, H, look, self.mem[self.variant])

    return LabView()


def make_window(session: Session, source, variant: int = 0, travel: float = 100.0, smoothing: float = 50.0):
    from tools import coach_variants as cv
    from ward import appui                       # first: it pins the GTK/Adw versions
    from gi.repository import Adw, Gdk, Gtk

    follow = getattr(source, "follow", None)
    follow = follow if isinstance(follow, Follow) else Follow()

    class RingLab(appui._Shell):
        def __init__(self):
            super().__init__("Ring lab", "Nothing is enrolled or saved", 760, 700)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            for side in ("top", "bottom", "start", "end"):
                getattr(box, f"set_margin_{side}")(18)
            self.root.append(box)
            picker = Gtk.Box(halign=Gtk.Align.CENTER); picker.add_css_class("linked")
            self.buttons = []
            for k, (name, _fn) in enumerate(cv.VARIANTS):
                b = Gtk.ToggleButton(label=f"{k + 1}  {name}")
                if self.buttons:
                    b.set_group(self.buttons[0])
                b.connect("toggled", lambda b, k=k: b.get_active() and self.pick(k))
                self.buttons.append(b); picker.append(b)
            box.append(picker)
            self.about = Gtk.Label(); self.about.add_css_class("dim-label"); box.append(self.about)

            self.coach = make_view(700, 394); self.coach.set_hexpand(True)
            self.chip = appui.Preview(176, 99); self.chip.plain = True
            self.chip.set_halign(Gtk.Align.END); self.chip.set_valign(Gtk.Align.START)
            self.chip.set_visible(False)
            self.word = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.START); self.word.add_css_class("fu-cue-word")
            over = Gtk.Overlay(); over.set_child(self.coach); over.add_overlay(self.chip); over.add_overlay(self.word)
            box.append(over)

            sliders = Gtk.Box(spacing=24, homogeneous=True)
            self.travel = self._slider(sliders, "Travel", "How far the coach moves for the same turn", 60, 160, travel)
            self.smooth = self._slider(sliders, "Smoothing", "Low follows at once, high glides", 0, 100, smoothing)
            box.append(sliders)
            foot = Gtk.Box(spacing=12)
            self.line = Gtk.Label(xalign=0, hexpand=True, selectable=True, can_focus=False); self.line.add_css_class("heading")
            foot.append(self.line)
            for label, fn in (("Skip pose", self.skip), ("Start over", self.restart), ("Copy settings", self.copy)):
                b = Gtk.Button(label=label); b.connect("clicked", lambda _b, fn=fn: fn()); foot.append(b)
            box.append(foot)
            self.follow = Gtk.Label(xalign=0, wrap=True, selectable=True, can_focus=False); self.follow.add_css_class("numeric")
            self.follow.set_tooltip_text("How far the camera can follow your head. Turn as far as you can each way; Start over clears it.")
            box.append(self.follow)
            self.live = Gtk.Label(xalign=0); self.live.add_css_class("dim-label"); self.live.add_css_class("numeric")
            box.append(self.live)
            self.guide = guidemod.PoseGuide(still=self.coach.reduce_motion)
            self._probe = Gtk.Label(visible=False); self._probe.add_css_class("accent"); box.append(self._probe)
            self.win.connect("realize", self._themed)
            self.buttons[variant].set_active(True)
            self._settings()

        def _slider(self, parent, name, tip, lo, hi, value):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            lab = Gtk.Label(label=name, xalign=0); lab.add_css_class("heading"); col.append(lab)
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, 5)
            sc.set_value(value); sc.add_mark(100 if name == "Travel" else 50, Gtk.PositionType.BOTTOM, "as shipped")
            sc.set_tooltip_text(tip); sc.update_property([Gtk.AccessibleProperty.LABEL], [name])
            sc.connect("value-changed", lambda *_: self._settings())
            col.append(sc); parent.append(col)
            return sc

        def _themed(self, *_):
            self.coach.accent = appui._rgba(self._probe)
            self.coach.dark = Adw.StyleManager.get_default().get_dark()

        def _settings(self):
            self.coach.gain, self.coach.ease = self.travel.get_value() / 100, ease_of(self.smooth.get_value())
            self.line.set_label(settings_line(self.coach.variant, self.travel.get_value(), self.smooth.get_value()))

        def pick(self, k):
            self.coach.variant = k
            session.free = k == 2
            self.about.set_label(ABOUT[k])
            if hasattr(self, "travel"):
                self._settings()

        def skip(self):
            session.skip()

        def restart(self):
            session.restart(); self.coach.forget(); follow.reset()

        def copy(self):
            self.win.get_clipboard().set(self.report())

        def report(self):
            return f"{self.line.get_label()}\n{follow.line()}"

        def _on_key(self, c, keyval, code, state):
            ch = chr(Gdk.keyval_to_unicode(keyval) or 0).lower()
            if ch in "1234" and ch.strip():
                self.buttons[int(ch) - 1].set_active(True); return True
            act = {"s": self.skip, "r": self.restart, "c": source.recentre}.get(ch)
            if act:
                act(); return True
            return super()._on_key(c, keyval, code, state)

        def step(self):
            if any(k in (appui.KEY_ESC, appui.KEY_Q) for k in self.keys()):
                return None
            return source.step()

        def _apply(self, s):
            self._pending = False
            if not s:
                return False
            if s.get("frame") is not None:
                self.chip.set_visible(True); self.chip.set_frame(s["frame"])
            if s.get("settling"):
                self.word.set_label("Look at the screen for a moment"); return False
            now = time.monotonic()
            snap = session.step(now, s.get("pose"), s.get("span"), bool(s.get("slipped")))
            follow.feed(s.get("pose"), s.get("span"))
            self.follow.set_label(follow.line())
            blocked = bool(s.get("seen")) and s.get("pose") is None
            state = self.guide.update(now, snap["index"], snap["pose"], snap["target"], reach=snap["reach"], blocked=blocked)
            y, p = self.guide.pose
            self.coach.set_pose(y, p, snap["cue"], snap["progress"], state == "arrived", ring=snap["ring"], state=state)
            finished = session.finished or (session.free and snap["complete"])
            self.word.set_label("All the way round" if finished else "Too dark" if s.get("dark") else
                                "Come a little closer" if s.get("small") and state == "short" else guidemod.word(state, snap["text"]))
            if s.get("pose") is None:
                self.live.set_label(f"no pose · {state}")
            else:
                yy, pp = s["pose"]
                self.live.set_label(f"{abs(yy):.0f}° {'left' if yy < 0 else 'right'} · {abs(pp):.0f}° {'down' if pp < 0 else 'up'} · {state}")
            return False

        def on_close(self):
            self.coach.stop()

    return RingLab()


# ------------------------------------------------------------- stills (ui-shot) ----
STILLS = [("Starting", (3.0, 1.0), "short", 0.0), ("Arrived, holding", (27.0, 1.0), "arrived", 0.55),
          ("Too far", (44.0, 1.0), "far", 0.55), ("Face lost", (15.0, 1.0), "lost", 0.0)]


def _sheet(variant: int):
    """Four states of one concept side by side, for tools/ui-shot.sh."""
    from tools import coach_variants as cv
    from ward import appui
    from gi.repository import Adw, Gtk
    appui._load_css()
    row = Gtk.Box(spacing=12, homogeneous=True)
    for side in ("top", "bottom", "start", "end"):
        getattr(row, f"set_margin_{side}")(18)
    probe = Gtk.Label(visible=False); probe.add_css_class("accent")
    views = []
    for title, pose, state, progress in STILLS:
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        cap = Gtk.Label(label="On its way round" if variant == 2 and state == "arrived" else title); cap.add_css_class("dim-label"); col.append(cap)
        text = SWEEP_TEXT if variant == 2 else "Turn right"
        word = Gtk.Label(label=guidemod.word("short" if variant == 2 and state == "arrived" else state, text))
        word.add_css_class("heading"); col.append(word)
        view = make_view(340, 330)
        view.reduce_motion = True                                  # a still: no timers, settled springs
        view.variant = variant
        ring = {"segs": SEGS, "done": [False] * 5 + [True] * 3, "active": None if variant == 2 else 0}
        st = "short" if variant == 2 and state == "arrived" else state
        view.set_pose(*pose, "right", 0.0 if variant == 2 else progress, st == "arrived", ring=ring, state=st)
        lit = [1.0 if 45 <= i < 86 or (state != "short" and i >= 86) else 0.0 for i in range(cv.TICKS)]
        view.mem[2]["lit"] = lit
        if state == "lost":
            px, py = cv._place(view.look(330)); view.mem[3]["pos"] = (px * 0.62, py * 0.62)
        views.append(view); col.append(view); row.append(col)
    win = Adw.ApplicationWindow(default_width=1480, default_height=460)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    hb = Adw.HeaderBar()
    hb.set_title_widget(Adw.WindowTitle(title=f"{variant + 1} {cv.VARIANTS[variant][0]}", subtitle=ABOUT[variant]))
    outer.append(hb); outer.append(row); outer.append(probe); win.set_content(outer)

    def themed(*_):
        for v in views:
            v.accent, v.dark = appui._rgba(probe), Adw.StyleManager.get_default().get_dark()
    win.connect("realize", themed)
    return win


def sheet_1():
    return _sheet(0)


def sheet_2():
    return _sheet(1)


def sheet_3():
    return _sheet(2)


def sheet_4():
    return _sheet(3)


def window_demo(variant: int = 0):
    """The lab window itself, mid-demo."""
    from gi.repository import GLib
    session = Session()
    source = Demo(session)
    lab = make_window(session, source, variant)
    GLib.timeout_add(33, lambda: (lab._apply(source.read(time.monotonic())), True)[1])
    return lab.win


def window_demo_sweep():
    return window_demo(2)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tools/dev.sh ring-lab", description=__doc__.split("\n\n")[0])
    ap.add_argument("--demo", action="store_true", help="no camera: a scripted head")
    ap.add_argument("--camera", choices=["ir", "rgb"], default="", help="default: the one enrolment uses")
    ap.add_argument("--variant", type=int, choices=[1, 2, 3, 4], default=1)
    ap.add_argument("--travel", type=float, default=100.0)
    ap.add_argument("--smoothing", type=float, default=50.0)
    args = ap.parse_args(argv)
    session = Session()
    try:
        source = Demo(session) if args.demo else Camera(session, args.camera)
    except Exception as e:
        print(f"ring-lab: {e}\nTry --demo to see it without a camera.", file=sys.stderr)
        return 1
    try:
        lab = make_window(session, source, args.variant - 1, args.travel, args.smoothing)
        lab.run(lab.step)
        print("settings:", lab.report())
    finally:
        source.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
