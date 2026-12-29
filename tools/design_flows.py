#!/usr/bin/env python3
"""Design options for ward's setup wizard, enrolment cards and Advanced page (mock data only).

Each surface has three no-argument builders for tools/ui-shot.sh: `*_now` runs today's real page
code on a mock report, `*_a` and `*_b` are proposals. Nothing here opens a camera or runs a command.

    tools/ui-shot.sh --out /tmp/x.png --build tools.design_flows:wizard_a --size 1040x780 --theme dark

Surfaces: wizard, enrol_intro, enrol_done, advanced. The proposals use libadwaita 1.0 widgets inside
the app's own shell, so they inherit its fallback for libadwaita older than 1.4.
"""
from __future__ import annotations

import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import cairo  # noqa: E402
import numpy as np  # noqa: E402
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ward import app_window as aw, appui  # noqa: E402
from ward.app import setup_steps  # noqa: E402
from ward.engine.calibration import RING_POSES  # noqa: E402
from ward.gui import MAIN_INTRO  # noqa: E402

V, H = Gtk.Orientation.VERTICAL, Gtk.Orientation.HORIZONTAL

# ---------------------------------------------------------------- mock data ----
REPORT = {
    "profile": "A", "recogniser": "dlib", "embedder_ok": True,
    "cfg": {"recognition": {"recogniser": "dlib"},
            "liveness": {"antispoof_cnn": True, "shadow_toggle_ms": 133}},
    "levels": {"ok": 13, "warn": 1, "fail": 0},          # what health.collect() already counts
}
POSES = len(RING_POSES)                                  # the app enrols with the ring: hub, 8 directions, 2 leans
MODELS = POSES * 2                                       # one per pose and camera
MEASURED = {"ir": (POSES * 2, 0.19, 0.28, 0.33), "rgb": (POSES * 2, 0.22, 0.31, 0.36)}     # checks, median, p95, gate
FACE = (238, 70, 164, 200)                               # x, y, w, h in the mock frame


def _frame(w=640, h=360):
    """A drawn stand-in for the camera picture: a plain figure in a room, no real face."""
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    cr = cairo.Context(surf)
    g = cairo.LinearGradient(0, 0, w, h)
    g.add_color_stop_rgb(0, 0.36, 0.39, 0.43); g.add_color_stop_rgb(1, 0.20, 0.22, 0.26)
    cr.set_source(g); cr.paint()
    cr.set_source_rgb(0.60, 0.64, 0.68); cr.rectangle(40, 30, 110, 150); cr.fill()
    cx, cy = FACE[0] + FACE[2] / 2, FACE[1] + FACE[3] / 2
    cr.set_source_rgb(0.25, 0.36, 0.47)
    cr.save(); cr.translate(cx, h + 50); cr.scale(190, 130); cr.arc(0, 0, 1, 0, 2 * math.pi); cr.restore(); cr.fill()
    cr.set_source_rgb(0.68, 0.53, 0.44); cr.rectangle(cx - 30, cy + 55, 60, 65); cr.fill()
    cr.set_source_rgb(0.80, 0.64, 0.53)
    cr.save(); cr.translate(cx, cy); cr.scale(70, 92); cr.arc(0, 0, 1, 0, 2 * math.pi); cr.restore(); cr.fill()
    cr.set_source_rgb(0.23, 0.18, 0.16)
    cr.save(); cr.translate(cx, cy - 28); cr.scale(76, 74); cr.arc(0, 0, 1, math.pi, 2 * math.pi); cr.restore(); cr.fill()
    for dx in (-25, 25):
        cr.arc(cx + dx, cy - 4, 5, 0, 2 * math.pi); cr.fill()
    cr.set_line_width(4); cr.arc(cx, cy + 32, 20, 0.35, math.pi - 0.35); cr.stroke()
    surf.flush()
    a = np.ndarray((h, w, 4), np.uint8, bytearray(surf.get_data()))
    return a[:, :, 2::-1].copy()


