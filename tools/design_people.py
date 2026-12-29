#!/usr/bin/env python3
"""Design options for the People and Settings pages — mock data only, rendered by tools/ui-shot.sh.

    tools/ui-shot.sh --out /tmp/x.png --build tools.design_people:people_a --theme dark --size 1040x1000

Per surface: *_now mirrors ward/app_window.py as it is today; *_a and *_b are alternatives that
differ in structure. Nothing here is wired to a command and nothing is imported by the package.
Every widget is libadwaita 1.1 material except the window shell, for which the app already has a
fallback (App._legacy_shell).
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ward import __version__, appui  # noqa: E402
from ward.engine import policy as polmod  # noqa: E402

PAGES = (("Overview", "go-home-symbolic"), ("People", "system-users-symbolic"),
         ("Reliability", "emblem-ok-symbolic"), ("Settings", "emblem-system-symbolic"),
         ("Advanced", "applications-engineering-symbolic"))

# the shape appdata.people() returns
ALEX = {"name": "Alex", "owner": True, "models": {"ir": 8, "rgb": 8}, "learned": 5, "conditions": ["glasses"],
        "enrolled": "2026-11-12", "last_seen": "2026-12-29T08:41:07"}
SAM = {"name": "Sam", "owner": False, "models": {"ir": 8, "rgb": 7}, "learned": 0, "conditions": [],
       "enrolled": "2026-12-02", "last_seen": "2026-12-27T19:12:40"}
CALIBRATED = "2026-11-12"
SEEN = {"Alex": "today at 08:41", "Sam": "Sunday at 19:12"}
REGISTERED = {"Alex": "12 November 2026", "Sam": "2 December 2026"}
LEVELS = ["Convenience", "Balanced", "Strict", "Password only"]


# ---- shared pieces
def _esc(s):
    return GLib.markup_escape_text(s)


def _shell(active, content, bottom=None, overlay=None):
    """The manager's window: sidebar, page title, Refresh and console buttons."""
    appui._load_css()
    win = Adw.ApplicationWindow(default_width=1040, default_height=1000, title="ward")
    split = Adw.NavigationSplitView()
    split.set_min_sidebar_width(200); split.set_max_sidebar_width(260)
    side = Gtk.ListBox(); side.add_css_class("navigation-sidebar")
    for title, icon in PAGES:
        box = Gtk.Box(spacing=12, margin_top=10, margin_bottom=10)
        box.append(Gtk.Image.new_from_icon_name(icon)); box.append(Gtk.Label(label=title, xalign=0))
        row = Gtk.ListBoxRow(); row.set_child(box); side.append(row)
        if title == active:
            side.select_row(row)
    stv = Adw.ToolbarView(); sh = Adw.HeaderBar()
    sh.set_title_widget(Adw.WindowTitle(title="Ward", subtitle=f"v{__version__}"))
    stv.add_top_bar(sh); stv.set_content(side)
    split.set_sidebar(Adw.NavigationPage(title="Ward", child=stv))
    ctv = Adw.ToolbarView(); ch = Adw.HeaderBar()
    for icon, name in (("view-refresh-symbolic", "Refresh status"), ("utilities-terminal-symbolic", "Show the command output")):
        b = Gtk.Button(icon_name=icon, tooltip_text=name)
        b.update_property([Gtk.AccessibleProperty.LABEL], [name]); ch.pack_end(b)
    ctv.add_top_bar(ch)
    ctv.set_content(content)
    if bottom is not None:
        ctv.add_bottom_bar(bottom)
    split.set_content(Adw.NavigationPage(title=active, child=ctv))
    root = split
    if overlay is not None:
        overlay.set_child(split); root = overlay
    win.set_content(root)
    return win


def _group(page, title, desc=""):
    g = Adw.PreferencesGroup(title=_esc(title), description=_esc(desc)); page.add(g); return g


def _button(label, style="", about=""):
    b = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    if style:
        b.add_css_class(style)
    if about:
        b.update_property([Gtk.AccessibleProperty.LABEL], [f"{label}: {about}"])
    return b


def _row(add, title, sub="", icon=None, suffix=None, button=None, style="flat", prefix=None):
    """`add` is group.add or expander.add_row."""
    r = Adw.ActionRow(title=_esc(title), subtitle=_esc(sub)); r.set_subtitle_lines(3)
    if icon:
        r.add_prefix(Gtk.Image.new_from_icon_name(icon))
    if prefix is not None:
        r.add_prefix(prefix)
    if button:
        suffix = _button(button, style, about=title)
    if suffix is not None:
        if not button:
            suffix.update_property([Gtk.AccessibleProperty.LABEL], [title])
        r.add_suffix(suffix); r.set_activatable_widget(suffix)
    add(r)
    return r


def _switch(on):
    return Gtk.Switch(active=on, valign=Gtk.Align.CENTER)


