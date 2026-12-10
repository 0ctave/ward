#!/usr/bin/env python3
"""Headless screenshot harness for ward's GTK4/libadwaita UI.

GNOME 46 (the reference machine) blocks D-Bus screenshots, so this renders a widget or window
under a virtual display and saves a PNG you can look at — closing the see-and-iterate loop for
UI work that CI can't otherwise verify. It captures with GTK's OWN GSK renderer (no external
screenshot tool), so it only needs a display backend to realize the widgets.

It is a DEV TOOL: it imports nothing from ward at module load, is never imported by the package,
and has no effect on the test suite.

Usage (needs the GTK typelib env + a display — see tools/ui-shot.sh for the one-liner):

    GSK_RENDERER=cairo python3 tools/ui_shot.py --out /tmp/x.png \
        --build ward._ui_gallery:manager --size 1100x740 --theme dark

--build points at "module:function"; the function takes no args and returns either an
Adw-/Gtk- top-level window (captured whole) or a plain Gtk.Widget (wrapped in a window with a
HeaderBar for context). With no --build, a self-test window is drawn (proves the pipeline).
"""
from __future__ import annotations

import argparse
import importlib
import os
import sys

# make the dev checkout importable (this file lives in <repo>/tools/)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# default to the software renderer: the GL renderer needs a GPU/DRI3 the virtual display lacks
os.environ.setdefault("GSK_RENDERER", "cairo")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402


def _self_test():
    """A small libadwaita window — proves the harness renders + captures."""
    win = Adw.ApplicationWindow(default_width=640, default_height=400)
    tv = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    hb.set_title_widget(Adw.WindowTitle(title="Ward", subtitle="ui_shot self-test"))
    tv.add_top_bar(hb)
    page = Adw.StatusPage(title="It renders", description="libadwaita captured headlessly",
                          icon_name="face-smile-symbolic")
    btn = Gtk.Button(label="Suggested action")
    btn.add_css_class("suggested-action")
    btn.add_css_class("pill")
    btn.set_halign(Gtk.Align.CENTER)
    page.set_child(btn)
    tv.set_content(page)
    win.set_content(tv)
    return win


def _load_builder(spec):
    if not spec:
        return _self_test
    mod, _, fn = spec.partition(":")
    if not mod or not fn:
        sys.exit(f"--build must be module:function, got {spec!r}")
    return getattr(importlib.import_module(mod), fn)


def _as_window(obj):
    """Accept a top-level window as-is; wrap a bare widget in a titled window for context."""
    if isinstance(obj, (Gtk.Window,)):
        return obj
    win = Adw.ApplicationWindow(default_width=960, default_height=640)
    tv = Adw.ToolbarView()
    tv.add_top_bar(Adw.HeaderBar())
    tv.set_content(obj)
    win.set_content(tv)
    return win


def _capture(win, out):
    """Render the realized window to a texture via its GSK renderer and save a PNG."""
    width = win.get_width() or win.get_default_size()[0] or 960
    height = win.get_height() or win.get_default_size()[1] or 640
    paintable = Gtk.WidgetPaintable.new(win)
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    if node is None:
        return False, "nothing to render (widget not drawn yet)"
    renderer = win.get_native().get_renderer()
    texture = renderer.render_texture(node, None)  # bounds=None → render the whole node
    texture.save_to_png(out)
    return True, f"{width}x{height}"


def main(argv):
    ap = argparse.ArgumentParser(description="Render a ward GTK widget/window to a PNG.")
    ap.add_argument("--out", required=True)
    ap.add_argument("--build", default="", help="module:function returning a widget/window")
    ap.add_argument("--size", default="", help="WxH default window size, e.g. 1100x740")
    ap.add_argument("--theme", choices=["dark", "light"], default="dark")
    ap.add_argument("--hold-ms", type=int, default=500, help="settle time before capture")
    args = ap.parse_args(argv)

    Adw.init()
    sm = Adw.StyleManager.get_default()
    sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK if args.theme == "dark" else Adw.ColorScheme.FORCE_LIGHT)

    builder = _load_builder(args.build)
    app = Adw.Application(application_id="org.ward.uishot", flags=0)
    rc = {"ok": False, "msg": "did not run"}

    def on_activate(a):
        win = _as_window(builder())
        if args.size:
            w, _, h = args.size.partition("x")
            win.set_default_size(int(w), int(h))
        win.set_application(a)
        win.present()

        def shoot():
            try:
                rc["ok"], rc["msg"] = _capture(win, args.out)
            except Exception as e:  # never hang the harness
                rc["ok"], rc["msg"] = False, f"{type(e).__name__}: {e}"
            a.quit()
            return False

        GLib.timeout_add(args.hold_ms, shoot)

    app.connect("activate", on_activate)
    app.run([])
    print(("captured " + rc["msg"]) if rc["ok"] else ("FAILED: " + rc["msg"]), file=sys.stderr)
    return 0 if rc["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
