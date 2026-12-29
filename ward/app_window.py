"""The ward manager's GTK 4 / libadwaita window classes (see ward/app.py for the design).

Imported only by `app.main()` after it has prepared the environment (the invoking user's
Wayland socket, GSK_RENDERER, GTK_A11Y for root), because importing this module imports GTK.
ward/app.py itself stays GTK-free so tests can import its helpers anywhere.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from types import SimpleNamespace

import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import __version__, appdata, appui, attempts as att, health  # noqa: E402,F401
from .app import (  # noqa: E402,F401
    CAMERA_CMDS, CONDITIONS, ENROL, PROFILE_TEXT, child_env, describe_stats, setup_steps, ward_cmd, priv_cmd, strip_ansi,
)
from .engine import config as cfgmod, pam as pammod, policy as polmod  # noqa: E402,F401
from . import appsettings as sets, peopleview as pv  # noqa: E402

ROOT = os.geteuid() == 0


def adw_at_least(minor: int) -> bool:
    return Adw.get_major_version() > 1 or Adw.get_minor_version() >= minor

# Adw.ResponseAppearance exists only from libadwaita 1.2; the < 1.2 _Dialog takes plain strings.


RA = Adw.ResponseAppearance if hasattr(Adw, "ResponseAppearance") else SimpleNamespace(
    DEFAULT="default", SUGGESTED="suggested", DESTRUCTIVE="destructive")


class _Dialog(Gtk.Window):
    """Adw.MessageDialog's interface for libadwaita < 1.2 (heading, body, extra child, responses)."""

    def __init__(self, parent, heading, body):
        super().__init__(transient_for=parent, modal=True, title=heading, resizable=False)
        self._handlers = []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side_ in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side_}")(18)
        h = Gtk.Label(label=heading, xalign=0); h.add_css_class("title-3"); box.append(h)
        box.append(Gtk.Label(label=body, xalign=0, wrap=True))
        self._extra = Gtk.Box(); box.append(self._extra)
        self._buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END); box.append(self._buttons)
        self.set_child(box)

    def set_extra_child(self, w):
        self._extra.append(w)

    def add_response(self, rid, label):
        b = Gtk.Button(label=label); b.connect("clicked", lambda *_: self._respond(rid)); self._buttons.append(b)
        b._rid = rid

    def set_response_appearance(self, rid, appearance):
        c = self._buttons.get_first_child()
        while c is not None:
            if c._rid == rid:
                c.add_css_class("destructive-action" if appearance == RA.DESTRUCTIVE else "suggested-action")
            c = c.get_next_sibling()

    def set_default_response(self, rid):
        pass

    def set_close_response(self, rid):
        pass

    def set_response_enabled(self, rid, on):
        c = self._buttons.get_first_child()
        while c is not None:
            if c._rid == rid:
                c.set_sensitive(on)
            c = c.get_next_sibling()

    def connect(self, sig, cb, *a):
        if sig == "response":
            self._handlers.append(cb); return 0
        return super().connect(sig, cb, *a)

    def _respond(self, rid):
        for cb in self._handlers:
            cb(self, rid)
        self.close()


def message_dialog(parent, heading, body):
    if adw_at_least(2):
        return Adw.MessageDialog(transient_for=parent, heading=heading, body=body)
    return _Dialog(parent, heading, body)