def _drop(names, current):
    d = Gtk.DropDown.new_from_strings(names); d.set_valign(Gtk.Align.CENTER); d.set_selected(names.index(current))
    return d


# ---- People
def people_now():
    page = Adw.PreferencesPage(); page.set_margin_top(6)
    g = _group(page, "People who can unlock this login",
               "Any registered face unlocks this account. Register only people you would give your password to.")
    for x in (ALEX, SAM):
        cams = " · ".join(f"{sp.upper()} {n}" for sp, n in sorted(x["models"].items()))
        sub = [f"{cams} poses", f"registered {x['enrolled']}", f"last unlock {x['last_seen'][:16].replace('T', ' ')}",
               ("with " + ", ".join(x["conditions"])) if x["conditions"] else ""]
        ex = Adw.ExpanderRow(title=x["name"] + (" (account owner)" if x["owner"] else ""), subtitle=" · ".join(s for s in sub if s))
        ex.add_prefix(Gtk.Image.new_from_icon_name("avatar-default-symbolic"))
        _row(ex.add_row, "Register again", "replaces this person's face models with a fresh guided sweep", button="Register again")
        for c in x["conditions"]:
            _row(ex.add_row, f"Condition: {c}", "extra models taken while wearing it", button="Remove")
        _row(ex.add_row, "Add a condition", "glasses, headset… — a short sweep while wearing it", button="Add…")
        if x["learned"]:
            _row(ex.add_row, "Learned models", f"{x['learned']} added automatically after confident unlocks", button="Forget")
        if x["owner"]:
            _row(ex.add_row, "Delete all my face models", "face unlock stops working until you register again",
                 button="Delete", style="destructive-action")
        else:
            _row(ex.add_row, "Remove this person", "they can no longer unlock this login", button="Remove", style="destructive-action")
        g.add(ex); ex.set_expanded(x["owner"])
    _row(g.add, "Register another person", "a family member or a second look — same guided window, under their name",
         "list-add-symbolic", button="Add…", style="suggested-action")
    g = _group(page, "Thresholds")
    _row(g.add, "Recalibrate", f"calibrated {CALIBRATED} · eight guided passes re-measure your real distances",
         "view-refresh-symbolic", button="Calibrate")
    return _shell("People", page)


def _tile(x, group=None):
    """One person as a selectable tile (a grouped ToggleButton, so arrow keys and Space work)."""
    b = Gtk.ToggleButton(active=group is None, hexpand=True)
    if group is not None:
        b.set_group(group)
    box = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
    box.append(Adw.Avatar(size=48, text=x["name"], show_initials=True))
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
    name = Gtk.Label(label=x["name"], xalign=0); name.add_css_class("heading"); text.append(name)
    for line in ("Account owner" if x["owner"] else "Can also unlock", f"Last unlock {SEEN[x['name']]}"):
        lb = Gtk.Label(label=line, xalign=0, wrap=True); lb.add_css_class("caption"); text.append(lb)
    box.append(text)
    tick = Gtk.Image.new_from_icon_name("object-select-symbolic"); tick.set_opacity(1 if group is None else 0)
    box.append(tick)
    b.set_child(box)
    return b


def people_a():
    """Pick a person at the top; everything about them is laid out below, no expanders."""
    page = Adw.PreferencesPage(); page.set_margin_top(6)
    g = _group(page, "Who can unlock this login", "Anyone here can do everything you can on this account. Your password always works too.")
    add = Gtk.Button(valign=Gtk.Align.CENTER); add.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add a person…"))
    add.add_css_class("flat"); g.set_header_suffix(add)
    strip = Gtk.Box(spacing=12, homogeneous=True)
    first = _tile(ALEX); strip.append(first); strip.append(_tile(SAM, first)); g.add(strip)

    g = _group(page, "Looks Ward knows for Alex", "If Ward misses Alex when something changes, add that look.")
    # `enroll --fresh` deletes every model of this person, added looks and learned views included
    _row(g.add, "Usual look", f"Registered {REGISTERED['Alex']} with the infrared and colour cameras. Registering again also clears the looks below.", "avatar-default-symbolic", button="Register again")
    _row(g.add, "With glasses", "Added on top of the usual look", "avatar-default-symbolic", button="Remove")
    _row(g.add, "Learned from unlocks", "5 views added automatically after confident unlocks", "document-open-recent-symbolic", button="Forget")
    _row(g.add, "Add a look", "Glasses, a hat or a headset: a short sweep while wearing it", "list-add-symbolic", button="Add…", style="suggested-action")

    g = _group(page, "Matching")
    _row(g.add, "How close a match must be", f"Measured from Alex's face on {REGISTERED['Alex']}. Measure again if unlocks have become unreliable.",
         button="Measure again")
    g = _group(page, "Remove")
    _row(g.add, "Delete Alex's face data", "Alex uses the password until registered again. Sam is not affected.",
         button="Delete", style="destructive-action")
    return _shell("People", page)


