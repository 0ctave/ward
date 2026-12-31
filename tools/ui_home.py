#!/usr/bin/env python3
"""Every state of the Overview and Reliability pages, on made-up data (for tools/ui-shot.sh).

    tools/ui-shot.sh --out X.png --build tools.ui_home:overview --theme dark --size 1040x780

The real manager window with a mock report in place of refresh(): nothing here reads the log, the
config or a camera, and no button runs a command. One builder per state, listed at the end.
"""
from __future__ import annotations

import copy
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio  # noqa: E402

from ward import attempts, health, history, reasons  # noqa: E402
from ward import app_window  # noqa: E402
from ward.app_window import App  # noqa: E402
from ward.engine import config as cfgmod  # noqa: E402

It = health.Item
_keep = []


def rows(n=50, fails=None, shift=0, only=None, extra=""):
    """`n` attempts over the last days as real log lines, read back by ward's own parser.
    `fails` = {index: reason}; `only` = one PAM service instead of a mix."""
    fails = {4: "no-match", 9: "liveness", 20: "no-face", 21: "no-match", 33: "liveness", 46: "liveness"} if fails is None else fails
    mix = ("gdm-password", "sudo", "sudo", "polkit-1", "gdm-password", "sudo", "sudo", "gdm-password", "gdm-password")
    now, out = datetime.now(), []
    for i in range(n):
        svc, dark = only or mix[i % 9], only is None and i % 9 in (7, 8)
        t = now - timedelta(minutes=7) - timedelta(hours=2.9 * (n - 1 - i) + 24 * shift)
        why = fails.get(i)
        s = f"{t:%Y-%m-%dT%H:%M:%S} user=alex result={why or 'accept'}"
        if why in (None, "liveness", "no-match"):
            s += (" ir=0.49" if why == "no-match" else " ir=0.24") + ("" if dark else " rgb=0.29")
            s += "" if why == "no-match" else " votes=cross:PASS,cnn:ABSTAIN,motion:ABSTAIN" if why else " votes=cross:PASS,cnn:PASS,motion:ABSTAIN"
        s += " who=Sam" if i % 11 == 5 and not why else ""
        out.append(attempts.parse(s + f" frames=3 t={4000 if why else 1100 + 60 * (i % 7)}ms detail='via {svc}{'; ir-only (dark)' if dark else ''}{extra}'"))
    return out


def report(rs, on=True, problems=True, enrolled=None, colour=True, photo=True, **security):
    cfg = copy.deepcopy(cfgmod.DEFAULTS); cfg["cameras"].update(ir="usb:0000:0000:02", rgb="usb:0000:0000:00"); cfg["emitter"]["unit"] = 5
    cfg["security"].update(security); cfg["liveness"]["antispoof_cnn"] = photo
    if not colour:
        cfg["cameras"]["rgb"] = ""

    def sec(key, title, *items):
        return health.Section(key, title, [i for i in items if i])
    return {
        "user": "alex", "profile": "A", "policy": "balanced", "calibrated": None, "attempts": {}, "root": False,
        "identities": ["alex"] if enrolled else [], "conditions": [], "pam": on, "rows": rs, "cfg": cfg, "daemon": {"installed": True, "active": True},
        "sections": [
            sec("cameras", "Cameras", It("ok", "Ward uses the infrared camera /dev/video2" + (" and the colour camera /dev/video0" if colour else ""))),
            sec("emitter", "Infrared light", It("ok", "Ward can switch the infrared light (unit 5, selector 2)"),
                It("warn", reasons.LIGHT_TITLE, ["emitter", "toggle-bench"], "Set up", reasons.LIGHT_DETAIL) if problems else None),
            sec("faces", "Faces", It("fail", "No face registered for alex", ["enroll"], "Register") if enrolled is False else
                It("info", "Registered faces can only be read with the admin password")),
            sec("access", "Login, sudo and keyring", It("ok", "Face unlock is on for login, sudo and admin prompts") if on else
                It("fail", "Face unlock is off", ["pam", "enable"], "Turn on"),
                It("warn", "Unlock the keyring by face", ["keyring", "enable"], "Turn on",
                   "After a face login, the keyring still asks for your password the first time an app needs it.", "keyring:off") if problems else
                It("ok", "A face login unlocks the keyring", state="keyring:on")),
        ]}


class _Mock(App):
    def refresh(self, people=False):
        pass

    def run_cmd(self, *a, **k):
        pass

    def load_people(self):
        pass


