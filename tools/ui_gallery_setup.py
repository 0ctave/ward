#!/usr/bin/env python3
"""The setup wizard and the Advanced page in every state, for tools/ui-shot.sh (mock data only).

    tools/ui-shot.sh --out /tmp/x.png --build tools.ui_gallery_setup:wiz_prepare --size 1040x780 --hold-ms 1500

Each builder draws the shipped page code in the app's own shell. `drive` runs the whole wizard with
stand-in commands (a shell `exit N` instead of `ward …`), so no camera, no prompt, nothing written:
run it with --hold-ms 6000. It prints each page it lands on and fails if the wizard ends anywhere but on the finished page.
"""
from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ward import app_window as aw, appui  # noqa: E402
from ward.health import Item, Section  # noqa: E402
from ward.setupflow import SetupFlow  # noqa: E402

KNOWN = {"unit": 5, "selector": 2, "on": "25", "off": "0"}
ALEX = {"identity": "", "name": "Alex", "owner": True, "models": {"ir": 11, "rgb": 11}, "conditions": [], "learned": 0,
        "enrolled": "", "accepts": 0, "last_seen": ""}


def report(profile="A", known=True, ms=133, antispoof=True, pam=False, **over):
    cfg = {"cameras": {"ir": "usb:1:1:2" if profile in "AB" else "", "rgb": "usb:1:1:0" if profile in "AC" else ""},
           "recognition": {"recogniser": "dlib"}, "emitter": KNOWN if known else {},
           "liveness": {"antispoof_cnn": antispoof, "shadow_toggle_ms": ms if known else -1},
           "security": {"policy": "balanced", "policy_sudo": "strict", "policy_polkit": "strict"}}
    return {"user": "alex", "profile": profile, "embedder_ok": True, "cfg": cfg, "pam": pam, "shared_stack": True,
            "daemon": {"installed": True, "active": True}, "rows": [],
            "sections": [Section("access", "Login", [Item("info", "keyring credential: state needs root", state="keyring:unknown")])], **over}


class Page:
    """app_window.App without its application: the shipped methods on a plain object."""

    def __init__(self, rep, people=None):
        appui._load_css()
        self.report, self.people, self._groups = rep, people, {}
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
        self.win.connect("map", lambda w: w.remove_css_class("solid-csd"))
        self.win._mock = self

    def refresh(self, people=False):
        pass

    def __getattr__(self, name):
        try:
            f = aw.App.__dict__[name]
        except KeyError:
            raise AttributeError(name) from None
        return f.__get__(self) if callable(f) else f


def _wiz(rep=None, people=None, setup=lambda f: None, console=""):
    a = Page(rep or report(), people)
    a._wiz = f = SetupFlow(a.report, people); setup(f)
    a.wiz_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); a.stack.add_named(a.wiz_page, "setup")
    a.stack.set_transition_type(Gtk.StackTransitionType.NONE); a.stack.set_visible_child_name("setup")
    if console:
        a.console.write(console); a.console_btn.set_active(True)
    a._wiz_can_pop(False); a._wiz_render()
    GLib.timeout_add(300, lambda: (a._wiz_render(), False)[1])      # as in the app: drawn while the page is on screen
    if getattr(a, "split", None):
        a.split.set_show_content(True)                   # a narrow window shows one pane
    return a.win


def _fail(key, rc, out=""):
    return lambda f: f.finish(key, rc, out)


def _seq(*fs):
    return lambda f: [g(f) for g in fs]


def _stage(n):
    return lambda f: setattr(f, "stage", n)