def people_b():
    """Start from what you came to do; the people list below only shows and removes what is stored."""
    page = Adw.PreferencesPage(); page.set_margin_top(6)
    g = _group(page, "What would you like to do?", "Each one opens the camera here, in this window. Your password keeps working throughout.")
    _row(g.add, "Ward often misses me", "Register again in your usual light. This replaces everything stored for you, added looks included.",
         "view-refresh-symbolic", button="Register again", style="")
    _row(g.add, "I sometimes look different", "A short sweep with glasses, a hat or a headset. Nothing is replaced.",
         "list-add-symbolic", button="Add a look…", style="")
    _row(g.add, "Someone else needs to unlock this login", "They will be able to do everything you can on this account.",
         "contact-new-symbolic", button="Add a person…", style="")

    g = _group(page, "Who can unlock this login", "Open a person to see or delete what is stored about their face.")
    for x in (ALEX, SAM):
        n = x["name"]
        ex = Adw.ExpanderRow(title=n + (" (account owner)" if x["owner"] else ""), subtitle=f"Last unlock {SEEN[n]}")
        ex.add_prefix(Adw.Avatar(size=32, text=n, show_initials=True))
        _row(ex.add_row, "Usual look", f"Registered {REGISTERED[n]} with the infrared and colour cameras")
        for c in x["conditions"]:
            _row(ex.add_row, f"With {c}", "Added on top of the usual look", button="Remove")
        if x["learned"]:
            _row(ex.add_row, "Learned from unlocks", f"{x['learned']} views added automatically after confident unlocks", button="Forget")
        if x["owner"]:
            _row(ex.add_row, "How close a match must be", f"Measured on {REGISTERED[n]}", button="Measure again")
        _row(ex.add_row, f"All of {n}'s face data", f"{n} uses the password until registered again" if x["owner"] else f"{n} can no longer unlock this login by face", button="Delete", style="destructive-action")
        g.add(ex); ex.set_expanded(x["owner"])
    return _shell("People", page)


# ---- Settings (policy balanced, sudo and system prompts strict: Ward's defaults)
def settings_now():
    page = Adw.PreferencesPage(); page.set_margin_top(6)
    g = _group(page, "Unsaved changes", "Changes below are applied together in a single admin prompt.")
    r = Adw.ActionRow(title="No unsaved changes")
    for label, style in (("Discard", "flat"), ("Apply", "suggested-action")):
        b = _button(label, style); b.set_sensitive(False); r.add_suffix(b)
    g.add(r)
    g = _group(page, "Security", "Presets only ever tighten the gate measured at registration.")
    _row(g.add, "Policy", polmod.describe("balanced"), "security-high-symbolic", suffix=_drop(list(polmod.LEVELS), "balanced"))
    names = ["Same as overall", "Convenience", "Balanced", "Strict", "Password only"]
    for svc, cur in (("sudo", "Strict"), ("System prompts (polkit)", "Strict"), ("Login screen", names[0]), ("Lock screen", names[0])):
        _row(g.add, svc, suffix=_drop(names, cur))
    g = _group(page, "Behaviour")
    _row(g.add, "First login uses the password", "keeps the keyring unlocking the classic way", suffix=_switch(False))
    _row(g.add, "Face unlock on text consoles", "Ctrl+Alt+F3 logins", suffix=_switch(False))
    _row(g.add, "Learn from unlocks", "add a model after a confident unlock in new conditions", suffix=_switch(True))
    _row(g.add, "Desktop notification", suffix=_drop(["After unlocks", "After every attempt", "Never"], "After unlocks"))
    g = _group(page, "Speed")
    _row(g.add, "Keep face unlock ready", "the face models stay loaded (~150 MB of memory) so an unlock starts about 1 s sooner",
         "power-profile-performance-symbolic", suffix=_switch(True))
    g = _group(page, "Keyring", "After a face login, unlock GNOME Keyring / KWallet with your password sealed by the encrypted disk or TPM.")
    # unprivileged, the app cannot tell whether the keyring is set up, so today it offers both
    _row(g.add, "Unlock the keyring by face", "keyring credential: state needs root", "dialog-password-symbolic", button="Enable")
    _row(g.add, "Stop unlocking the keyring", "removes the sealed password", button="Disable")
    return _shell("Settings", page)


def settings_now_end():
    """settings_now scrolled to the end: the keyring rows do not fit in the first screenful."""
    win = settings_now()

    def find(w):
        while w is not None:
            if isinstance(w, Gtk.ScrolledWindow):
                return w
            hit = find(w.get_first_child())
            if hit is not None:
                return hit
            w = w.get_next_sibling()
        return None

    def scroll():
        adj = find(win.get_child()).get_vadjustment(); adj.set_value(adj.get_upper())
        return False
    GLib.timeout_add(400, scroll)
    return win