class Console(Gtk.Box):
    """Where the commands' output goes."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        head = Gtk.Box(spacing=8)
        self.title = Gtk.Label(xalign=0, label="Console"); self.title.add_css_class("fu-eyebrow"); head.append(self.title)
        self.state = appui._pill("idle"); head.append(self.state)
        sp = Gtk.Box(); sp.set_hexpand(True); head.append(sp)
        clear = Gtk.Button(label="Clear"); clear.add_css_class("flat"); clear.connect("clicked", lambda *_: self.buf.set_text("")); head.append(clear)
        self.append(head)
        self.view = Gtk.TextView(); self.view.set_editable(False); self.view.set_monospace(True); self.view.set_cursor_visible(False)
        self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR); self.buf = self.view.get_buffer()
        sc = Gtk.ScrolledWindow(); sc.set_child(self.view); sc.set_min_content_height(170); sc.set_vexpand(True)
        sc.add_css_class("fu-surface"); self.append(sc)

    def write(self, text: str) -> None:
        end = self.buf.get_end_iter(); self.buf.insert(end, text)
        self.view.scroll_to_mark(self.buf.get_insert(), 0.0, True, 0.0, 1.0)


class Runner:
    """Runs one `ward …` command at a time; streams output to the console; callback at the end.
    `capture=True` collects the output for the caller instead (JSON reads)."""

    def __init__(self, console: Console, on_start=None):
        self.console = console; self.proc = None; self.on_start = on_start

    @property
    def busy(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def run(self, argv, privileged=True, stdin_text=None, on_done=None, capture=False) -> bool:
        if self.busy:
            self.console.write("… a command is still running\n"); return False
        cmd = priv_cmd(argv) if privileged else ward_cmd(argv)
        self.console.write(f"$ {'🔑 ' if privileged and not ROOT else ''}ward {' '.join(argv)}\n")
        appui._set_pill(self.console.state, "running", "accent")
        if self.on_start and not capture:
            self.on_start()
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT if not capture else subprocess.PIPE,
                                         text=True, env=child_env(), bufsize=1)
        except OSError as e:
            self.console.write(f"cannot start: {e}\n"); appui._set_pill(self.console.state, "error", "bad"); return False
        if stdin_text is not None:
            try:
                self.proc.stdin.write(stdin_text + "\n"); self.proc.stdin.close()
            except OSError:
                pass

        def reader(proc=self.proc):
            out = []
            for line in proc.stdout:
                if capture:
                    out.append(line)
                else:
                    GLib.idle_add(self.console.write, strip_ansi(line))
            err = proc.stderr.read() if capture else ""
            rc = proc.wait()

            def finish():
                if rc in (126, 127) and privileged and not ROOT:
                    self.console.write("administrator authorisation was cancelled or refused\n")
                elif capture and rc != 0:
                    self.console.write(strip_ansi("".join(out) + err))
                appui._set_pill(self.console.state, "done" if rc == 0 else f"exit {rc}", "ok" if rc == 0 else "warn")
                if on_done:
                    on_done(rc, "".join(out)) if capture else on_done(rc)
                return False
            GLib.idle_add(finish)
        threading.Thread(target=reader, daemon=True).start()
        return True


def level_icon(level: str) -> str:
    return {"ok": "emblem-ok-symbolic", "warn": "dialog-warning-symbolic", "fail": "dialog-error-symbolic"}.get(level, "dialog-information-symbolic")


VERDICT = {"good": ("Reliable", "ok"), "fair": ("Sometimes fails", "warn"), "poor": ("Unreliable", "bad"), "unknown": ("Not enough data", "")}


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="org.ward.App")
        self.connect("activate", self.on_activate)
        self.report = None
        self.people = None                 # None = not loaded (needs admin), else appdata.people() records
        self._groups = {}

    # ---- window
    PAGES = (("overview", "Overview", "go-home-symbolic"), ("people", "People", "system-users-symbolic"),
             ("reliability", "Reliability", "emblem-ok-symbolic"), ("settings", "Settings", "emblem-system-symbolic"),
             ("advanced", "Advanced", "applications-engineering-symbolic"))

    def on_activate(self, *_):
        appui._load_css()
        self.win = Adw.ApplicationWindow(application=self, title="ward")
        self.win.set_default_size(1040, 780)
        self.console = Console()
        self.runner = Runner(self.console, on_start=lambda: self.console_btn.set_active(True))

        # The page stack is the single source of truth for which page is shown; the sidebar and the
        # content-header title are views onto it (they follow notify::visible-child-name), so every
        # stack.set_visible_child_name(...) elsewhere — and the camera/setup pages added later — keep
        # working unchanged.
        self.stack = Gtk.Stack(); self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(200)   # tuned, consistent page crossfades
        self._titles = {}
        self.pages = {}
        for key, title, _icon in self.PAGES:
            page = Adw.PreferencesPage(); page.set_margin_top(6)
            self.pages[key] = page; self._titles[key] = title
            self.stack.add_titled(page, key, title)

        # header buttons shared by both shells
        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic"); self.refresh_btn.set_tooltip_text("Refresh")
        self.refresh_btn.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh status"])
        self.refresh_btn.connect("clicked", lambda *_: self.refresh(people=self.people is not None))
        self.console_btn = Gtk.ToggleButton(icon_name="utilities-terminal-symbolic")
        self.console_btn.set_tooltip_text("Show the command output")
        self.console_btn.update_property([Gtk.AccessibleProperty.LABEL], ["Show the command output"])

        # the content body: the page stack over a slide-up console revealer
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); body.set_vexpand(True)
        scroller = Gtk.ScrolledWindow(); scroller.set_child(self.stack); scroller.set_vexpand(True)
        body.append(scroller)
        rev = Gtk.Revealer(); rev.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.console.set_margin_start(18); self.console.set_margin_end(18); self.console.set_margin_bottom(12)
        rev.set_child(self.console); rev.set_vexpand(False)       # the console's vexpand must not steal the page's height
        self.console_btn.bind_property("active", rev, "reveal-child", 0)
        body.append(rev)

        # Adaptive libadwaita shell (NavigationSplitView + ToolbarView + a collapse breakpoint) needs
        # libadwaita 1.4; the distro matrix still includes libadwaita 1.1/1.2 (Ubuntu 22.04, Debian 12),
        # where those widgets do not exist — fall back to the plain Stack + StackSidebar there so the
        # app never fails to start.
        root = self._adaptive_shell(body) if adw_at_least(4) else self._legacy_shell(body)
        self.toast = Adw.ToastOverlay(); self.toast.set_child(root)
        self.win.set_content(self.toast)
        # the title / sidebar / nav-lock all follow the stack, whoever switched it
        self.stack.connect("notify::visible-child-name", self._on_page_changed)
        self.win.present()
        self.refresh(people=ROOT)

    def _adaptive_shell(self, body):
        split = self.split = Adw.NavigationSplitView()
        split.set_min_sidebar_width(200); split.set_max_sidebar_width(260)
        # sidebar: a navigation list of the top-level pages
        self.side = Gtk.ListBox(); self.side.add_css_class("navigation-sidebar")
        self.side.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._side_rows = {}
        for key, title, icon in self.PAGES:
            rowbox = Gtk.Box(spacing=12)
            for s in ("top", "bottom"):
                getattr(rowbox, f"set_margin_{s}")(10)
            rowbox.append(Gtk.Image.new_from_icon_name(icon))
            rowbox.append(Gtk.Label(label=title, xalign=0))
            row = Gtk.ListBoxRow(); row.set_child(rowbox); row._key = key
            self.side.append(row); self._side_rows[key] = row
        self.side.connect("row-activated", lambda _lb, row: self.stack.set_visible_child_name(row._key))
        side_tv = Adw.ToolbarView()
        side_head = Adw.HeaderBar()
        side_head.set_title_widget(Adw.WindowTitle(title="Ward", subtitle=f"v{__version__}"))
        side_tv.add_top_bar(side_head)
        side_sc = Gtk.ScrolledWindow(); side_sc.set_child(self.side); side_sc.set_vexpand(True)
        side_tv.set_content(side_sc)
        split.set_sidebar(Adw.NavigationPage(title="Ward", child=side_tv))
        # content: a toolbar view whose header shows the active page's title + the window actions
        content_tv = Adw.ToolbarView()
        content_head = Adw.HeaderBar()                 # auto-shows the NavigationPage title
        content_head.pack_end(self.refresh_btn); content_head.pack_end(self.console_btn)
        content_tv.add_top_bar(content_head)
        content_tv.set_content(body)
        self._content_page = Adw.NavigationPage(title="Overview", child=content_tv)
        split.set_content(self._content_page)
        # collapse to a single pane on a narrow window
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.new_length(
            Adw.BreakpointConditionLengthType.MAX_WIDTH, 550, Adw.LengthUnit.PX))
        bp.add_setter(split, "collapsed", True)
        self.win.add_breakpoint(bp)
        self.side.select_row(self._side_rows["overview"])
        return split

    def _legacy_shell(self, body):
        # libadwaita < 1.4: the pre-adaptive HeaderBar + StackSidebar layout (no per-page title,
        # no collapse — but it starts on Ubuntu 22.04 / Debian 12).
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Ward", subtitle=f"face unlock · v{__version__}"))
        header.pack_end(self.refresh_btn); header.pack_end(self.console_btn)
        root.append(header)
        self.side = Gtk.StackSidebar(); self.side.set_stack(self.stack); self.side.set_size_request(180, -1)
        split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL); split.set_vexpand(True)
        split.append(self.side)
        body.set_hexpand(True)
        split.append(body)
        root.append(split)
        return root

    def _on_page_changed(self, *_):
        """Keep the content-header title, the sidebar selection and the nav-lock in step with the
        stack, whoever switched it (a sidebar click, a 'Manage' button, the wizard, the camera flow)."""
        name = self.stack.get_visible_child_name()
        # the camera session and the setup wizard are full-window flows: lock the sidebar and Refresh
        # so a stray click can't abandon them mid-way (the research's wizard-self-containment fix).
        taken_over = name in ("camera", "setup")
        self.side.set_sensitive(not taken_over)
        self.refresh_btn.set_sensitive(not taken_over)
        if not getattr(self, "split", None):           # legacy shell: no per-page title / collapse
            return
        title = self._titles.get(name) or {"setup": "Set up Ward"}.get(name) \
            or (self.cam_title.get_label() if name == "camera" and getattr(self, "cam_title", None) else "Ward")
        self._content_page.set_title(title or "Ward")
        row = self._side_rows.get(name)
        if row is not None and self.side.get_selected_row() is not row:
            self.side.select_row(row)
        if self.split.get_collapsed():                 # on narrow screens, bring the content pane forward
            self.split.set_show_content(True)

    # ---- data
    def refresh(self, people=False):
        """Re-read status and log (unprivileged); with people=True also the face store."""
        def work():
            began = time.monotonic()                     # reads can end out of order: see appsettings.Changes.report
            try:
                rep = health.collect(probe_cameras=False)
            except Exception as e:
                rep = {"sections": [health.Section("error", "Error", [health.Item("fail", str(e))])], "identities": [], "conditions": [],
                       "policy": "", "attempts": {}, "user": appdata.invoking_user(), "profile": "-", "calibrated": None, "root": ROOT}
            try:
                rep["rows"] = att.read(cfgmod.LOG_PATH, 500)
            except Exception:
                rep["rows"] = []
            try:
                from .cli import daemon_state
                rep["daemon"] = daemon_state()           # systemctl calls: off the GTK thread
            except Exception:
                rep["daemon"] = None
            try:
                rep["cfg"] = cfgmod.load()
            except Exception:
                rep["cfg"] = {"security": {}, "behaviour": {}, "recognition": {}}
            try:
                rep["pam"] = bool(pammod.status()["enabled"])
            except Exception:
                rep["pam"] = False
            rep["began"] = began
            GLib.idle_add(self.render, rep)
        threading.Thread(target=work, daemon=True).start()
        if people:
            self.load_people()

    def load_people(self):
        def done(rc, out):
            try:
                data = json.loads(out.strip().splitlines()[-1]) if rc == 0 else None
            except (ValueError, IndexError):
                data = None
            if not (isinstance(data, dict) and isinstance(data.get("people"), list)):
                data = None                        # an unexpected reply reads like no reply
            if data is not None:
                self.people = data["people"]; self.calibrated = data.get("calibrated", "")
            elif self.people is None and rc == 1:
                self.people = []                   # no store yet / store unreadable: show the empty state
            if self.report:
                self.render(self.report)
        self.runner.run(["models", "--json"], capture=True, on_done=done)

    # ---- widgets
    def _clear(self, page):
        for g in self._groups.get(page, []):
            page.remove(g)
        self._groups[page] = []

    def _group(self, page, title, desc=""):
        g = Adw.PreferencesGroup(title=GLib.markup_escape_text(title), description=GLib.markup_escape_text(desc))
        page.add(g); self._groups.setdefault(page, []).append(g); return g

    def _button(self, label, on_click, style="suggested-action", about=""):
        b = Gtk.Button(label=label); b.set_valign(Gtk.Align.CENTER)
        if about:
            b.update_property([Gtk.AccessibleProperty.LABEL], [f"{label}: {about}"])
        if style:
            b.add_css_class(style)
        b.connect("clicked", lambda *_: on_click())
        return b

    def _row(self, group, title, subtitle="", icon=None, button=None, on_click=None, suffix=None, style="flat"):
        r = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
        r.set_subtitle_lines(3) if hasattr(r, "set_subtitle_lines") else None
        if icon:
            r.add_prefix(Gtk.Image.new_from_icon_name(icon))
        if suffix is not None:
            r.add_suffix(suffix)
            # a bare DropDown/Switch suffix carries no accessible name of its own; label it from the row
            # title so a screen reader announces "Policy" rather than an anonymous control.
            try:
                if title and hasattr(suffix, "update_property"):
                    suffix.update_property([Gtk.AccessibleProperty.LABEL], [title])
            except Exception:
                pass
        if button and on_click:
            b = self._button(button, on_click, style, about=title)
            r.add_suffix(b); r.set_activatable_widget(b)
        group.add(r); return r

    def run_cmd(self, argv, stdin_text=None, privileged=True, people=False, then_refresh=True):
        if argv and argv[0] in CAMERA_CMDS and "--text" not in argv:
            return self.camera_session(argv)
        # refresh people only when the action actually changed the store (people=True), not just because
        # the People page is open — an ordinary settings change shouldn't drag a (privileged) `models --json`
        # store re-read along with it.
        self.runner.run(argv, privileged, stdin_text,
                        on_done=(lambda rc: self.refresh(people=people)) if then_refresh else None)

    def run_fix(self, fix):
        """Overview 'To fix' buttons. A few health fixes are not a plain argv to shell: they need a
        config follow-up, a password dialog, or the in-app wizard. Routing them here keeps the one-click
        fix from half-fixing (download a model but never select it), dead-ending (ask for a password it
        can't read on stdin), or spawning the interactive terminal setup inside a console pane."""
        if fix[:2] == ["recogniser", "install"]:
            # the model download alone leaves config on the missing recogniser (unlock still broken while
            # the page reports "ready"): install, THEN switch the config to arcface so the embedder is live.
            self.runner.run(["recogniser", "install", "-y"], True, None,
                            on_done=lambda rc: (self.run_cmd(["recogniser", "use", "arcface"], people=True)
                                                if rc == 0 else self.refresh()))
            return
        if fix[:2] == ["keyring", "enable"]:
            return self.keyring_enable()        # opens the login-password dialog and feeds it on stdin
        if fix and fix[0] == "setup":
            return self.start_setup_wizard()     # the guided in-app wizard, not interactive `ward setup`
        self.run_cmd(fix, people=True)

    # ---- camera sessions (registration, calibration) inside this window
    def _camera_page(self):
        if getattr(self, "cam", None) is None:
            cw = appui.CalibrateWindow("ward", 640, 360)
            cw.root.remove(cw.body)
            cw.push_key = self._send_key                  # its buttons drive the privileged process
            cw.preview.accent = appui._rgba(self.win)
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            page.set_halign(Gtk.Align.CENTER)
            self.cam_title = Gtk.Label(xalign=0.5); self.cam_title.add_css_class("title-2"); self.cam_title.set_margin_top(12)
            page.append(self.cam_title); page.append(cw.body)
            self.stack.add_named(page, "camera")
            self.cam = cw
        return self.cam

    def _go(self, name, ttype=Gtk.StackTransitionType.CROSSFADE):
        """Switch page with a directional transition (restored to the default crossfade after): drilling
        into the camera slides left, going back slides right — so navigation has a sense of place."""
        self.stack.set_transition_type(ttype)
        self.stack.set_visible_child_name(name)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

    def _coach_fade_in(self):
        """A soft opacity ramp so the coach settles in instead of appearing hard (reduce-motion safe:
        Adw.TimedAnimation snaps to the end value when gtk-enable-animations is off)."""
        try:
            self.cam.coach.set_opacity(0.0)
            tgt = Adw.PropertyAnimationTarget.new(self.cam.coach, "opacity")
            anim = Adw.TimedAnimation.new(self.cam.coach, 0.0, 1.0, 260, tgt)
            anim.set_easing(Adw.Easing.EASE_OUT_CUBIC)
            self.cam._fade = anim          # keep a ref so it isn't GC'd mid-animation
            anim.play()
        except Exception:
            self.cam.coach.set_opacity(1.0)

    def camera_session(self, argv):
        """Run `ward enroll|calibrate --stream-ui` with administrator rights and draw its
        window here: snapshots arrive on stdout, the buttons go back as key lines on stdin,
        messages land in the console. One application, start to finish."""
        if self.runner.busy or getattr(self, "cam_proc", None) is not None:
            self.console.write("… a command is still running\n"); return
        from . import display as dispmod
        cw = self._camera_page()
        who = next((argv[i + 1] for i, a in enumerate(argv) if a == "--identity" and i + 1 < len(argv)), "")
        cond = next((argv[i + 1] for i, a in enumerate(argv) if a == "--add" and i + 1 < len(argv)), "")
        self.cam_title.set_label("Calibrate" if argv[0] == "calibrate" else
                                 (f"Add “{cond}”" if cond else "Register") + (f" · {who}" if who else ""))
        cw._phase = None; cw._pending = False
        cw._apply({"phase": "intro", "manual_start": False, "intro_text": "Approve the administrator prompt to start the camera"})
        appui._set_pill(cw.pill_over, "Waiting for you to approve…", "")
        self._back_page = self.stack.get_visible_child_name() or "people"
        self._go("camera", Gtk.StackTransitionType.SLIDE_LEFT)   # drill-in slides left (also locks the nav)
        self._coach_fade_in()                                    # the shield settles in, not a hard pop
        self.console.write(f"$ {'🔑 ' if not ROOT else ''}ward {' '.join(argv)}\n")
        appui._set_pill(self.console.state, "running", "accent")
        try:
            proc = subprocess.Popen(priv_cmd(argv + ["--stream-ui"]), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, env=child_env(), bufsize=1)
        except OSError as e:
            self.console.write(f"cannot start: {e}\n"); self._camera_done(1, False); return
        self.cam_proc = proc
        state = {"seen": False, "pending": False}

        def apply(snap):
            state["pending"] = False
            cw._apply(snap)
            return False

        rec = os.environ.get("WARD_UI_RECORD")           # diagnostic: tee the raw snapshot stream to disk
        rec_f = None
        if rec:
            try:
                os.makedirs(rec, exist_ok=True)
                rec_f = open(os.path.join(rec, "stream.jsonl"), "w")
            except OSError:
                rec_f = None

        def read_out():
            for line in proc.stdout:
                if rec_f is not None:
                    try:
                        rec_f.write(line if line.endswith("\n") else line + "\n"); rec_f.flush()
                    except (OSError, ValueError):
                        pass
                snap = dispmod.decode_snapshot(line)
                if not snap or snap.get("phase") == "closed":
                    continue
                state["seen"] = True
                if not state["pending"] or snap.get("phase") == "done":
                    state["pending"] = True
                    GLib.idle_add(apply, snap, priority=GLib.PRIORITY_HIGH_IDLE)

        def read_err():
            for line in proc.stderr:
                GLib.idle_add(self.console.write, strip_ansi(line))
            rc = proc.wait()
            GLib.idle_add(self._camera_done, rc, state["seen"])
        threading.Thread(target=read_out, daemon=True).start()
        threading.Thread(target=read_err, daemon=True).start()

    def _send_key(self, k):
        proc = getattr(self, "cam_proc", None)
        if proc is None:
            if k in ("esc", "enter"):
                self._go(getattr(self, "_back_page", "people"), Gtk.StackTransitionType.SLIDE_RIGHT)
            return
        try:
            proc.stdin.write(k + "\n"); proc.stdin.flush()
        except (BrokenPipeError, OSError):
            proc.terminate()

    def _toast(self, text):
        """A transient banner over the whole window (survives page changes)."""
        try:
            self.toast.add_toast(Adw.Toast(title=text))
        except Exception:
            pass

    def _camera_done(self, rc, seen):
        self.cam_proc = None
        # nav-lock is released by _on_page_changed when we switch back below; on the failed path that
        # keeps the camera card up, it stays locked (correct — the flow is still on screen).
        if rc in (126, 127) and not ROOT:
            self.console.write("administrator authorisation was cancelled or refused\n")
            self._toast("Administrator authorisation was cancelled")
            self.console_btn.set_active(True)          # otherwise a polkit cancel left no visible trace
        appui._set_pill(self.console.state, "done" if rc == 0 else f"exit {rc}", "ok" if rc == 0 else "warn")
        then = getattr(self, "_cam_then", None)
        if then is not None:                      # a wizard step drove the camera: go back to it and report
            self._cam_then = None
            self._go(getattr(self, "_back_page", "setup"), Gtk.StackTransitionType.SLIDE_RIGHT)
            self.refresh(people=True)
            then(rc)
            return False
        if rc == 0 or not seen:
            self._go(getattr(self, "_back_page", "people"), Gtk.StackTransitionType.SLIDE_RIGHT)
        else:                                     # it failed with the window up: keep the card, offer the way back
            self.console_btn.set_active(True)
            self.cam.btn_next.set_label("Back"); self.cam.btn_cancel.set_visible(False)
        self.refresh(people=True)
        return False

    # ---- in-app setup wizard -------------------------------------------------
    def start_setup_wizard(self):
        if getattr(self, "cam_proc", None) is not None or self.runner.busy:
            self.console.write("… finish the current action first\n"); return
        steps = setup_steps(self.report)
        status = {s["key"]: "ok" for s in steps if s.get("satisfied")}   # already-on steps start satisfied
        self._wiz = {"steps": steps, "i": 0, "status": status}
        if getattr(self, "wiz_page", None) is None:
            self.wiz_page = Adw.PreferencesPage()
            self.stack.add_named(self.wiz_page, "setup")
            self._groups[self.wiz_page] = []
        self.stack.set_visible_child_name("setup")
        self._wiz_render()

    def _wiz_render(self):
        w = self._wiz
        p = self.wiz_page; self._clear(p)
        n, i = len(w["steps"]), w["i"]
        if i >= n:
            g = self._group(p, "Face unlock is set up", "You can change any of this later from the other pages.")
            self._row(g, "Test unlock", "run one attempt exactly like sudo would", "camera-web-symbolic",
                      "Test", self.test_unlock, style="suggested-action")
            self._row(g, "Done", "back to the overview", "emblem-ok-symbolic", "Finish",
                      lambda: (self.stack.set_visible_child_name("overview"), self.refresh(people=True)), style="flat")
            return
        step = w["steps"][i]
        status = w["status"].get(step["key"], "")
        g = self._group(p, f"Set up Ward — step {i + 1} of {n}", "Each step is reversible; your password always works.")
        icon = {"ok": "emblem-ok-symbolic", "failed": "dialog-error-symbolic",
                "skipped": "action-unavailable-symbolic"}.get(status, "")
        row = Adw.ActionRow(title=GLib.markup_escape_text(step["title"]),
                            subtitle=GLib.markup_escape_text(step["desc"]))
        row.set_subtitle_lines(4) if hasattr(row, "set_subtitle_lines") else None
        if icon:
            row.add_prefix(Gtk.Image.new_from_icon_name(icon))
        if status == "running":
            sp = Gtk.Spinner(); sp.start(); sp.set_valign(Gtk.Align.CENTER); row.add_suffix(sp)
        g.add(row)
        nav = self._group(p, "")
        done = status in ("ok", "skipped")
        last = i == n - 1
        if status != "running":
            if not done:
                nav.add(self._nav_row(step["run_label"], self._wiz_run, "suggested-action"))
                if step.get("optional"):
                    nav.add(self._nav_row("Skip this step", lambda: self._wiz_skip(), "flat"))
            else:
                nav.add(self._nav_row("Finish" if last else "Next step",
                                      lambda: self._wiz_advance(), "suggested-action"))
            if i > 0:
                nav.add(self._nav_row("Back", lambda: self._wiz_back(), "flat"))
            nav.add(self._nav_row("Leave setup", lambda: (self.stack.set_visible_child_name("overview"), self.refresh()), "flat"))

    def _nav_row(self, label, cb, style):
        r = Adw.ActionRow(); r.add_suffix(self._button(label, cb, style)); r.set_activatable(False); return r

    def _wiz_set(self, key, status):
        self._wiz["status"][key] = status
        self._wiz_render()

    def _wiz_run(self):
        step = self._wiz["steps"][self._wiz["i"]]
        key = step["key"]
        if step.get("keyring"):
            # ask for the password BEFORE marking running, so a cancelled dialog leaves the step idle
            def enable(pw):
                self._wiz_set(key, "running")
                self.runner.run(["keyring", "enable", "--password-stdin"], True, pw,
                                on_done=lambda rc: self._wiz_set(key, "ok" if rc == 0 else "failed"))
            self.ask_text("Unlock the keyring by face",
                          "Your login password is verified and stored sealed; it is released only after a face accept.",
                          "", enable, password=True)
            return
        self._wiz_set(key, "running")
        if step.get("camera"):
            self._cam_then = lambda rc: self._wiz_set(key, "ok" if rc == 0 else "failed")
            self._back_page = "setup"
            self.camera_session(step["camera"])
        else:
            def after(rc, then=step.get("then_argv")):
                if rc == 0 and then:
                    self.runner.run(then, on_done=lambda rc2: self._wiz_set(key, "ok" if rc2 == 0 else "failed"))
                elif rc == 2:
                    self._wiz_set(key, "skipped")   # e.g. emitter: no switchable LED control — IR still works, shadow test just off
                else:
                    self._wiz_set(key, "ok" if rc == 0 else "failed")
            self.runner.run(step["argv"], on_done=after)

    def _wiz_skip(self):
        self._wiz_set(self._wiz["steps"][self._wiz["i"]]["key"], "skipped")

    def _wiz_advance(self):
        self._wiz["i"] += 1; self._wiz_render()

    def _wiz_back(self):
        self._wiz["i"] = max(0, self._wiz["i"] - 1); self._wiz_render()

    def confirm(self, heading, body, label, cb, destructive=True):
        dlg = message_dialog(self.win, heading, body)
        dlg.add_response("cancel", "Cancel"); dlg.add_response("ok", label)
        dlg.set_response_appearance("ok", RA.DESTRUCTIVE if destructive else RA.SUGGESTED)
        dlg.set_default_response("ok"); dlg.set_close_response("cancel")   # Enter = confirm, Esc = cancel
        dlg.connect("response", lambda d, r: cb() if r == "ok" else None); dlg.present()

    def ask_text(self, title, body, placeholder, cb, password=False, validate=None):
        dlg = message_dialog(self.win, title, body)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        entry = Gtk.PasswordEntry() if password else Gtk.Entry()
        if not password:
            entry.set_placeholder_text(placeholder)
        entry.set_margin_top(8); box.append(entry)
        hint = Gtk.Label(xalign=0, wrap=True); hint.add_css_class("fu-dim"); box.append(hint)
        dlg.set_extra_child(box)
        dlg.add_response("cancel", "Cancel"); dlg.add_response("ok", "Continue"); dlg.set_response_appearance("ok", RA.SUGGESTED)

        def check(*_):
            t = entry.get_text().strip()
            why = validate(t) if (validate and t) else ""
            hint.set_label(why); dlg.set_response_enabled("ok", bool(t) and not why)
        entry.connect("changed", check); check()
        # Single OK path, shared by the button and by pressing Enter in the entry (which used to do
        # nothing — M1). Validates, fires once, then dismisses; closing emits the close response, so
        # the guard stops a double call.
        done = {"v": False}

        def _ok(*_):
            t = entry.get_text().strip()
            why = validate(t) if (validate and t) else ""
            if t and not why and not done["v"]:
                done["v"] = True; cb(t); dlg.close()
        entry.connect("activate", _ok)
        dlg.set_default_response("ok"); dlg.set_close_response("cancel")
        dlg.connect("response", lambda d, r: _ok() if r == "ok" else None)
        dlg.present()

    def ask_condition(self, who_label, cb, have=()):
        """Pick a look to add: `cb(name)` with a lowercase word. `have` = the looks already stored."""
        dlg = message_dialog(self.win, f"Add a look for {who_label}",
                             "Put it on first, then continue. The camera opens here for a short sweep of four poses. "
                             "The usual look stays as it is.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        first, checks = None, {}
        for c in (*CONDITIONS, ""):
            b = Gtk.CheckButton(label=(c.capitalize() + (" (replaces the one stored)" if c in have else "")) if c else "Something else")
            b.set_group(first) if first else None
            first = first or b
            checks[c] = b; box.append(b)
        next((b for c, b in checks.items() if c not in have), first).set_active(True)      # one they do not have yet
        entry = Gtk.Entry(placeholder_text="For example mask"); entry.set_visible(False)
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Name of the look"])
        box.append(entry)
        hint = Gtk.Label(xalign=0, wrap=True); hint.add_css_class("fu-dim"); box.append(hint)
        dlg.set_extra_child(box)
        dlg.add_response("cancel", "Cancel"); dlg.add_response("ok", "Continue"); dlg.set_response_appearance("ok", RA.SUGGESTED)
        dlg.set_default_response("ok"); dlg.set_close_response("cancel")

        def chosen():
            return next((c for c, b in checks.items() if b.get_active()), "") or entry.get_text().strip().lower()

        def check(*_):
            other = checks[""].get_active(); t = entry.get_text().strip()
            entry.set_visible(other)
            why = pv.look_problem(t) if other and t else ""
            note = why or ("This replaces the one stored." if other and t.lower() in have else "")
            hint.set_label(note); hint.set_visible(bool(note)); dlg.set_response_enabled("ok", not other or bool(t and not why))

        def other_toggled(b):
            check()
            if b.get_active():
                entry.grab_focus()
        entry.connect("changed", check); checks[""].connect("toggled", other_toggled); check()
        entry.set_activates_default(True)
        dlg.connect("response", lambda d, r: cb(chosen()) if r == "ok" and not pv.look_problem(chosen()) else None)
        dlg.present()

    # ---- render
    def render(self, rep):
        self.report = rep
        try:
            for fn in (self._overview, self._people, self._reliability, self._settings, self._advanced):
                fn(rep)
        finally:
            if getattr(self, "selftest", False):
                n = sum(len(s.items) for s in rep["sections"])
                print(f"selftest: rendered {len(rep['sections'])} sections / {n} items, pages: {', '.join(self.pages)}", flush=True)
                GLib.timeout_add(300, lambda: (self.quit(), False)[1])
        return False

    def _n_people(self):
        return None if self.people is None else len(self.people)

    def _overview(self, rep):
        p = self.pages["overview"]; self._clear(p)
        rel = appdata.reliability(rep["rows"], self._n_people())
        on = rep.get("pam")
        if not on:                                   # not set up yet → lead straight into the guided wizard
            g0 = self._group(p, "Get started", "Set up face unlock in a few guided steps — right here in this window.")
            self._row(g0, "Set up Ward", "cameras → infrared → register your face → turn on", "system-run-symbolic",
                      "Start setup", lambda: self.start_setup_wizard(), style="suggested-action")
        g = self._group(p, "Face unlock", f"Login, sudo and system prompts for {rep['user']}")
        sw = Gtk.Switch(active=bool(on)); sw.set_valign(Gtk.Align.CENTER)

        def toggled(s, _p):
            if s.get_active():
                # never enable PAM with nobody enrolled — route through the wizard, which registers first
                if self.people is not None and not any(x["owner"] and x["models"] for x in self.people):
                    s.handler_block(hid); s.set_active(False); s.handler_unblock(hid)
                    self.start_setup_wizard(); return
                self.run_cmd(["pam", "enable"]); return
            s.handler_block(hid); s.set_active(True); s.handler_unblock(hid)   # only flips once confirmed
            self.confirm("Turn face unlock off?", "ward is removed from the login stack; passwords only. Nothing else changes.", "Turn off",
                         lambda: self.run_cmd(["pam", "disable"]))
        hid = sw.connect("notify::active", toggled)
        # keep the switch live while OFF only if the owner is already enrolled (a quick re-enable);
        # on first run / nobody enrolled the 'Start setup' card above is the single entry point
        if not on and not (self.people and any(x["owner"] and x["models"] for x in self.people)):
            sw.set_sensitive(False)
            sw.set_tooltip_text("Register a face first — use the “Set up Ward” card above")
        self._row(g, "On" if on else "Off", "your password always works as well — a failed face check falls back to it", "system-lock-screen-symbolic", suffix=sw)
        text, cls = VERDICT[rel["verdict"]]
        self._row(g, text, describe_stats(rel["overall"]) + " · recent attempts", "emblem-ok-symbolic" if cls == "ok" else "dialog-warning-symbolic",
                  "Test unlock", self.test_unlock, style="flat")
        if self.people is not None:
            names = ", ".join(x["name"] for x in self.people) or "nobody yet"
            self._row(g, "People", names, "system-users-symbolic", "Manage", lambda: self.stack.set_visible_child_name("people"), style="flat")
        todo = [(s, it) for s in rep["sections"] for it in s.items if it.level in ("warn", "fail")]
        g = self._group(p, "To fix" if todo else "Checks", "" if todo else "Nothing needs attention.")
        for s, it in todo:
            self._row(g, it.text, s.title, level_icon(it.level), (it.fix_label or "Fix") if it.fix else None,
                      (lambda fix=it.fix: self.run_fix(fix)) if it.fix else None, style="suggested-action")
        ex = Adw.ExpanderRow(title="All checks", subtitle=f"{sum(len(s.items) for s in rep['sections'])} items")
        for s in rep["sections"]:
            for it in s.items:
                r = Adw.ActionRow(title=GLib.markup_escape_text(it.text), subtitle=GLib.markup_escape_text(s.title))
                r.add_prefix(Gtk.Image.new_from_icon_name(level_icon(it.level))); ex.add_row(r)
        g.add(ex)

    def _people(self, rep):
        """Pick a person, see everything about them. Skipped when nothing it shows has changed, so a
        background refresh never moves the keyboard focus."""
        p = self.pages["people"]
        user = rep["user"]
        people = None if self.people is None else pv.roster(self.people, user)
        uses = {x["identity"]: pv.unlocks(rep["rows"], x["identity"], user) for x in people or ()}
        # the date is in the key because the page says "today"
        key = repr((user, people, uses, getattr(self, "calibrated", ""), GLib.DateTime.new_now_local().format("%F")))
        if self._groups.get(p) and getattr(self, "_people_key", None) == key:
            return
        self._people_key = key
        focus = self.win.get_focus()
        had_focus = focus is not None and focus.is_ancestor(p)
        self._clear(p)
        if people is None:
            g = self._group(p, "Who can unlock this login", "Face data can only be read by an administrator.")
            self._row(g, "See who is registered", "Asks for the administrator password", "changes-prevent-symbolic", "Show people",
                      self._people_load, style="suggested-action")
            # registering needs no list first: finishing it reveals the list
            self._row(g, "Register my face", "One guided sweep, here in this window. It replaces what is stored for you.", "avatar-default-symbolic",
                      "Register", lambda: self.confirm("Register your face?", "If you are already registered, this replaces your usual look, any added looks and "
                                                       "everything learned from unlocks. Nothing is deleted if you stop before the end.", "Register",
                                                       lambda: self._people_camera(ENROL), destructive=False))
            return
        if not people:
            g = self._group(p, "")
            empty = Adw.StatusPage(icon_name="avatar-default-symbolic", title="Nobody is registered yet",
                                   description="Register your face in your usual light. It takes one guided sweep, here in this window, and your password always works too.")
            b = self._button("Register my face", lambda: self._people_camera(ENROL)); b.add_css_class("pill"); b.set_halign(Gtk.Align.CENTER)
            empty.set_child(b); g.add(empty)
            return
        g = self._group(p, "Who can unlock this login", "Anyone here can do everything you can on this account. Your password always works too.")
        add = Gtk.Button(valign=Gtk.Align.CENTER); add.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add a person…"))
        add.add_css_class("flat"); add.connect("clicked", lambda *_: self._people_add(user, people)); g.set_header_suffix(add)
        # FlowBox: wraps by itself, and brings arrow keys and a "selected" state for screen readers
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.BROWSE, homogeneous=True, min_children_per_line=1, max_children_per_line=2,
                           column_spacing=12, row_spacing=12)
        flow.update_property([Gtk.AccessibleProperty.LABEL], ["People"])
        picked = pv.pick(people, getattr(self, "_who", None))
        for x in people:
            flow.append(self._people_tile(x, uses[x["identity"]]))
        g.add(flow)

        def show(x):
            for i, y in enumerate(people):
                flow.get_child_at_index(i)._tick.set_opacity(1 if y is x else 0)
            for old in getattr(self, "_who_groups", ()):
                p.remove(old); self._groups[p].remove(old)
            before = len(self._groups[p])
            self._person(p, x, people, uses[x["identity"]], user)
            self._who_groups = self._groups[p][before:]
        self._who_groups = []

        def changed(_f):
            sel = flow.get_selected_children()
            if sel:
                x = people[sel[0].get_index()]; self._who = x["identity"]; show(x)
        child = flow.get_child_at_index(people.index(picked))
        flow.select_child(child); show(picked)
        flow.connect("selected-children-changed", changed)
        if had_focus:
            child.grab_focus()

    def _people_tile(self, x, use):
        box = Gtk.Box(spacing=12)
        for side_ in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side_}")(12)
        box.append(Adw.Avatar(size=48, text=x["name"], show_initials=True))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        lines = pv.tile(x, use)
        for line, cls in ((x["name"], "heading"), (lines[0], "caption"), (lines[1], "caption")):
            lb = Gtk.Label(label=line, xalign=0, max_width_chars=16); lb.add_css_class(cls); text.append(lb)
            if cls == "heading":                   # a long name must not force the tiles into one column
                lb.set_ellipsize(3); lb.set_tooltip_text(line)                       # 3 = Pango END
            else:
                lb.set_wrap(True)
        box.append(text)
        tick = Gtk.Image.new_from_icon_name("object-select-symbolic"); tick.set_opacity(0); box.append(tick)
        child = Gtk.FlowBoxChild(child=box); child._tick = tick; child.add_css_class("fu-person")
        child.update_property([Gtk.AccessibleProperty.LABEL], [", ".join((x["name"], *lines))])
        return child

    def _person(self, p, x, people, use, user):
        """Everything about the selected person, below the tiles."""
        ident, name = x["identity"], x["name"]
        enrol = ENROL if x["owner"] else ["enroll", "--fresh", "--identity", ident]
        if not x["models"] and not x["conditions"] and not x["learned"]:      # the owner, when only others are registered
            g = self._group(p, f"{name} is not registered")
            self._row(g, "Register your face" if x["owner"] else f"Register {name}", "One guided sweep, here in this window. Nobody else is affected.",
                      "avatar-default-symbolic", "Register", lambda: self._people_camera(enrol), style="suggested-action")
            return

        def again():
            if pv.also_cleared(x):
                self.confirm(*pv.again_question(x), "Register again", lambda: self._people_camera(enrol))
            else:
                self._people_camera(enrol)
        g = self._group(p, f"Looks Ward knows for {name}", f"If Ward misses {name} when something changes, add that look.")
        r = self._row(g, "Usual look", pv.usual_look(x), "avatar-default-symbolic", "Register again", again)
        r.set_subtitle_lines(0) if hasattr(r, "set_subtitle_lines") else None      # what is lost must never be cut off
        for c in x["conditions"]:
            self._row(g, f"With {c}", "Added on top of the usual look", "avatar-default-symbolic", "Remove",
                      lambda c=c: self.confirm(f"Remove the look with {c}?", f"{name} may have to type the password when wearing it. The usual look stays.", "Remove",
                                               lambda: self._quiet_cmd(["models", "--remove-condition", c, "--identity", ident], f"Look with {c} removed", people=True)))
        if x["learned"]:
            self._row(g, "Learned from unlocks", pv.views(x["learned"]), "document-open-recent-symbolic", "Forget",
                      lambda: self.confirm(f"Forget what Ward learned about {name}?", "Only the views added automatically are deleted. The looks registered with the camera stay.", "Forget",
                                           lambda: self._quiet_cmd(["models", "--forget-learned", "--identity", ident], "Learned views forgotten", people=True)))
        self._row(g, "Add a look", "Glasses, a hat or a headset: a short sweep while wearing it", "list-add-symbolic", "Add…",
                  lambda: self.ask_condition(name, lambda c: self._people_camera(["enroll", "--add", c] + (["--identity", ident] if ident else [])), x["conditions"]),
                  style="suggested-action")
        g = self._group(p, "Matching")
        self._row(g, "Unlocks by face", pv.unlock_text(use))
        owner = next((y["name"] for y in people if y["owner"]), user)
        self._row(g, "How close a match must be", pv.matching(x, owner, getattr(self, "calibrated", "")), None,
                  "Measure again" if x["owner"] else None, lambda: self._people_camera(["calibrate"]))
        g = self._group(p, "Remove")
        self._row(g, f"Delete {name}'s face data", pv.delete_text(x, people), None, "Delete",
                  lambda: self.confirm(f"Delete {name}'s face data?", f"Every look stored for {name} is deleted, and what Ward learned from unlocks. " + pv.delete_text(x, people), "Delete",
                                       lambda: self._quiet_cmd(["models", "--remove-identity", ident], f"{name}'s face data deleted", people=True)),
                  style="destructive-action")

    def _people_busy(self):
        """True (and says so) while another command holds the runner: these start a camera or read the
        store right now, so unlike a setting they do not wait in the queue."""
        q = self._changes()
        if not (self.runner.busy or getattr(self, "cam_proc", None) is not None or q.running or q.unsaved):
            return False
        self._toast("Ward is still busy with the last command. Try again in a moment.")
        return True

    def _people_load(self):
        if not self._people_busy():
            self.load_people()

    def _people_camera(self, argv):
        if not self._people_busy():
            self.run_cmd(argv, people=True)

    def _people_add(self, user, people):
        taken = {x["name"].lower() for x in people}

        def go(n):
            self._who = n                          # show the new person once the sweep has saved them
            self._people_camera(["enroll", "--identity", n])
        self.ask_text("Add a person", f"They will be able to do everything {user} can on this account. Have them sit in front of the camera, then continue.",
                      "Name", go, validate=lambda t: appdata.valid_name(t, user) or ("Already registered" if t.lower() in taken else ""))

    def _reliability(self, rep):
        p = self.pages["reliability"]; self._clear(p)
        rows = rep["rows"]
        rel = appdata.reliability(rows, self._n_people())
        text, cls = VERDICT[rel["verdict"]]
        g = self._group(p, "How well it works", "From the last 50 attempts in the log. Every attempt falls back to the password on failure.")
        pill = appui._pill(text, cls); pill.set_valign(Gtk.Align.CENTER)
        self._row(g, text, describe_stats(rel["overall"]), "emblem-ok-symbolic" if cls == "ok" else "dialog-warning-symbolic", suffix=pill)
        self._row(g, "In daylight", describe_stats(rel["day"]), "weather-clear-symbolic")
        self._row(g, "In the dark (IR only)", describe_stats(rel["night"]), "weather-clear-night-symbolic")
        for svc, s in (rel["services"].items() if len(rel["services"]) > 1 else ()):
            self._row(g, f"Via {svc}", describe_stats(s), "system-run-symbolic")
        if rel["who"] and (len(rel["who"]) > 1 or "" not in rel["who"]):
            for who, n in rel["who"].items():
                self._row(g, f"Unlocked as {who or rep['user']}", f"{n} accepts", "avatar-default-symbolic")
        if rel["reasons"]:
            g = self._group(p, "Why attempts failed")
            from . import reasons as _reasons               # shared with `ward log --summary` (no drift)
            for r, n in rel["reasons"].items():
                self._row(g, f"{n} × {_reasons.label(r)}", _reasons.tip(r), "dialog-error-symbolic")
        g = self._group(p, "What to do")
        for text_, argv in rel["advice"]:
            self._row(g, text_, "", "dialog-information-symbolic", "Do it" if argv else None,
                      (lambda a=argv: self.run_cmd(a, people=a[0] == "enroll")) if argv else None, style="suggested-action")
        self._row(g, "Test unlock now", "runs one attempt exactly like sudo would and shows every distance and vote", "camera-web-symbolic",
                  "Test", self.test_unlock, style="suggested-action")
        g = self._group(p, "Recent attempts")
        for r in reversed(rows[-25:]):
            what = "unlocked" + (f" as {r['who']}" if r.get("who") else "") if r["accepted"] else r.get("result", "?")
            extra = " · ".join(x for x in ("dark (IR only)" if r.get("dark") else "", f"{r['ms']} ms" if r["ms"] else "", r["service"]) if x)
            detail = " · ".join(x for x in (f"ir {r['ir']:.2f}" if r.get("ir") is not None else "",
                                             f"rgb {r['rgb']:.2f}" if r.get("rgb") is not None else "", " ".join(r["votes"])) if x)
            row = self._row(g, f"{r['time'].replace('T', ' ')}  {what}", extra, "emblem-ok-symbolic" if r["accepted"] else "dialog-error-symbolic")
            if detail:
                row.set_tooltip_text(detail)
        if not rows:
            self._row(g, "Nothing logged yet", "")

    def test_unlock(self):
        self.run_cmd(["auth", "-v"])

    # ---- settings: every change saves at once (see ward/appsettings.py for the logic)
    def _changes(self):
        if getattr(self, "_set_queue", None) is None:
            self._set_queue = sets.Changes()
            self._set_waiting = self._set_reload = self._set_people = False
            self._set_toast = self._set_undo = None
            for name, fn in (("settings-undo", self._settings_undo), ("settings-details", lambda: self.console_btn.set_active(True))):
                a = Gio.SimpleAction.new(name, None); a.connect("activate", lambda *_, f=fn: f()); self.win.add_action(a)
            self.win.connect("close-request", self._settings_closing)
        return self._set_queue

    def _queue_tune(self, changes, undo=False):
        """Save `changes` ({tune key: value}) now, or right after the command that is running."""
        self._settings_say(None)                   # an older Undo no longer matches what is on screen
        self._changes().want(changes, undo)
        self._apply_settings()
        self._settings_show()

    def _quiet_cmd(self, argv, text, stdin_text=None, people=False):
        """A one-off privileged command that ends in a toast instead of opening the console."""
        self._settings_say(None)
        self._changes().add(argv, text, stdin_text, people); self._apply_settings()

    def _apply_settings(self):
        """Start the next write, unless a command is running: then try again when it has ended."""
        q = self._changes()
        if q.running is not None or not q.unsaved:
            return
        if self.runner.busy or getattr(self, "cam_proc", None) is not None:
            if not self._set_waiting:
                self._set_waiting = True
                ticks = [0]

                def again():
                    if self.runner.busy or getattr(self, "cam_proc", None) is not None:
                        ticks[0] += 1
                        if ticks[0] == 4 and q.unsaved:                  # a second: long enough to say why
                            self._settings_say("Another command is running. This is saved as soon as it ends.")
                        return True
                    self._set_waiting = False; self._apply_settings(); self._settings_show()
                    return False
                GLib.timeout_add(250, again)
            return
        job = q.next()
        # capture=True: the console stays closed; its text is written there when the command ends
        if not self.runner.run(job.argv, True, job.stdin, on_done=self._settings_done, capture=True):
            self._settings_done(-1, "")

    def _settings_done(self, rc, out):
        q = self._changes()
        job = q.done(rc)
        self._set_reload = True                    # after a failure too: only the file says what is in force
        if rc == 0:
            self.console.write(strip_ansi(out))
            if job.people and self.people is not None:
                self.people = pv.without(self.people, job.argv); self._set_people = True
                self._people(self.report)
            # not with more clicks waiting: Undo would mix with them, and could land somewhere never chosen
            can_undo = bool(job.changes) and not job.undo and not q.pending
            self._set_undo = job.before if can_undo else None
            self._settings_say(f"{job.text}. {'Put back' if job.undo else 'Saved'}." if job.changes else f"{job.text}.",
                               ("Undo", "win.settings-undo") if can_undo else None)
        else:
            refused = rc in (126, 127) and not ROOT
            self._set_people = self._set_people or (job.people and not refused)
            self._settings_say("Not saved: the administrator prompt was cancelled or refused." if refused
                               else "That did not work. The page shows what is set now.", None if refused else ("Details", "win.settings-details"))
        self._apply_settings()                     # clicks made meanwhile
        self._settings_show()
        if q.running is None and self._set_reload:
            people, self._set_reload, self._set_people = self._set_people, False, False
            self.refresh(people=people)

    def _settings_undo(self):
        before, self._set_undo = self._set_undo, None
        if before:
            self._queue_tune(before, undo=True)

    def _settings_say(self, text, button=None):
        """One toast at a time, so Undo always belongs to the latest change. None = just clear it."""
        self._changes()                            # sets the fields up
        if self._set_toast is not None:
            self._set_toast.dismiss()
        self._set_toast = None
        if text is None:
            self._set_undo = None; return
        t = Adw.Toast(title=GLib.markup_escape_text(text), timeout=8 if button else 5)
        if button:
            t.set_button_label(button[0]); t.set_action_name(button[1])

        def gone(toast):
            if self._set_toast is toast:
                self._set_toast = None
        t.connect("dismissed", gone)
        self._set_toast = t; self.toast.add_toast(t)

    def _settings_closing(self, *_):
        q = self._changes()
        if not q.unsaved:
            return False
        self.confirm("Quit before saving?", "Your last change is waiting for another command to end. It is lost if you quit now.", "Quit",
                     lambda: self.win.destroy())
        return True

    def _settings_pick(self, changes):
        """A click on a security control. Taking administrator actions below strict asks first; the
        control goes back until it is confirmed."""
        low = sets.lowered(self._changes().shown(), changes)
        if not low:
            return self._queue_tune(changes)
        self._settings_show(); self._settings_ask(changes, low)

    def _settings_ask(self, changes, low):
        """Confirm a lighter check. Unlike confirm(), Enter means Cancel: the key that flipped the
        switch must not also answer the question."""
        cfg = self._changes().shown()
        dlg = message_dialog(self.win, *sets.lower_question(low, cfg))
        dlg.add_response("cancel", "Cancel"); dlg.add_response("ok", f"Use {sets.NAMES[sets.loosest(low)].lower()}")
        dlg.set_response_appearance("ok", RA.DESTRUCTIVE)
        dlg.set_default_response("cancel"); dlg.set_close_response("cancel")

        def on_resp(_d, r):
            if r != "ok":
                return
            again = sets.lower_again(self._changes().shown(), changes, low)
            self._settings_ask(changes, again) if again else self._queue_tune(changes)
        dlg.connect("response", on_resp); dlg.present()

    def _settings(self, rep):
        ds = rep.get("daemon") or {"installed": False, "active": False}
        q = self._changes()
        if getattr(self, "_set_read", None) is not rep["cfg"]:      # drawing an old report again is not news
            self._set_read = rep["cfg"]; q.report(dict(rep["cfg"], _daemon=bool(ds["active"])), rep.get("began"))
        self._settings_show()

    def _settings_show(self):
        """Bring the controls in line with the config plus whatever is being saved. The page is built
        once and then updated in place, so a refresh keeps the focus and the open row."""
        rep, cfg = self.report, self._changes().shown()
        installed = bool((rep.get("daemon") or {}).get("installed"))
        ok = sets.readable(cfg)
        places = sets.places_view(cfg) if ok else []
        layout = (ok, installed, tuple(r["id"] for r in places))
        self._set_sync = True                      # these are our own set_active/set_selected calls, not clicks
        try:
            if getattr(self, "_set_layout", None) != layout:
                self._settings_build(layout, places); self._set_layout = layout
            if ok:
                self._settings_fill(rep, cfg, places)
        finally:
            self._set_sync = False

    def _settings_build(self, layout, places):
        ok, installed, _ids = layout
        p = self.pages["settings"]
        old, focus = getattr(self, "_set_w", {}), self.win.get_focus()
        focused = next((k for k, w in old.items() if focus is not None and (focus is w or focus.is_ancestor(w))), None)
        was_open = "places" in old and old["places"].get_expanded()
        self._clear(p)
        w = self._set_w = {}; rows = self._set_rows = {}
        if not ok:
            g = self._group(p, "Settings")
            self._row(g, "The settings file cannot be read", "Your password still works. Run the full diagnostic report on the Advanced page to see why.", "dialog-warning-symbolic")
            return

        def on(fn):                                # a real click only
            return lambda *a: None if self._set_sync else fn(*a)

        def switch(g, key, title, fn):
            sw = Gtk.Switch(valign=Gtk.Align.CENTER); sw.connect("notify::active", on(lambda s, _p: fn(s.get_active())))
            rows[key] = self._row(g, title, suffix=sw); rows[key].set_activatable_widget(sw); w[key] = sw

        def drop(g, key, title, options, fn):
            d = Gtk.DropDown.new_from_strings([label for _v, label in options]); d.set_valign(Gtk.Align.CENTER)
            d.connect("notify::selected", on(lambda dd, _p: fn(options[dd.get_selected()][0])))
            rows[key] = self._row(g, title, suffix=d); rows[key].set_activatable_widget(d); w[key] = d
        now = self._changes().shown
        g = w["levels"] = self._group(p, "How careful should Ward be?")
        first = None
        for v in sets.levels_view(now()):
            c = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            c.set_group(first) if first else None
            first = first or c
            c.update_property([Gtk.AccessibleProperty.LABEL], [v["title"]])
            c.connect("toggled", on(lambda b, lv=v["level"]: self._settings_pick(sets.pick_level(now(), lv)) if b.get_active() else None))
            r = self._row(g, v["title"]); r.add_prefix(c); r.set_activatable_widget(c)
            w[v["level"]] = c; rows[v["level"]] = r
        g = self._group(p, "Exceptions")
        switch(g, "admin", "Always strict for administrator actions", lambda a: self._settings_pick(sets.admin_set(now(), a)))
        ex = w["places"] = rows["places"] = Adw.ExpanderRow(title="Choose for each place"); g.add(ex)
        inside = SimpleNamespace(add=ex.add_row)
        for r in places:
            drop(inside, r["id"], r["title"], r["options"], lambda v, keys=r["keys"]: self._settings_pick({k: v for k in keys}))
        ex.set_expanded(was_open)
        g = self._group(p, "Everyday use")
        switch(g, sets.SKIP, sets.SWITCH_TITLE[sets.SKIP], lambda a: self._queue_tune({sets.SKIP: str(a).lower()}))
        b = w["keyring"] = self._button("Manage…", self._keyring_manage, style="")
        rows["keyring"] = self._row(g, "Unlock saved passwords after a face login", suffix=b); rows["keyring"].set_activatable_widget(b)
        if installed:
            switch(g, sets.DAEMON, sets.SWITCH_TITLE[sets.DAEMON], lambda a: self._queue_tune({sets.DAEMON: str(a).lower()}))
        else:
            self._row(g, sets.SWITCH_TITLE[sets.DAEMON], "Not installed. Run the installer again to add it.")
        switch(g, sets.LEARN, sets.SWITCH_TITLE[sets.LEARN], lambda a: self._queue_tune({sets.LEARN: str(a).lower()}))
        drop(g, sets.NOTIFY, "Desktop notification", sets.NOTIFY_OPTIONS, lambda v: self._queue_tune({sets.NOTIFY: v}))
        if focused in w:
            w[focused].grab_focus()

    def _settings_fill(self, rep, cfg, places):
        w, rows = self._set_w, self._set_rows
        q = self._changes(); waiting = bool(q.pending) and q.running is None

        def text(key, sub):
            rows[key].set_subtitle(GLib.markup_escape_text(sub))
            rows[key].set_subtitle_lines(0) if hasattr(rows[key], "set_subtitle_lines") else None   # never cut a warning short

        def select(key, i):
            if w[key].get_selected() != i:
                w[key].set_selected(i)
        w["levels"].set_description(GLib.markup_escape_text(sets.levels_hint(cfg, waiting)))
        for v in sets.levels_view(cfg):
            w[v["level"]].set_active(v["active"]); text(v["level"], v["text"])
            w[v["level"]].update_property([Gtk.AccessibleProperty.DESCRIPTION], [v["text"]])
        a = sets.admin_view(cfg)
        w["admin"].set_active(a["on"]); w["admin"].set_sensitive(a["sensitive"]); text("admin", a["text"])
        text("places", sets.exceptions_text(cfg))
        for r in places:
            select(r["id"], r["selected"]); text(r["id"], r["text"])
        for key, (_t, sub, val) in sets.everyday_view(cfg).items():
            if key == sets.NOTIFY:
                select(key, val)
            elif key in w:
                w[key].set_active(val); text(key, sub)
        k = self._set_keyring = sets.keyring_view([it for s in rep["sections"] if s.key == "access" for it in s.items])
        text("keyring", k["text"]); w["keyring"].set_label("Turn on…" if k["state"] == "off" else "Manage…")

    def _advanced(self, rep):
        p = self.pages["advanced"]; self._clear(p)
        g = self._group(p, "Set up", "The whole chain in one go, or step by step. Each step is reversible.")
        self._row(g, "Run the full setup", "a guided wizard, right here in this window — cameras → IR emitter → anti-spoof → register → keyring → turn on", "system-run-symbolic", "Start",
                  lambda: self.start_setup_wizard(), style="suggested-action")
        self._row(g, "Detect cameras", PROFILE_TEXT.get(rep.get("profile"), "not detected yet"), None, "Detect", lambda: self.run_cmd(["setup", "--cameras-only"]))
        if rep.get("profile") in ("A", "B"):
            self._row(g, "IR emitter", "find the LED control and benchmark it (enables the shadow liveness test)", None, "Probe",
                      lambda: self.runner.run(["emitter", "probe"], on_done=lambda rc: self.run_cmd(["emitter", "toggle-bench"]) if rc == 0 else self.refresh()))
        cfg = rep["cfg"]
        rk = cfg["recognition"].get("recogniser", "dlib")
        self._row(g, "Recogniser", f"{rk} · switching requires registering everyone again", None,
                  "Use ArcFace" if rk == "dlib" else "Use dlib", lambda: self.confirm("Switch recogniser?", "Every face must be registered again afterwards.", "Switch",
                                                                                    lambda: self.run_cmd(["recogniser", "use", "arcface" if rk == "dlib" else "dlib"]), destructive=False))
        on = bool(cfg["liveness"].get("antispoof_cnn", True))
        self._row(g, "Anti-spoof CNN", ("on" if on else "off") + " · daylight liveness on the colour camera (bundled MiniFASNetV2; abstains when unsure)", None,
                  "Turn off" if on else "Turn on", lambda: self.run_cmd(["antispoof", "off" if on else "on"]))
        g = self._group(p, "Lab")
        self._row(g, "Open the lab", "live evaluation bench", "utilities-system-monitor-symbolic", "Open", lambda: self.run_cmd(["lab"], then_refresh=False))
        frames = os.path.join(os.environ.get("WARD_ETC", "/etc/ward"), "lab", "frames")
        self._row(g, "Record frames for replay", frames, "media-record-symbolic", "Record", lambda: self.run_cmd(["lab", "--record-frames", frames], then_refresh=False))
        g = self._group(p, "Maintenance")
        self._row(g, "Full diagnostic report", "every check, with what to do", "utilities-terminal-symbolic", "Run", lambda: self.run_cmd(["doctor"], then_refresh=False))
        self._row(g, "Show the config", "all settings and measured thresholds", "document-properties-symbolic", "Show", lambda: self.run_cmd(["tune"], then_refresh=False))

    def keyring_enable(self):
        self.ask_text("Unlock saved passwords after a face login",
                      "Enter your login password. Ward checks it and keeps a sealed copy on this computer, used only after it recognises you.", "",
                      lambda pw: self._quiet_cmd(["keyring", "enable", "--password-stdin"], "Saved passwords unlock after a face login", stdin_text=pw), password=True)

    def _keyring_manage(self):
        """On, off or (without root) unknown: when it is not known to be off, offer both ways."""
        state = self._set_keyring["state"]
        if state == "off":
            return self.keyring_enable()
        dlg = message_dialog(self.win, "Unlock saved passwords after a face login",
                             ("This is on." if state == "on" else "Ward cannot see from here whether this is on.") +
                             " Turning it off deletes the sealed copy of your login password. Your saved passwords are kept, and they ask for the login password again.")
        dlg.add_response("cancel", "Cancel"); dlg.add_response("off", "Turn off"); dlg.add_response("on", "Turn on again…" if state == "on" else "Turn on…")
        dlg.set_response_appearance("off", RA.DESTRUCTIVE)
        dlg.set_default_response("cancel"); dlg.set_close_response("cancel")
        dlg.connect("response", lambda d, r: self.keyring_enable() if r == "on" else
                    self._quiet_cmd(["keyring", "disable"], "Sealed password deleted") if r == "off" else None)
        dlg.present()