# ------------------------------------------------- today's window, on mock data ----
class _App:
    """The manager's window without its application: the real shell, row and page methods of
    app_window.App bound to a plain object, so `now` is drawn by the code that ships."""
    PAGES = aw.App.PAGES

    def __init__(self):
        appui._load_css()
        self.report, self.people, self._groups = REPORT, None, {}
        self.win = Adw.ApplicationWindow(title="ward", default_width=1040, default_height=780)
        self.stack = Gtk.Stack(); self._titles, self.pages = {}, {}
        for key, title, _icon in self.PAGES:
            page = Adw.PreferencesPage(); page.set_margin_top(6)
            self.pages[key] = page; self._titles[key] = title
            self.stack.add_titled(page, key, title)
        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        self.console_btn = Gtk.ToggleButton(icon_name="utilities-terminal-symbolic")
        body = Gtk.Box(orientation=V); body.set_vexpand(True)
        sc = Gtk.ScrolledWindow(); sc.set_child(self.stack); sc.set_vexpand(True); body.append(sc)
        self.console = aw.Console()                      # same slide-up output panel as App.on_activate
        rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, transition_duration=0)
        self.console.set_margin_start(18); self.console.set_margin_end(18); self.console.set_margin_bottom(12)
        rev.set_child(self.console); rev.set_vexpand(False)
        self.console_btn.bind_property("active", rev, "reveal-child", 0); body.append(rev)
        self.win.set_content(self._adaptive_shell(body) if aw.adw_at_least(4) else self._legacy_shell(body))
        self.stack.connect("notify::visible-child-name", self._on_page_changed)
        # without a compositor (Xvfb) GTK draws a thick resize border that is not part of the design
        self.win.connect("map", lambda w: w.remove_css_class("solid-csd"))
        self.win._mock = self                            # keep the Python side alive with the window

    def _send_key(self, _k):
        pass

    def test_unlock(self):
        pass

    def show(self, name, child=None):
        if child is not None:
            self.stack.add_named(child, name)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.stack.set_visible_child_name(name)
        return self.win


for _n in ("_adaptive_shell", "_legacy_shell", "_on_page_changed", "_clear", "_group", "_button", "_row",
           "_advanced", "_wiz_render", "_nav_row", "_camera_page"):
    setattr(_App, _n, aw.App.__dict__[_n])


# ------------------------------------------------------------------ helpers ----

def _label(text, *classes, x=0.0, wrap=True, chars=0):
    lb = Gtk.Label(label=text, xalign=x, wrap=wrap)
    if x == 0.5:
        lb.set_justify(Gtk.Justification.CENTER)
    if chars:
        lb.set_max_width_chars(chars)
    for c in classes:
        lb.add_css_class(c)
    return lb


def _btn(text, *classes, sensitive=True):
    b = Gtk.Button(label=text); b.set_valign(Gtk.Align.CENTER); b.set_sensitive(sensitive)
    for c in classes:
        b.add_css_class(c)
    return b


def _icon(name, *classes, size=16):
    im = Gtk.Image.new_from_icon_name(name); im.set_pixel_size(size)
    for c in classes:
        im.add_css_class(c)
    return im


def _spinner(size=16):
    s = Gtk.Spinner(); s.set_size_request(size, size); s.set_valign(Gtk.Align.CENTER); s.start()
    return s


def _rowof(title, subtitle="", prefix=None, suffixes=(), cls=Adw.ActionRow):
    r = cls(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
    if hasattr(r, "set_subtitle_lines"):
        r.set_subtitle_lines(3)
    if prefix is not None:
        r.add_prefix(prefix)
    for s in suffixes:
        r.add_suffix(s) if hasattr(r, "add_suffix") else r.add_action(s)
        if isinstance(s, Gtk.Button) and cls is Adw.ActionRow:
            s.update_property([Gtk.AccessibleProperty.LABEL], [f"{s.get_label()}: {title}"])
            r.set_activatable_widget(s)
    return r


def _state(text, *classes):
    lb = _label(text, *(classes or ("dim-label",)), wrap=False); lb.set_valign(Gtk.Align.CENTER)
    return lb


def _groupof(title="", desc="", rows=()):
    g = Adw.PreferencesGroup(title=GLib.markup_escape_text(title), description=GLib.markup_escape_text(desc))
    for r in rows:
        g.add(r)
    return g


def _clamp(child, width=600):
    c = Adw.Clamp(maximum_size=width, tightening_threshold=width); c.set_child(child)
    return c


def _flow(children, start=(), end=(), width=600, spacing=24, centre=False):
    """A full-window flow page: scrolling content over one fixed row of buttons."""
    col = Gtk.Box(orientation=V, spacing=spacing)
    for s in ("top", "bottom", "start", "end"):
        getattr(col, f"set_margin_{s}")(24)
    for c in children:
        col.append(c)
    if centre:
        col.set_valign(Gtk.Align.CENTER)
    sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER); sc.set_child(_clamp(col, width + 48)); sc.set_vexpand(True)
    bar = Gtk.Box(spacing=12)
    for s in ("top", "bottom"):
        getattr(bar, f"set_margin_{s}")(12)
    for s in ("start", "end"):
        getattr(bar, f"set_margin_{s}")(24)
    for b in start:
        bar.append(b)
    gap = Gtk.Box(); gap.set_hexpand(True); bar.append(gap)
    for b in end:
        bar.append(b)
    page = Gtk.Box(orientation=V); page.append(sc)
    page.append(Gtk.Separator(orientation=H)); page.append(_clamp(bar, width + 48))
    return page


