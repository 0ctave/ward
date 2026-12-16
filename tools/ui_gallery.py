#!/usr/bin/env python3
"""Builder functions for tools/ui_shot.py — render real ward UI surfaces headlessly.

Each builder takes no args and returns a Gtk.Widget or window for ui_shot.py to capture. They
load ward's actual CSS (ward.appui._load_css) so the snapshot uses the real style classes, not an
approximation. Add a builder here when you want to iterate on a surface's look without a camera.

    tools/ui-shot.sh --out /tmp/x.png --build ward.tools.ui_gallery:cards --size 900x620
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from ward import appui  # noqa: E402  (loads ward's real CSS byte-string)


def _window(title, subtitle, content, width=900, height=620):
    appui._load_css()
    win = Adw.ApplicationWindow(default_width=width, default_height=height)
    tv = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    hb.set_title_widget(Adw.WindowTitle(title=title, subtitle=subtitle))
    tv.add_top_bar(hb)
    tv.set_content(content)
    win.set_content(tv)
    return win


def cards():
    """A sampler of ward's real style vocabulary — sanity-checks the harness picks up the CSS."""
    page = Adw.PreferencesPage()
    g = Adw.PreferencesGroup(title="People", description="Faces enrolled on this login")
    row = Adw.ActionRow(title="octave", subtitle="owner · 4 poses · last seen today")
    btn = Gtk.Button(label="Remove")
    btn.add_css_class("destructive-action")
    btn.set_valign(Gtk.Align.CENTER)
    row.add_suffix(btn)
    g.add(row)
    page.add(g)

    g2 = Adw.PreferencesGroup(title="Reliability")
    r2 = Adw.ActionRow(title="Accept rate", subtitle="balanced preset, last 50 attempts")
    pill = Gtk.Label(label="96%")
    pill.add_css_class("fu-pill")
    pill.add_css_class("ok")
    pill.set_valign(Gtk.Align.CENTER)
    r2.add_suffix(pill)
    g2.add(r2)
    page.add(g2)
    return _window("Ward", "gallery · cards", page)


def lab():
    """The live lab window in a busy, populated state — to verify the measurement readouts and the
    decision reason stay width-stable as numbers update (the AdwWindow allocation-warning fix)."""
    appui._load_css()
    w = appui.LabWindow(evaluator=None)
    # Simulate a mid-attempt frame without a camera: drive the labels the worker normally sets, with
    # a deliberately long reason and varied-length numbers (the values that used to jitter the width).
    for key, state in w.dec_rows.items():
        state.set_label("ACCEPT" if key != "strict" else "—")
        state.add_css_class("success" if key != "strict" else "fu-dim")
    w.reason_lbl.set_label("balanced — RGB must agree when it sees you well · one liveness PASS, no FAILs · learning on")
    ir = w.metric_rows["ir"]; rgb = w.metric_rows["rgb"]
    ir[0].set_label("0.19  (gate 0.33)"); ir[2].set_label("R/centre"); ir[3].set_label("1.38 / 1.41")
    rgb[0].set_label("1.02  (gate 0.33)"); rgb[2].set_label("R/ne"); rgb[3].set_label("–")
    for voter, cls in (("cross", "ok"), ("shadow", "warn"), ("motion", "ok")):
        w.votes_box.append(appui._pill(f"{voter} {'pass' if cls=='ok' else 'abstain'}", cls))
    w.pose_lbl.set_label("yaw +12°  pitch -5°  ·  primary IR")
    w.fps_lbl.set_label("28 fps")
    appui._set_pill(w.p_light, "ok · face 71", "ok")
    return w.win


def lab_quiet():
    """The same window with NOTHING recognised (dashes, empty pose, no vote pills, overexposed pill)
    and a longer worst-case model label. Rendered beside lab() it must come out the SAME width — that
    is the test: the window no longer resizes as the live values change frame to frame."""
    appui._load_css()
    w = appui.LabWindow(evaluator=None)
    # worst-case content for the fields that used to drive width: a long model label, a long light pill
    w.metric_rows["ir"][2].set_label("owner/glasses")   # longer than "R/centre" — must still be capped
    w.metric_rows["ir"][0].set_label("12.40  (gate 0.33)")   # big raw (stranger) — capped in its slot
    w.metric_rows["ir"][3].set_label("152.30 / 1.41")        # big whitened distance — must not widen the grid
    appui._set_pill(w.p_light, "Face overexposed", "warn")
    w.votes_box.append(appui._pill("no face"))          # the real no-face state always shows this pill
    w.fps_lbl.set_label("7 fps")
    return w.win


def empty_state():
    """How an empty page should look — Adw.StatusPage with one action."""
    page = Adw.StatusPage(title="No one is enrolled yet",
                          description="Register your face so you can unlock with it.",
                          icon_name="face-smile-symbolic")
    b = Gtk.Button(label="Set up Ward")
    b.add_css_class("suggested-action")
    b.add_css_class("pill")
    b.set_halign(Gtk.Align.CENTER)
    page.set_child(b)
    return _window("Ward", "gallery · empty state", page)
