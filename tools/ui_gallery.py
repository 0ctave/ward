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