def _camera(width, height):
    p = appui.Preview(width, height); p.plain = True
    p.set_frame(_frame()); p.set_halign(Gtk.Align.CENTER)
    return p


def _coach(width, height, ok=False):
    """The enrolment figure as it is today (another agent owns its redesign)."""
    c = appui.CoachView(width, height)
    c.dark = Adw.StyleManager.get_default().get_dark()
    c.reduce_motion = True              # a still: the finished figure redraws forever and never settles to capture
    c.set_pose(0.0, 0.0, "centre", 1.0 if ok else 0.0, ok)
    return c


# =================================================================== wizard ====
# The infrared step, running: the longest wait in setup that is not the enrolment itself.
def _wizard(i=1, status="running"):
    steps = setup_steps(REPORT)
    st = {s["key"]: "ok" for s in steps if s.get("satisfied")}
    st["cameras"] = "ok"; st[steps[i]["key"]] = status
    return {"steps": steps, "i": i, "status": st}


def wizard_now():
    a = _App(); a._wiz = _wizard()
    a.wiz_page = Adw.PreferencesPage(); a._groups[a.wiz_page] = []
    a.stack.add_named(a.wiz_page, "setup"); a._wiz_render()
    # Runner opens the console whenever a command starts, so a running step always shows it
    a.console_btn.set_active(True); appui._set_pill(a.console.state, "running", "accent")
    a.console.write("$ \U0001f511 ward emitter probe\n\n\u258c emitter probe\n  finds the IR LED control by measurement \u2014 sit in front of "
                    "the camera, any lighting, keep still\n  \u00b7 unit 5 sel 2 [25]\u2192[0]: face 61/118 delta +57 latency 133 ms\n")
    return a.show("setup")


def wizard_a():
    """Checklist: every step in view; the current one opens in place."""
    done = lambda: _icon("emblem-ok-symbolic", "success")                      # noqa: E731

    def num(n):
        lb = _label(str(n), "dim-label", "numeric", x=0.5, wrap=False); lb.set_size_request(16, -1)   # as wide as an icon
        return lb
    now = _rowof("Test the infrared light", "Sit in front of the camera and keep still. Ward switches the light on and off "
                 "and watches how your face changes.", _spinner(), [_state("Working…", "accent")])
    later = [_rowof("Register your face", "Follow the ring with your head, about 15 seconds", num(3)),
             _rowof("Unlock your keyring by face", "Optional. Needs your login password once", num(4)),
             _rowof("Turn on face unlock", "For login, sudo and administrator prompts", num(5))]
    page = _flow([
        _groupof("Step 2 of 5", "Your password always works, during setup and after it.",
                 [_rowof("Find the cameras", "Infrared and colour camera found", done()), now, *later]),
        _groupof("Already in place", "", [
            _rowof("Face recogniser", "dlib is installed", done()),
            _rowof("Extra check against photos", "On, using the colour camera", done())]),
    ], start=[_btn("Leave setup", sensitive=False)],
        end=[_btn("Skip this step", sensitive=False), _btn("Continue", "suggested-action", sensitive=False)])
    return _App().show("setup", page)


