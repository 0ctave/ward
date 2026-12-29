#!/usr/bin/env python3
"""Every state of the enrolment window, for tools/ui-shot.sh (mock data only, no camera, no command).

    tools/ui-shot.sh --out /tmp/x.png --build tools.ui_enrol:circle --size 1040x780 --theme light

A builder draws the shipped page: inside the manager app's shell, or, with `win_` in front of its
name, in the window `sudo ward enroll` opens. `still_` in front of either turns animations off.
STATES and TESTS list the names (run this file to print them). `old_` = the shell for libadwaita before
1.4. tests/test_camera_page.py plays whole enrolments through the same Page with stand-in commands.
"""
from __future__ import annotations

import math
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import cairo  # noqa: E402
import numpy as np  # noqa: E402
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ward import app_window as aw, appui, enrolview  # noqa: E402
from ward.engine import calibration as cal, sweep as sweepmod  # noqa: E402

T = sweepmod.TICKS
FACE = (238, 70, 164, 200)                               # x, y, w, h in the mock frame
UP_OFF = [i for i, c in enumerate(sweepmod._TICK_CUE) if c in sweepmod.UP_CUES]
GLASSES_OFF = [i for i, c in enumerate(sweepmod._TICK_CUE) if c not in ("left", "down", "right")]


def frame(w=640, h=360, person=True, light=1.0, size=1.0):
    """A drawn stand-in for the camera picture: a plain figure in a room, no real face."""
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    cr = cairo.Context(surf)
    g = cairo.LinearGradient(0, 0, w, h)
    g.add_color_stop_rgb(0, 0.36, 0.39, 0.43); g.add_color_stop_rgb(1, 0.20, 0.22, 0.26)
    cr.set_source(g); cr.paint()
    cr.set_source_rgb(0.60, 0.64, 0.68); cr.rectangle(40, 30, 110, 150); cr.fill()
    if person:
        cr.translate(320, 360); cr.scale(size, size); cr.translate(0, -190)

        def oval(y, rx, ry, a0=0.0, a1=2 * math.pi):
            cr.save(); cr.translate(0, y); cr.scale(rx, ry); cr.arc(0, 0, 1, a0, a1); cr.restore(); cr.fill()
        cr.set_source_rgb(0.25, 0.36, 0.47); oval(240, 190, 130)
        cr.set_source_rgb(0.68, 0.53, 0.44); cr.rectangle(-30, 55, 60, 65); cr.fill()
        cr.set_source_rgb(0.80, 0.64, 0.53); oval(0, 70, 92)
        cr.set_source_rgb(0.23, 0.18, 0.16); oval(-28, 76, 74, math.pi, 2 * math.pi)
        for dx in (-25, 25):
            cr.arc(dx, -4, 5, 0, 2 * math.pi); cr.fill()
        cr.set_line_width(4); cr.arc(0, 32, 20, 0.35, math.pi - 0.35); cr.stroke()
    surf.flush()
    a = np.ndarray((h, w, 4), np.uint8, bytearray(surf.get_data()))[:, :, 2::-1]
    return (a * light).astype(np.uint8)


# ------------------------------------------------------------------ snapshots ----
def _intro(style="sweep", person=True, light=1.0, size=1.0, **k):
    s = {"phase": "intro", "style": "sweep", "frame": frame(person=person, light=light, size=size), "box": FACE if person else None,
         "light": "ok", "index": 0, "total": 3, "manual_start": True, "countdown": None, "condition": "", "face": person,
         "light_ok": True if person else None, "close_enough": True if person else None, "can_start": person,
         "start_refused": False, "laps": 2, "intro_text": "", "ready": person}
    if style != "sweep":
        s = {"phase": "intro", "frame": frame(), "box": FACE, "light": "ok", "index": 0, "total": 11 if style == "ring" else 8,
             "ready": True, "countdown": 4.0, "waited": 2.0}
        if style != "calibrate":
            s.update(intro_text="Copy the coach", manual_start=False)
    return {**s, **k}