def settings_a():
    """One line per place you unlock, each stating what really applies there; a save bar only when needed."""
    page = Adw.PreferencesPage(); page.set_margin_top(6)
    g = _group(page, "Where your face works", "Your password works in every one of these, always. Stricter means you will type it more often.")
    strict = "Both cameras must agree. In the dark, expect to type your password."
    _row(g.add, "Login and lock screen", "The colour camera must agree when it sees you well", "system-lock-screen-symbolic", _drop(LEVELS, "Balanced"))
    _row(g.add, "Terminal commands with sudo", strict, "utilities-terminal-symbolic", _drop(LEVELS, "Strict"))
    _row(g.add, "System prompts", strict, "dialog-password-symbolic", _drop(LEVELS, "Strict"))
    _row(g.add, "Text consoles", "Logins on Ctrl+Alt+F3. Your face is not used here.", "input-keyboard-symbolic", _drop(LEVELS, "Password only"))
    _row(g.add, "Anywhere else", "Other programs, with the same checks as login", "view-more-symbolic", _drop(LEVELS, "Balanced"))
    g = _group(page, "When you log in")
    _row(g.add, "Use the password for the first login", "It also unlocks your saved passwords (the keyring)", suffix=_switch(False))
    _row(g.add, "Unlock saved passwords after a face login", "Keeps a sealed copy of your login password on this computer", button="Manage…", style="")
    g = _group(page, "While you use it")
    _row(g.add, "Desktop notification", suffix=_drop(["After unlocks", "After every attempt", "Never"], "Never"))
    _row(g.add, "Learn from unlocks", "Adds a view after a confident unlock, except where the level is strict", suffix=_switch(True))
    _row(g.add, "Keep face unlock ready", "Starts about 1 second sooner and uses about 150 MB of memory", suffix=_switch(True))
    bar = Gtk.ActionBar()
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=12, margin_top=6, margin_bottom=6)
    t = Gtk.Label(label="1 change not saved", xalign=0); t.add_css_class("heading"); text.append(t)
    s = Gtk.Label(label="Desktop notification: never", xalign=0); s.add_css_class("caption"); text.append(s)
    bar.pack_start(text)
    save = _button("Save", "suggested-action"); save.set_margin_end(12)
    bar.pack_end(save); bar.pack_end(_button("Discard", "flat"))
    return _shell("Settings", page, bottom=bar)


def settings_b():
    """One decision first (how careful), per-place choices folded away; every change saves at once."""
    page = Adw.PreferencesPage(); page.set_margin_top(6)
    g = _group(page, "How careful should Ward be?", "Whatever you pick, your password always works.")
    first = None
    for name, sub in (("Convenience", "One camera recognising you is enough, with one check that you are really there."),
                      ("Balanced", "The colour camera must agree when it sees you well. Works in the dark with an infrared camera."),
                      ("Strict", "Both cameras must agree, with a stronger check against photos. In the dark, expect to type your password.")):
        c = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        if first is None:
            first = c
        else:
            c.set_group(first)
        c.set_active(name == "Balanced")
        c.update_property([Gtk.AccessibleProperty.LABEL], [name])
        r = _row(g.add, name, sub, prefix=c); r.set_activatable_widget(c)
    g = _group(page, "Exceptions")
    _row(g.add, "Always strict for administrator actions", "sudo and system prompts", suffix=_switch(True))
    ex = Adw.ExpanderRow(title="Choose for each place", subtitle="Text consoles are password only. Open to change any place.")
    for place, lvl in (("Login and lock screen", "Balanced"), ("Terminal commands with sudo", "Strict"),
                       ("System prompts", "Strict"), ("Text consoles", "Password only")):
        _row(ex.add_row, place, suffix=_drop(LEVELS, lvl))
    g.add(ex)
    g = _group(page, "Everyday use")
    _row(g.add, "Use the password for the first login", "It also unlocks your saved passwords (the keyring)", suffix=_switch(False))
    _row(g.add, "Unlock saved passwords after a face login", "Keeps a sealed copy of your login password on this computer", button="Manage…", style="")
    _row(g.add, "Keep face unlock ready", "Starts about 1 second sooner and uses about 150 MB of memory", suffix=_switch(True))
    _row(g.add, "Learn from unlocks", "Adds a view after a confident unlock, except where the level is strict", suffix=_switch(True))
    _row(g.add, "Desktop notification", suffix=_drop(["After unlocks", "After every attempt", "Never"], "Never"))
    over = Adw.ToastOverlay()
    toast = Adw.Toast(title="Desktop notification: never. Saved.", button_label="Undo", timeout=0)
    over.add_toast(toast)
    return _shell("Settings", page, overlay=over)