def _phases(names, current):
    box = Gtk.Box(spacing=12); box.set_halign(Gtk.Align.CENTER)
    for i, n in enumerate(names):
        if i:
            s = Gtk.Separator(orientation=H); s.set_valign(Gtk.Align.CENTER); s.set_size_request(36, -1); box.append(s)
        box.append(appui._pill(f"{i + 1}  {n}", "accent" if i == current else ""))
    return box


def wizard_b():
    """Three stages: Ward prepares the computer by itself, then your face, then the switch."""
    head = Gtk.Box(orientation=V, spacing=12)
    ic = _icon("camera-web-symbolic", "accent", size=72); ic.set_margin_bottom(6); head.append(ic)
    head.append(_label("Sit in front of the camera and keep still", "title-1", x=0.5, chars=30))
    head.append(_label("Ward is testing the infrared light, which lets it see you in the dark. "
                       "You have nothing to press.", x=0.5, chars=52))
    checks = _groupof(rows=[
        _rowof("Cameras", "", _icon("emblem-ok-symbolic", "success"), [_state("Infrared and colour")]),
        _rowof("Infrared light", "", _spinner(), [_state("Testing…", "accent")]),
        _rowof("Face recogniser", "", _icon("emblem-ok-symbolic", "success"), [_state("Installed")]),
        _rowof("Extra check against photos", "", _icon("emblem-ok-symbolic", "success"), [_state("On")])])
    page = _flow([_phases(["Prepare", "Your face", "Turn on"], 0), head, checks,
                  _label("Your password always works, during setup and after it.", "dim-label", x=0.5)],
                 start=[_btn("Leave setup", sensitive=False)],
                 end=[_btn("Register your face", "suggested-action", sensitive=False)], width=520, centre=True)
    return _App().show("setup", page)


# ================================================================ enrolment ====
def _enrol_now(snap):
    a = _App(); cw = a._camera_page()
    a.cam_title.set_label("Register")
    cw.coach.reduce_motion = True       # a still, see _coach
    cw._apply(snap)
    return a.show("camera")


def enrol_intro_now():
    return _enrol_now({"phase": "intro", "frame": _frame(), "box": FACE, "light": "ok", "ready": True, "countdown": 4.0,
                       "index": 0, "total": POSES, "intro_text": MAIN_INTRO})


def _summary():
    lines = ["Your face is set up — you can now unlock with your face.", f"Enrolled {MODELS} pose models."]
    for sp, (n, med, p95, gate) in MEASURED.items():
        lines.append(f"{sp.upper()}  {n} checks · median {med:.2f} · p95 {p95:.2f} → gate {gate}")
    lines.append("Works in the dark too: at night the camera's own infrared light shows the same face.")
    return "\n".join(lines)


def enrol_done_now():
    return _enrol_now({"phase": "done", "frame": _frame(), "box": FACE, "light": "ok", "ok": True, "index": POSES,
                       "total": POSES, "offer_glasses": True, "closing_in": 9.0, "summary": _summary(),
                       "headline": f"Enrolled {MODELS} models · gate set from your real distances"})


def _cam_app(page):
    a = _App(); a._titles["camera"] = "Register your face"
    return a.show("camera", page)


def enrol_intro_a():
    """Camera first: can it see you? Three live checks, then it starts by itself."""
    checks = Gtk.Box(spacing=24); checks.set_halign(Gtk.Align.CENTER)
    for text in ("Face in view", "Enough light", "Close enough"):
        b = Gtk.Box(spacing=6); b.append(_icon("emblem-ok-symbolic", "success")); b.append(_label(text + "\u2009", wrap=False)); checks.append(b)
    head = Gtk.Box(orientation=V, spacing=6)
    head.append(_label("The camera sees you well", "title-2", x=0.5))
    head.append(_label("Next, move your head to fill a ring. It takes about 15 seconds.", x=0.5))
    page = _flow([_camera(560, 315), checks, head,
                  _label("Your password always works, whatever happens here.", "dim-label", x=0.5)],
                 start=[_btn("Cancel")], end=[_state("Starts by itself in 4 seconds"), _btn("Start now", "suggested-action")],
                 centre=True)
    return _cam_app(page)