def ticks(lo=0.0, hi=0.0, half=0.0, off=()):
    """Enrolled from `lo` to `hi` (shares of the circle, clockwise from the left), `half` more in work."""
    out = []
    for i in range(T):
        at = ((i / T) - 0.5) % 1.0
        out.append(0.0 if i in off else 1.0 if lo <= at < hi else 0.5 if hi <= at < hi + half else 0.0)
    return out


def _run(cue="sweep", at=None, reach=1.0, state="short", lap=1, **k):
    """`at` = where the nose is, as a share of the circle clockwise from the left."""
    ang = None if at is None else (at + 0.5) % 1.0 * 2 * math.pi
    x, y = (0.0, 0.0) if ang is None else (math.cos(ang) * reach, -math.sin(ang) * reach)
    shown = (x * 28.0, y * (12.0 if y > 0 else 20.0))
    lost = state in ("lost", "lost_far", "searching")
    move = {"centre": 1, "sweep": 2}.get(cue, 3)
    text = {"centre": "Look at the camera", "closer": "Lean in", "away": "Lean back"}.get(
        cue, "Turn your head slowly in a circle" if lap == 1 else "Once more, slowly round")
    s = {"phase": "run", "style": "sweep", "frame": frame(person=not lost), "box": None if lost else FACE, "light": "ok",
         "index": move - 1, "total": 3, "move": move, "lap": lap if move == 2 else 0, "laps": 2, "cue": cue, "text": text,
         "ticks": ticks(), "ticks_before": None if lap == 1 and move == 2 or move == 1 else ticks(0.0, 1.01), "ticks_off": [], "nose": {"angle": ang, "reach": reach if at is not None else 0.0}, "state": state,
         "shown": shown, "pose": None if lost else shown, "gaps": [], "progress": 0.4, "overall": 0.4, "lean": None, "up_skipped": False}
    return {**s, **k}


CAMERAS = {"ir": {"median": 0.19, "p95": 0.28, "limit": 0.33, "checks": 25}, "rgb": {"median": 0.22, "p95": 0.31, "limit": 0.36, "checks": 25}}


def _done(ok=True, **k):
    s = {"phase": "done", "style": "sweep", "frame": frame(), "box": FACE, "light": "ok", "index": 3, "total": 3, "ok": ok,
         "headline": "Your face is registered" if ok else "Not enough poses — nothing saved", "summary": "", "saved": ok,
         "models": 22 if ok else 0, "poses_saved": 11 if ok else 0, "poses_total": 11, "poses_got": 11 if ok else 4, "failed_kind": "" if ok else "poses", "missed": [], "up_skipped": False,
         "dark_ok": ok, "condition": "", "cameras": CAMERAS if ok else {}, "offer_glasses": ok, "closing_in": None}
    return {**s, **k}


RING = {"phase": "run", "index": 5, "total": 11, "cue": "left", "text": "Turn left", "target": (-28.0, 0.0), "progress": 0.4, "style": "ring",
        "pose": (-20.0, 1.0), "ok": True, "reach": "arrived", "box": FACE, "light": "ok", "ring_active": 4,
        "ring_segs": [list(p[3]) for p in cal.RING_POSES[1:9]], "ring_done": [k < 4 for k in range(8)]}


def _angle(cue):
    return sweepmod.CUE_ANGLE[cue]