def wiz_prepare(): return _wiz(report(known=False), setup=lambda f: (f.finish("cameras", 0), f.begin("emitter")))
def wiz_first(): return _wiz(report("-", known=False), setup=lambda f: f.begin("cameras"))
def wiz_nocamera(): return _wiz(report("-", known=False), setup=_fail("cameras", 1, "✘ no camera found"))
def wiz_camfail(): return _wiz(report("-", known=False), setup=_fail("cameras", 1, "Traceback"), console="$ ward setup --cameras-only\nTraceback: mock failure\n")
def wiz_denied(): return _wiz(report("-", known=False), setup=_fail("cameras", 126))
def wiz_emitter_failed(): return _wiz(report(known=False), [], _fail("emitter", 1, "no face in the IR view"))
def wiz_emitter_none(): return _wiz(report(known=False), [], _fail("emitter", 2))
def wiz_arcface(): return _wiz(report(embedder_ok=False), setup=_fail("cameras", 0))
def wiz_colour(): return _wiz(report("C", antispoof=False), [])
def wiz_infrared(): return _wiz(report("B"), [])
def wiz_ready_again(): return _wiz(report(pam=True))
def wiz_face_known(): return _wiz(report(), [ALEX], _stage(1))
def wiz_face_partial(): return _wiz(report(), [{**ALEX, "models": {"ir": 11}}], _stage(1))
def wiz_face_failed(): return _wiz(report(), [], _seq(_stage(1), _fail("register", 1, "cancelled — nothing changed")))
def wiz_turn_on(): return _wiz(report(), [ALEX], _stage(2))
def wiz_turn_on_busy(): return _wiz(report(), [ALEX], _seq(_stage(2), _fail("keyring", 0), lambda f: f.begin("pam")))
def wiz_keyring_wrong(): return _wiz(report(), [ALEX], _seq(_stage(2), _fail("keyring", 1, "that is not the current login password")))
def wiz_system(): return _wiz(report(shared_stack=False), [ALEX], _stage(2))
def wiz_done(): return _wiz(report(pam=True), [ALEX], _fail("pam", 0))
def wiz_done_tested(): return _wiz(report(pam=True), [ALEX], _seq(_fail("pam", 0), _fail("test", 0)))
def wiz_done_failed(): return _wiz(report(pam=True), [ALEX], _seq(_fail("pam", 0), _fail("test", 1)))
def wiz_done_testing(): return _wiz(report(pam=True), [ALEX], _seq(_fail("pam", 0), lambda f: f.begin("test")))
def wiz_done_system(): return _wiz(report(shared_stack=False), [ALEX], _seq(_stage(2), lambda f: setattr(f, "finished", True)))
def wiz_download(): return _wiz(report(embedder_ok=False), setup=lambda f: (f.finish("cameras", 0), f.begin("recogniser")))
def wiz_download_failed(): return _wiz(report(embedder_ok=False), setup=_fail("recogniser", 1, "install failed: <urlopen error timed out>"))
def wiz_face_new(): return _wiz(report(), [], _stage(1))
def wiz_face_denied(): return _wiz(report(), [], _seq(_stage(1), _fail("register", 126)))
def wiz_face_checking(): return _wiz(report(), None, _seq(_stage(1), lambda f: f.begin("people")))
def wiz_face_unknown(): return _wiz(report(), None, _seq(_stage(1), lambda f: f.got_people(1, None, "Traceback")), console="$ ward models --json\nTraceback: mock failure\n")
def wiz_face_other(): return _wiz(report(), None, _seq(_stage(1), lambda f: f.got_people(1, None, "model store was written with recogniser dlib")))
def wiz_turn_on_failed(): return _wiz(report(pam=False), [ALEX], _seq(_stage(2), _fail("pam", 0)), console="$ ward pam enable\nmock: nothing changed\n")
def wiz_turn_on_denied(): return _wiz(report(), [ALEX], _seq(_stage(2), _fail("pam", 126)))
def wiz_already_on(): return _wiz(report(pam=True), [ALEX], _stage(2))
def wiz_update(): return _wiz(report(pam=True, pam_current=False), [ALEX], _stage(2))
def wiz_no_keyring(): return _wiz(report(native=False), [ALEX], _stage(2))


def _adv(rep, *opened):
    a = Page(rep); a._adv_open = set(opened); a._adv_recognisers = lambda: {"arcface": False, "dlib": True, "sface": False}
    a._advanced(rep)
    a.stack.set_transition_type(Gtk.StackTransitionType.NONE); a.stack.set_visible_child_name("advanced")
    return a.win


def adv(): return _adv(report(), "emitter")
def adv_open(): return _adv(report(), "cameras", "recogniser", "antispoof", "lab")
def adv_colour(): return _adv(report("C", antispoof=False, daemon={"installed": True, "active": False}), "antispoof")
def adv_infrared(): return _adv(report("B", known=False, daemon={"installed": False, "active": False}), "emitter")
def adv_new(): return _adv(report("-", known=False, daemon=None))