def enrol_intro_b():
    """Explain first: the three things you will do, and nothing starts until you press Start."""
    num = lambda n: _label(str(n), "title-3", "accent", "numeric", wrap=False)   # noqa: E731
    you = Gtk.Box(spacing=18); you.add_css_class("card")      # same surface as the list above it
    cam = _camera(176, 99); cam.set_margin_top(12); cam.set_margin_bottom(12); cam.set_margin_start(12); you.append(cam)
    t = Gtk.Box(orientation=V, spacing=6); t.set_valign(Gtk.Align.CENTER); t.set_hexpand(True)
    t.append(_label("The camera sees you", "heading"))
    t.append(_label("Sit as you normally do, in your usual light.", "dim-label")); you.append(t)
    tick = _icon("emblem-ok-symbolic", "success"); tick.set_margin_end(18); you.append(tick)
    page = _flow([
        _groupof("Three short moves, about 15 seconds", "Ward shows each one on screen as you go.", [
            _rowof("Look at the camera", "Ward notes how you normally sit", num(1)),
            _rowof("Turn your head slowly", "Follow the arrow until the whole ring is filled", num(2)),
            _rowof("Lean in, then lean back", "So Ward knows you from near and from far", num(3))]),
        you,
        _label("Ward keeps measurements of your face, not pictures. Your password always works.", "dim-label", x=0.5),
    ], start=[_btn("Cancel")], end=[_btn("Start", "suggested-action")], centre=True)
    return _cam_app(page)


def _details_rows():
    rows = [_rowof("Saved views of your face", "", None, [_state(str(MODELS), "dim-label", "numeric")])]
    for sp, name in (("ir", "Infrared camera"), ("rgb", "Colour camera")):
        n, med, _p95, gate = MEASURED[sp]
        rows.append(_rowof(name, f"{n} checks", None, [_state(f"typical {med:.2f} · limit {gate:.2f}", "dim-label", "numeric")]))
    return rows


def enrol_done_a():
    """Try it: the next thing to do is one real test, while you are still in place."""
    head = Gtk.Box(orientation=V, spacing=12)
    head.append(_coach(260, 220, ok=True))
    head.append(_label("Your face is registered", "title-1", x=0.5))
    head.append(_label("Try it now, while you are in front of the camera. It works like a real unlock.", x=0.5, chars=50))
    b = _btn("Test unlock", "suggested-action", "pill"); b.set_halign(Gtk.Align.CENTER); b.set_margin_top(6); head.append(b)
    ex = _rowof("Measurements", "How closely your own face matched", None, cls=Adw.ExpanderRow)
    for r in _details_rows():
        ex.add_row(r)
    more = _groupof(rows=[
        _rowof("Do you also wear glasses?", "Four more poses with them on", None, [_btn("Add glasses")]), ex])
    page = _flow([head, more, _label("If Ward ever misses you, your password works as before.", "dim-label", x=0.5)],
                 end=[_btn("Finish")], width=520, centre=True)
    return _cam_app(page)


def enrol_done_b():
    """Receipt: what Ward can recognise now, and what is still missing."""
    head = Gtk.Box(spacing=18)
    head.append(_icon("emblem-ok-symbolic", "success", size=40))
    t = Gtk.Box(orientation=V, spacing=6); t.set_hexpand(True)
    t.append(_label("Your face is registered", "title-2"))
    t.append(_label("Here is what Ward learned. Your password still works everywhere.", "dim-label")); head.append(t)
    ok = lambda: _icon("emblem-ok-symbolic", "success")                        # noqa: E731
    knows = _groupof("Ward knows you", "", [
        _rowof("From every side", f"All {POSES} poses were saved", ok()),
        _rowof("In the dark", "The infrared camera lights your face itself", ok()),
        _rowof("With glasses", "Not registered yet. Four more poses with them on", _icon("list-add-symbolic", "dim-label"),
               [_btn("Add glasses")])])
    rows = []
    for sp, name in (("ir", "Infrared camera"), ("rgb", "Colour camera")):
        n, med, _p95, gate = MEASURED[sp]
        bar = appui.MetricBar(); bar.set_hexpand(False); bar.set_size_request(150, 12); bar.set_valign(Gtk.Align.CENTER)
        bar.set(med, gate)
        bar.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}: {med:.2f} of a limit of {gate:.2f}"])
        rows.append(_rowof(name, f"You typically score {med:.2f}, the limit is {gate:.2f}", None, [bar]))
    strict = _groupof("How close a match must be", "Measured from your own face. Lower is closer, and the mark is the limit.", rows)
    page = _flow([head, knows, strict], end=[_btn("Finish", "suggested-action")])
    return _cam_app(page)


