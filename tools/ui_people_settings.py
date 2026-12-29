#!/usr/bin/env python3
"""The manager's real People and Settings pages in every state, for tools/ui-shot.sh. Mock data only:
the window's refresh, commands and store reads are replaced, so nothing touches this computer.

    tools/ui-shot.sh --out /tmp/x.png --build tools.ui_people_settings:people --size 1040x1000

The same pages are clicked through by tests/test_app_pages.py.
"""
from __future__ import annotations

import copy

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from ward import health  # noqa: E402
from ward.app_window import App  # noqa: E402
from ward.engine import config as cfgmod  # noqa: E402

ALEX = {"identity": "", "name": "Alex", "owner": True, "models": {"ir": 8, "rgb": 8}, "learned": 5, "conditions": ["glasses"],
        "enrolled": "2026-11-12", "accepts": 41, "last_seen": ""}
SAM = {"identity": "Sam", "name": "Sam", "owner": False, "models": {"ir": 8, "rgb": 7}, "learned": 0, "conditions": [],
       "enrolled": "2026-12-02", "accepts": 3, "last_seen": ""}


def _rows():
    now = GLib.DateTime.new_now_local()

    def row(days, hour, who=""):
        return {"time": now.add_days(-days).format("%Y-%m-%dT") + hour, "accepted": True, "reason": "accept", "result": "accept",
                "who": who, "user": "Alex", "ms": 700, "votes": [], "service": "sudo", "dark": False}
    return [row(20, "10:02:00")] * 40 + [row(2, "19:12:40", "Sam")] * 3 + [row(0, "00:01:07")]


def _report(cams=("ir", "rgb"), keyring=("info", "keyring credential: state needs root"), daemon=True, **security):
    cfg = copy.deepcopy(cfgmod.DEFAULTS)
    for c in cams:
        cfg["cameras"][c] = f"usb:0000:0000:{c}"
    cfg["security"].update(security)
    return {"user": "Alex", "profile": "A", "policy": "balanced", "calibrated": None, "attempts": {}, "root": False, "identities": [],
            "conditions": [], "pam": True, "rows": _rows(), "cfg": cfg, "daemon": {"installed": daemon, "active": daemon},
            "sections": [health.Section("access", "Login, sudo, keyring", [health.Item(*keyring[:2], state="keyring:" + (keyring[2] if keyring[2:] else "unknown"))])]}


class _Mock(App):
    rep = None

    def refresh(self, people=False):
        if self.rep is not None:
            self.render(self.rep)

    def load_people(self):
        pass


_keep = []


def _open(key, rep, people=None, who=None):
    app = _Mock(); app.set_flags(Gio.ApplicationFlags.NON_UNIQUE); app.register(None)
    app.people, app.calibrated, app._who = people, "2026-11-12", who
    app.on_activate()
    app.report = rep; app.rep = rep
    getattr(app, f"_{key}")(rep)
    app.stack.set_transition_duration(0); app.stack.set_visible_child_name(key)
    app.win.set_focus(None)
    if getattr(app, "split", None):
        GLib.timeout_add(300, lambda: app.split.set_show_content(True))      # a narrow window shows the page, not the sidebar
    _keep.append(app)
    return app


def people():
    return _open("people", _report(), [ALEX, SAM]).win


def people_sam():
    return _open("people", _report(), [ALEX, SAM], "Sam").win


def people_one():
    return _open("people", _report(), [dict(ALEX, learned=0, conditions=[])]).win


def people_many():
    more = [dict(SAM, identity=n, name=n) for n in ("Sam 2", "Sam with a much longer name 123")]
    return _open("people", _report(), [ALEX, SAM, *more]).win


def people_locked():
    return _open("people", _report()).win


def people_empty():
    return _open("people", _report(), []).win


def people_no_owner():
    return _open("people", _report(), [SAM]).win


def _dialog(open_it):
    """The dialog `open_it(app)` presents, instead of the window behind it."""
    app = _open("people", _report(), [ALEX, SAM])
    before = set(Gtk.Window.list_toplevels()); open_it(app)
    d = next(w for w in Gtk.Window.list_toplevels() if w not in before)
    return d


def add_look():
    return _dialog(lambda app: app.ask_condition("Alex", print, ["glasses"]))


def add_look_other():
    def go(app):
        app.ask_condition("Alex", print)
        d = Gtk.Window.list_toplevels()

        def find(w):
            while w is not None:
                if isinstance(w, Gtk.CheckButton) and w.get_label() == "Something else":
                    return w
                hit = find(w.get_first_child())
                if hit is not None:
                    return hit
                w = w.get_next_sibling()
        GLib.timeout_add(300, lambda: next(b for b in map(find, d) if b).set_active(True))
    return _dialog(go)


def lower_admin():
    return _dialog(lambda app: (app._settings(app.report), app._settings_pick({k: "" for k in ("security.policy_sudo", "security.policy_polkit")})))


def settings():
    app = _open("settings", _report()); app._settings_say("Desktop notification: never. Saved.", ("Undo", "win.settings-undo"))
    return app.win


def settings_open():
    app = _open("settings", _report(policy_sudo="balanced", policy_login="strict")); app._set_w["places"].set_expanded(True)
    return app.win


def settings_ir_only():
    return _open("settings", _report(cams=("ir",), keyring=("ok", "a face login unlocks the keyring", "on"), daemon=False)).win


def settings_off():
    return _open("settings", _report(policy="off", policy_sudo="", policy_polkit="")).win


def settings_unreadable():
    return _open("settings", dict(_report(), cfg={"security": {}, "behaviour": {}, "recognition": {}})).win


def settings_waiting():
    """A change made while another command holds the runner: it says so until it is saved."""
    app = _open("settings", _report())

    class Busy:
        busy = True
    app.runner = Busy(); app._set_w["strict"].set_active(True)
    return app.win


def settings_failed():
    app = _open("settings", _report())
    app._settings_say("That did not work. The page shows what is set now.", ("Details", "win.settings-details"))
    return app.win


def settings_colour_only():
    return _open("settings", _report(cams=("rgb",))).win


def keyring_manage():
    return _dialog(lambda app: (app._settings(app.report), app._keyring_manage()))


def lower_from_off():
    return _dialog(lambda app: (app._settings(_report(policy_sudo="off")), app._settings_pick({"security.policy_sudo": "balanced"})))


def people_learned_only():
    return _open("people", _report(), [ALEX, dict(SAM, models={}, learned=2, enrolled="")], "Sam").win