STATES = {
    "intro": [_intro()],
    "intro_waiting": [{"phase": "intro", "style": "sweep", "waiting": True}],
    "intro_no_face": [_intro(person=False)],
    "intro_dark": [_intro(light=0.18, light_ok=False, can_start=False)],
    "intro_far": [_intro(size=0.45, close_enough=False, can_start=False)],
    "intro_stalled": [_intro(), {"phase": "intro", "style": "sweep", "camera_stalled": True}],
    "intro_refused": [_intro(person=False, start_refused=True)],
    "intro_glasses": [_intro(condition="glasses", laps=1)],
    "intro_ring": [_intro("ring")],
    "intro_calibrate": [_intro("calibrate")],
    "look": [_run("centre", state="arrived", progress=0.6, overall=0.12)],
    "circle": [_run(at=0.40, ticks=ticks(0.0, 0.36, 0.06))],
    "circle_far": [_run(at=0.62, reach=1.35, state="far", ticks=ticks(0.0, 0.5, 0.06))],
    "circle_fast": [_run(at=0.62, state="fast", ticks=ticks(0.0, 0.5))],
    "circle_lost": [_run(at=0.55, state="lost", ticks=ticks(0.0, 0.5))],
    "circle_lost_far": [_run(at=0.62, reach=1.3, state="lost_far", ticks=ticks(0.0, 0.5))],
    "circle_searching": [_run(at=0.55, state="searching", pose=None, nose={"angle": None, "reach": 0.0}, ticks=ticks(0.0, 0.5))],
    "circle_small": [_run(at=0.3, small=True, ticks=ticks(0.0, 0.3))],
    "circle_gaps": [_run(at=0.25, ticks=[max(a, b) for a, b in zip(ticks(0.0, 0.42), ticks(0.56, 0.94))],
                        gaps=[_angle("right"), _angle("left")], progress=0.8, overall=0.44)],
    "circle_no_up": [_run(at=0.80, ticks=ticks(0.72, 0.84, 0.05, off=UP_OFF), ticks_off=UP_OFF, up_skipped=True,
                         text="Turn your head slowly left, down and right")],
    "circle_dark": [_run(at=0.3, state="short", pose=None, light="dark", frame=frame(light=0.18), ticks=ticks(0.0, 0.3))],
    "circle_stalled": [_run(at=0.3, ticks=ticks(0.0, 0.3)), {"phase": "run", "style": "sweep", "camera_stalled": True}],
    "again": [_run(at=0.0, ticks=ticks(0.0, 0.99)), _run(at=0.14, lap=2, ticks=ticks(0.0, 0.11, 0.04), progress=0.1, overall=0.55)],
    "again_just": [_run(at=0.0, ticks=ticks(0.0, 0.99)), _run(at=0.02, lap=2, pass_done=True, progress=0.0, overall=0.5)],
    "glasses_circle": [_run(at=0.98, laps=1, ticks=ticks(0.95, 1.0, off=GLASSES_OFF), ticks_off=GLASSES_OFF, text="Turn your head slowly left, down and right")],
    "lean_in": [_run(at=0.0, lap=2, ticks=ticks(0.0, 0.99)), _run("closer", lean=1.05, ticks=[1.0] * T, progress=0.0, overall=0.8)],
    "lean_back": [_run(at=0.0, lap=2, ticks=ticks(0.0, 0.99)), _run("away", lean=0.89, state="arrived", ticks=[1.0] * T, progress=0.5, overall=0.95)],
    "ring_style": [dict(RING, frame=frame())],
    "done": [_done()],
    "done_missed": [_done(missed=["up", "up and to the right"], poses_saved=9, models=18)],
    "done_no_up": [_done(up_skipped=True, poses_total=8, poses_saved=8, models=16)],
    "done_glasses": [_done(offer_glasses=False, extra={"condition": "glasses", "models": 8, "missed": [], "stopped": False})],
    "done_glasses_failed": [_done(offer_glasses=False, extra={"condition": "glasses", "models": 0, "missed": [], "stopped": True})],
    "done_worker": [_done(False, failed_kind="worker")],
    "done_save": [_done(False, failed_kind="save", error="No space left on device")],
    "done_nothing": [_done(False)],
    "done_camera": [_done(False, failed_kind="camera")],
    "done_calibrate": [_intro("calibrate"), {"phase": "done", "frame": frame(), "index": 8, "total": 8, "ok": True, "headline": "Thresholds set from your measurements.",
                        "summary": "IR  25 measurements · median 0.19 · p95 0.28 → gate 0.33"}],
}

LOG = "2026-01-02T10:00:00 user=alex result={} ir=0.21 votes=cross:PASS frames=4 t=1240ms"
TESTS = {
    "closing": ("closing", None), "testing": ("testing", None),
    "worked": ("result", enrolview.test_result(0, LOG.format("accept"))),
    "failed": ("result", enrolview.test_result(1, LOG.format("no-match"))),
    "failed_dark": ("result", enrolview.test_result(1, LOG.format("dark"))),
    "refused": ("result", enrolview.test_result(126)),
}