def adv_confirm():
    """The question before the photo check goes off, alone (a modal cannot be captured with its parent)."""
    from ward.setupflow import photo_check_warning
    a = Page(report()); seen = []
    make, aw.message_dialog = aw.message_dialog, lambda *b: seen.append(make(*b)) or seen[-1]
    a.confirm("Turn off the check against photos?", photo_check_warning(report("C")), "Turn off", lambda: None)
    aw.message_dialog = make
    seen[0].set_transient_for(None); seen[0]._mock = a
    return seen[0]


def drive():
    """The wizard end to end on stand-in commands: a refused prompt, a retry, no switchable light,
    ArcFace download, a cancelled then a good registration, leaving and coming back, a wrong and a
    right keyring password, turning on, a test."""
    a = Page(report("-", known=False, embedder_ok=False))
    state = {"cfg": report("-", known=False)["cfg"], "pam": False, "cam": iter((1, 0)), "log": []}
    answers = {"setup": iter((126, 0)), "emitter": iter((2,)), "recogniser": iter((0, 0)), "models": iter((0,)),
               "keyring": iter((1, 0)), "pam": iter((0,)), "auth": iter((0,))}

    def cmd(argv):
        state["log"].append(" ".join(argv)); rc = next(answers[argv[0]])
        if argv[0] == "setup" and rc == 0:
            state["cfg"] = report("A", known=False)["cfg"]
        if argv[:2] == ["recogniser", "use"]:
            state["cfg"]["recognition"]["recogniser"] = "arcface"
        if argv[0] == "pam":
            state["pam"] = True
        out = '{"people": []}' if argv[0] == "models" else "that is not the current login password" if rc == 1 else "ok"
        return ["sh", "-c", f"echo '{out}'; sleep 0.05; exit {rc}"]
    aw.priv_cmd = cmd
    a._adv_recognisers = lambda: {"arcface": state["cfg"]["recognition"]["recogniser"] == "arcface", "dlib": False, "sface": False}
    aw.cfgmod = type("C", (), {"load": staticmethod(lambda: state["cfg"])})
    aw.pammod = type("P", (), {"status": staticmethod(lambda: {"enabled": state["pam"], "current": state["pam"], "native": state["pam"]}),
                               "native_available": staticmethod(lambda: True),
                               "has_shared_stack": staticmethod(lambda: True)})

    def camera(argv):
        state["log"].append(" ".join(argv)); then, a._cam_then = a._cam_then, None
        rc = next(state["cam"]); a.people = [ALEX] if rc == 0 else []
        GLib.timeout_add(50, lambda: (then(rc), False)[1])
    a.camera_session = camera
    a.refresh = lambda people=False: setattr(a, "report", report("A", known=False))
    a.ask_text = lambda *b, **k: b[3]("mock")
    script = iter(["prepare", "download", "next", "register", "leave", None, "keyring", "keyring", "turn_on", "test"])

    def tick():
        if a.runner.busy or a._wiz.running:
            return True
        v = a._wiz.view()
        print(f"[{v['stage']}] {v['title']}  console={a.console_btn.get_active()}  {[r[0] + ': ' + (r[3] or r[1]) for r in v['rows']]}", flush=True)
        act = next(script, "end")
        if act == "end":
            ok = a._wiz.finished and a._wiz.state("test") == "ok"
            print("commands:", *state["log"], sep="\n  "); print("drive:", "OK" if ok else "FAILED", flush=True)
            if not ok:
                sys.exit(1)
            return False
        print("   ->", act or "open setup again", flush=True)
        a.start_setup_wizard() if act is None else a._wiz_act(act)
        return True
    a.start_setup_wizard(); GLib.timeout_add(120, tick)
    return a.win


def wiz_still():
    """wiz_prepare with animations off (reduce motion)."""
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    return wiz_prepare()


def wiz_legacy():
    """The shell for libadwaita older than 1.4."""
    aw.adw_at_least = lambda minor: False
    return wiz_emitter_failed()


def adv_legacy():
    aw.adw_at_least = lambda minor: False
    return adv()