# ================================================================= advanced ====
def advanced_now():
    a = _App(); a._advanced(REPORT)
    return a.show("advanced")


def _switch(on=True, name=""):
    s = Gtk.Switch(active=on); s.set_valign(Gtk.Align.CENTER)
    s.update_property([Gtk.AccessibleProperty.LABEL], [name])
    return s


def _part(icon, title, state, rows=(), open_=False):
    ex = _rowof(title, state, _icon(icon), cls=Adw.ExpanderRow)
    for r in rows:
        ex.add_row(r)
    ex.set_expanded(open_)
    return ex


def _testing():
    return _part("utilities-system-monitor-symbolic", "Lab and recording", "For testing unlock rules", [
        _rowof("Open the lab", "Live scores from the camera", None, [_btn("Open")]),
        _rowof("Record camera frames", "Saves pictures of you in /etc/ward/lab/frames", None, [_btn("Record")])])


def advanced_a():
    """By reason for coming here: something is wrong, something changed, or you are testing."""
    a = _App(); p = a.pages["advanced"]; n = REPORT["levels"]
    p.add(_groupof("If something is not working", "", [
        _rowof("Check everything", f"Last look: {n['ok']} checks fine, {n['warn']} to look at",
               _icon("dialog-warning-symbolic", "warning"), [_btn("Run full check", "suggested-action")]),
        _rowof("Show all settings", "Every value Ward uses, for a bug report", None, [_btn("Show")])]))
    p.add(_groupof("If the camera or computer changed", "", [
        _rowof("Find the cameras again", "Infrared and colour camera found", None, [_btn("Find")]),
        _rowof("Test the infrared light again", "Working, switches in 133 ms", None, [_btn("Test")]),
        _rowof("Run the whole setup again", "Goes through every step. You can leave between steps", None, [_btn("Start")])]))
    p.add(_groupof("How Ward decides it is you", "", [
        _rowof("Extra check against photos", "Uses the colour camera in daylight", None, [_switch(name="Extra check against photos")]),
        _rowof("Face recogniser", "dlib. After a change, everyone registers again", None, [_btn("Change…")])]))
    p.add(_groupof(rows=[_testing()]))
    return a.show("advanced")


def advanced_b():
    """By part: each part of Ward says how it is, and opens to what you can do with it."""
    a = _App(); p = a.pages["advanced"]
    p.add(_groupof("Parts of Ward", "Open a part to test it or change it.", [
        _part("camera-web-symbolic", "Cameras", "Infrared and colour camera found", [
            _rowof("Find the cameras again", "After plugging in or replacing one", None, [_btn("Find")])]),
        _part("weather-clear-night-symbolic", "Infrared light", "Working, switches in 133 ms", [
            _rowof("Test the light again", "Shows your face in the dark. Keep still during the test",
                   None, [_btn("Test")])], open_=True),
        _part("avatar-default-symbolic", "Face recogniser", "dlib", [
            _rowof("Use ArcFace instead", "Everyone must register again afterwards", None, [_btn("Switch…")])]),
        _part("security-high-symbolic", "Extra check against photos", "On", [
            _rowof("Use this check", "Colour camera, in daylight", None, [_switch(name="Use this check")])])]))
    tools = _groupof("Tools", "", [
        _rowof("Full check", "Goes through every part and says what to do", _icon("utilities-terminal-symbolic"), [_btn("Run")]),
        _rowof("All settings", "Every value Ward uses", _icon("document-properties-symbolic"), [_btn("Show")]),
        _testing()])
    p.add(tools)
    p.add(_groupof(rows=[_rowof("Run the whole setup again", "Goes through every step. You can leave between steps",
                                _icon("system-run-symbolic"), [_btn("Start")])]))
    return a.show("advanced")