# ---------------------------------------------------------------------- pages ----
class Page:
    """app_window.App without its application: the shipped methods on a plain object."""

    def __init__(self):
        appui._load_css()
        self.report, self.people, self._groups = {}, None, {}
        self.win = Adw.ApplicationWindow(title="ward", default_width=1040, default_height=780)
        self.stack = Gtk.Stack(); self._titles, self.pages = {}, {}
        for key, title, _icon in self.PAGES:
            page = Adw.PreferencesPage(); page.set_margin_top(6)
            self.pages[key] = page; self._titles[key] = title
            self.stack.add_titled(page, key, title)
        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        self.console_btn = Gtk.ToggleButton(icon_name="utilities-terminal-symbolic")
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        sc = Gtk.ScrolledWindow(vexpand=True); sc.set_child(self.stack); body.append(sc)
        self.console = aw.Console(); self.runner = aw.Runner(self.console, on_start=lambda: self.console_btn.set_active(True))
        rev = Gtk.Revealer(transition_duration=0); rev.set_child(self.console); rev.set_vexpand(False)
        self.console_btn.bind_property("active", rev, "reveal-child", 0); body.append(rev)
        self.toast = Adw.ToastOverlay()
        self.toast.set_child(self._adaptive_shell(body) if aw.adw_at_least(4) else self._legacy_shell(body))
        self.win.set_content(self.toast)
        self.stack.connect("notify::visible-child-name", self._on_page_changed)
        self.win.connect("map", lambda w: w.remove_css_class("solid-csd"))       # Xvfb's resize border is not ours
        self.win._keep = self

    def refresh(self, people=False):
        pass


for _n, _f in aw.App.__dict__.items():
    if (callable(_f) or _n == "PAGES") and _n not in Page.__dict__ and not _n.startswith("__"):
        setattr(Page, _n, _f)


def _settle(cw):
    """Stop what moves once it has eased into place: a widget that redraws forever cannot be captured."""
    def stop():
        for w in (cw.coach, cw.hero, cw.medal):
            w.stop()
        for sp in (cw.check_wait, cw.busy):
            sp.stop()
        return False
    GLib.timeout_add(1400, stop)


def app_page(snaps, title="Register your face", still=False, stage="card", result=None):
    a = Page(); cw = a._camera_page()
    a.cam_title.set_label(title)
    cw.stage, cw.result = stage, result
    if still:
        cw.coach.reduce_motion = cw.hero.reduce_motion = cw.medal.reduce_motion = True
    for s in snaps:
        cw._apply(s)
    _settle(cw)
    a.stack.set_transition_type(Gtk.StackTransitionType.NONE)
    a.stack.set_visible_child_name("camera")
    a._cam_hold(True)
    return a


def terminal_window(snaps, still=False):
    cw = appui.CalibrateWindow("ward setup")
    if still:
        cw.coach.reduce_motion = cw.hero.reduce_motion = cw.medal.reduce_motion = True
    for s in snaps:
        cw._apply(s)
    cw.win.connect("map", lambda w: w.remove_css_class("solid-csd"))
    cw.win._keep = cw; _settle(cw)
    return cw.win


def __getattr__(name):
    if name.startswith("old_"):
        aw.adw_at_least = lambda minor: False
        return __getattr__(name[4:])
    still = name.startswith("still_"); key = name[6:] if still else name
    if key.startswith("win_") and key[4:] in STATES:
        return lambda: terminal_window(STATES[key[4:]], still)
    if key in TESTS:
        stage, result = TESTS[key]
        return lambda: app_page([_done()], still=still, stage=stage, result=result).win
    if key == "measurements":                             # the folded row, opened
        def opened():
            a = app_page(STATES["done"], still=still); a.cam._folded.set_expanded(True)
            return a.win
        return opened
    if key in STATES:
        return lambda: app_page(STATES[key], still=still).win
    raise AttributeError(name)


if __name__ == "__main__":
    print("\n".join([*STATES, *TESTS])); sys.exit(0)