def page(key, rep, people=None, unreadable=False, narrow=False, legacy=False):
    log = Path(tempfile.mkdtemp(prefix="ward-ui-")) / "ward.log"; log.write_text("")
    os.chmod(log, 0 if unreadable else 0o600)
    cfgmod.LOG_PATH = log
    history.screens_here = lambda *_: [history.SCREENS[0]]
    if legacy:                                  # libadwaita 1.1 to 1.3: the plain shell
        app_window.adw_at_least = lambda minor: minor <= 1
    app = _Mock(); app.set_flags(Gio.ApplicationFlags.NON_UNIQUE); app.register(None); app.on_activate()
    app.people = people
    app.render(rep)
    app.stack.set_transition_duration(0)
    if key == "attempts":
        app._show_attempts()
    else:
        app.stack.set_visible_child_name(key)
    if narrow:
        app.win.set_default_size(380, 800); app.split.set_show_content(True)
    app.win.set_focus(None)
    _keep.append(app)
    return app.win


GOOD = {}
def _other(page_key):
    """Saved with dlib, then switched to ArcFace: the store cannot be used, nobody is unregistered."""
    App._adv_recognisers = lambda self: {"arcface": True, "dlib": True, "sface": False}
    return page(page_key, dict(report(rows(), enrolled=False), recogniser="arcface", saved_for="dlib_face_recognition_resnet_model_v1", root=True), people=None)


overview_other = lambda: _other("overview")                                               # noqa: E731
people_other = lambda: _other("people")                                                   # noqa: E731
overview = lambda: page("overview", report(rows()))                                       # noqa: E731
overview_first_run = lambda: page("overview", report([], on=False, enrolled=False))       # noqa: E731
overview_nobody = lambda: page("overview", report([], enrolled=False))                    # noqa: E731
overview_off = lambda: page("overview", report(rows(), on=False))                         # noqa: E731
overview_none_yet = lambda: page("overview", report([], enrolled=True))                   # noqa: E731
overview_few = lambda: page("overview", report(rows(3, {1: "no-face"}, only="gdm-password"), enrolled=True))   # noqa: E731
overview_good = lambda: page("overview", report(rows(fails=GOOD), problems=False))        # noqa: E731
overview_password_only = lambda: page("overview", report(rows(), policy_sudo="off"))      # noqa: E731
overview_unreadable = lambda: page("overview", report([], enrolled=True), unreadable=True)   # noqa: E731
overview_narrow = lambda: page("overview", report(rows()), narrow=True)                   # noqa: E731
overview_legacy = lambda: page("overview", report(rows()), legacy=True)                   # noqa: E731
reliability_narrow = lambda: page("reliability", report(rows()), narrow=True)             # noqa: E731
reliability = lambda: page("reliability", report(rows()))                                 # noqa: E731
reliability_none_yet = lambda: page("reliability", report([]))                            # noqa: E731
reliability_few = lambda: page("reliability", report(rows(3, {1: "no-face"})))            # noqa: E731
reliability_good = lambda: page("reliability", report(rows(fails=GOOD)))                  # noqa: E731
reliability_unreadable = lambda: page("reliability", report([]), unreadable=True)         # noqa: E731
reliability_bad = lambda: page("reliability", report(rows(fails={i: "camera" if i % 5 == 1 else "spoof:cnn" if i % 5 == 2 else "liveness" for i in range(0, 50, 2)})))  # noqa: E731
overview_infrared_only = lambda: page("overview", report(rows(only="gdm-password", fails={3: "no-face"}), colour=False))   # noqa: E731
overview_tests_only = lambda: page("overview", report(rows(4, GOOD, only=" "), enrolled=True))                             # noqa: E731
overview_error = lambda: page("overview", {"sections": [health.Section("error", "Error", [It("fail", "The settings file cannot be read")])], "identities": [],
                                           "conditions": [], "policy": "", "attempts": {}, "user": "alex", "profile": "-", "calibrated": None, "root": False,
                                           "rows": [], "daemon": None, "pam": True, "cfg": {"security": {}, "behaviour": {}, "recognition": {}, "liveness": {}}})   # noqa: E731
reliability_no_check = lambda: page("reliability", report(rows(only="sudo", fails={3: "liveness", 40: "liveness"}), photo=False))   # noqa: E731
reliability_off_since = lambda: page("reliability", report(rows(only="sudo"), policy_sudo="off"))                           # noqa: E731
reliability_infrared_only = lambda: page("reliability", report(rows(only="sudo", fails={i: "no-match" for i in range(50)}), colour=False))   # noqa: E731
all_attempts = lambda: page("attempts", report(rows() + rows(1, {0: "policy"}, only="sudo")))   # noqa: E731
