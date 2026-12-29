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
from types import SimpleNamespace

import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from . import __version__, appdata, appui, attempts as att, health  # noqa: E402,F401
from .app import (  # noqa: E402,F401
    CAMERA_CMDS, CONDITIONS, ENROL, PROFILE_TEXT, child_env, describe_stats, setup_steps, ward_cmd, priv_cmd, strip_ansi,
)
from .engine import config as cfgmod, pam as pammod, policy as polmod  # noqa: E402,F401
from .setupflow import RECOGNISERS, STAGES, SetupFlow, advanced_parts, daemon_note, photo_check_warning  # noqa: E402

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
        """Open the wizard (setupflow.SetupFlow decides, these methods run and draw), or go back to
        where it was left. Prepare starts by itself."""
        if getattr(self, "cam_proc", None) is not None or self.runner.busy:
            self._toast("Ward is still working on something. Try again in a moment"); return
        rep = {**(self.report or {}), **self._wiz_facts()}
        flow = getattr(self, "_wiz", None)
        if flow is None or flow.finished:
            self._wiz = SetupFlow(rep, self.people)
        else:
            flow.resume(rep, self.people)
        if getattr(self, "wiz_page", None) is None:
            self.wiz_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.stack.add_named(self.wiz_page, "setup")
        self.console_btn.set_active(False)               # output stays closed until asked for, or a step fails
        self._wiz_can_pop(False)
        self.stack.set_visible_child_name("setup")
        self._wiz_go()

    def _wiz_can_pop(self, on):
        """In a narrow window the header's back arrow would lead to the locked page list, with no way
        back: hide it during setup (libadwaita 1.4+; the older shell has no arrow)."""
        if getattr(self, "split", None):
            self._content_page.set_can_pop(on)

    def _wiz_go(self):
        """Run the next check of the Prepare stage, if one is waiting; then draw."""
        flow = self._wiz
        key = "" if flow.stage or flow.running else flow.next_check()
        if key:
            self._wiz_run(key)
        elif not flow.stage and not flow.running and flow.prepared() and flow.people is None and flow.prompted \
                and "people" not in flow.status:
            self._wiz_people(flow.stage)                 # the prompt was just answered: this read asks nothing more
        else:
            self._wiz_render()

    def _wiz_exec(self, argv, done, stdin_text=None, capture=False):
        """One `ward …` command for the wizard: waits for a background read to end, leaves the output
        panel closed, and calls done(exit code, what it printed)."""
        if self.runner.busy:
            GLib.timeout_add(150, lambda: (self._wiz_exec(argv, done, stdin_text, capture), False)[1]); return
        buf = self.console.buf
        start = buf.create_mark(None, buf.get_end_iter(), True)

        def printed():
            text = buf.get_text(buf.get_iter_at_mark(start), buf.get_end_iter(), False)
            buf.delete_mark(start); return text
        hook, self.runner.on_start = self.runner.on_start, None
        try:
            ok = self.runner.run(argv, True, stdin_text, capture=capture,
                                 on_done=(lambda rc, out: done(rc, out if rc == 0 else printed())) if capture else (lambda rc: done(rc, printed())))
        finally:
            self.runner.on_start = hook
        if not ok:
            done(1, printed())

    def _wiz_run(self, key, stdin_text=None):
        """Run a step's commands one after the other; the first failure ends it."""
        flow = self._wiz
        cmds = {"keyring": [["keyring", "enable", "--password-stdin"]], "test": [["auth", "-v"]]}.get(key) or flow.commands(key)
        self.console_btn.set_active(False)
        flow.begin(key); self._wiz_render()

        def step(i):
            def done(rc, out):
                if rc == 0 and i + 1 < len(cmds):
                    step(i + 1); return
                if rc == 0 and key == "recogniser":
                    self.people = flow.people = None     # faces saved for another recogniser no longer count
                flow.rep.update(self._wiz_facts())       # what is really in place now, before the exit code is believed
                if flow.finish(key, rc, out):
                    self.console_btn.set_active(True)
                self._wiz_go()
            self._wiz_exec(cmds[i], done, stdin_text)
        step(0)

    def _wiz_facts(self):
        """What the steps depend on, read from the machine now (all of it readable by anyone): commands
        and other pages change it, and the report on screen may be older."""
        rep = {}
        try:
            cfg = cfgmod.load()
            rep.update(cfg=cfg, profile=health.profile_of(cfg))
            rk = cfg["recognition"].get("recogniser", "dlib")
            if rk in ("arcface", "dlib"):
                rep["embedder_ok"] = self._adv_recognisers()[rk == "dlib"]
        except Exception:
            pass
        try:
            ps = pammod.status()
            rep.update(pam=bool(ps["enabled"]), pam_current=bool(ps["current"]), shared_stack=pammod.has_shared_stack(),
                       native=bool(ps["native"]) if ps["enabled"] else pammod.native_available())
        except Exception:
            pass
        return rep

    def _wiz_people(self, then_stage):
        """Read who is registered, so a re-run never asks for a face that is already there."""
        flow = self._wiz
        self.console_btn.set_active(False)
        flow.begin("people"); self._wiz_render()

        def done(rc, out):
            try:
                data = json.loads(out.strip().splitlines()[-1]) if rc == 0 else {}
            except (ValueError, IndexError):
                data = {}
            data = data if isinstance(data, dict) else {}
            people = data.get("people")
            flow.got_people(rc, people if isinstance(people, list) else None, out)
            if flow.people is not None:
                self.people = flow.people; self.calibrated = data.get("calibrated", "")
            elif rc == 0:
                self.console.write("ward models --json: the answer could not be read\n")
            flow.stage = then_stage
            if then_stage and flow.status.get("people") == "failed":
                self.console_btn.set_active(True)
            self._wiz_render()
        self._wiz_exec(["models", "--json"], done, capture=True)

    def _wiz_register(self):
        """Hand over to the in-app camera page; it calls back once with the exit code."""
        flow = self._wiz
        flow.stage = 1; flow.begin("register"); self.console_btn.set_active(False); self._wiz_render()
        if self.runner.busy:
            GLib.timeout_add(150, lambda: (self._wiz_register(), False)[1]); return
        buf = self.console.buf
        start = buf.create_mark(None, buf.get_end_iter(), True)

        def done(rc):
            out = buf.get_text(buf.get_iter_at_mark(start), buf.get_end_iter(), False); buf.delete_mark(start)
            opened = flow.finish("register", rc, out)
            self.console_btn.set_active(opened)
            self._wiz_render()
        self._cam_then = done
        self._back_page = "setup"
        self.camera_session(flow.step("register")["camera"])

    def _wiz_act(self, action):
        """A button of the wizard was pressed."""
        flow = self._wiz
        if flow.running:
            return
        verb, _, key = action.partition(":")
        if verb == "leave" or verb == "finish":
            self.console_btn.set_active(False); self._wiz_can_pop(True)
            self.stack.set_visible_child_name("overview"); self.refresh()
        elif verb == "retry":
            self._wiz_run(key)
        elif verb == "antispoof" or verb == "test":
            self._wiz_run(verb)
        elif verb == "prepare":                          # after a failure or a closed prompt
            for k in [k for k, st in flow.status.items() if st in ("failed", "denied")]:
                flow.status.pop(k)
            self._wiz_go()
        elif verb == "again":
            flow.check_again(); self._wiz_go()
        elif verb == "download":
            flow.consent = True; flow.status.pop("recogniser", None); self._wiz_go()
        elif verb == "people":
            self._wiz_people(1)
        elif verb == "next":
            flow.go(1)
            if flow.face() == "unknown":
                self._wiz_people(1)
            elif flow.face() == "none" and not flow.unreadable:
                self._wiz_register()
            else:
                self._wiz_render()
        elif verb == "register":
            self._wiz_register()
        elif verb == "keep":
            self.console_btn.set_active(False); flow.go(2); self._wiz_render()
        elif verb == "back":
            self.console_btn.set_active(False); flow.go(flow.stage - 1); self._wiz_render()
        elif verb == "keyring":
            self.ask_text("Unlock your keyring by face", "Your login password is checked and stored sealed on this computer. "
                          "It is used only after your face is accepted.", "", lambda pw: self._wiz_run("keyring", pw), password=True)
        elif verb == "turn_on":
            self._wiz_run("pam")
        elif verb == "end":
            flow.finished = True; self._wiz_render()

    def _wiz_render(self):
        """Draw SetupFlow.view(): stage pills, one instruction, the checks, and a fixed row of buttons."""
        v = self._wiz.view()
        page = self.wiz_page
        while (c := page.get_first_child()) is not None:
            page.remove(c)
        V = Gtk.Orientation.VERTICAL

        def label(text, *classes, chars=0):
            lb = Gtk.Label(label=text, xalign=0.5, wrap=True, justify=Gtk.Justification.CENTER)
            if chars:
                lb.set_max_width_chars(chars)
            for k in classes:
                lb.add_css_class(k)
            return lb

        def clamp(child):
            cl = Adw.Clamp(maximum_size=544, tightening_threshold=544); cl.set_child(child); return cl
        col = Gtk.Box(orientation=V, spacing=24, valign=Gtk.Align.CENTER)
        for side, m in (("top", 24), ("bottom", 24), ("start", 12), ("end", 12)):
            getattr(col, f"set_margin_{side}")(m)
        pills = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        for i, name in enumerate(STAGES):
            if i:
                line = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL, valign=Gtk.Align.CENTER)
                line.set_size_request(36, -1); pills.append(line)
            pill = appui._pill(f"{i + 1}  {name}" if i >= v["stage"] else f"✓  {name}", "accent" if i == v["stage"] else "")
            where = "done" if i < v["stage"] else "current stage" if i == v["stage"] else "to come"
            pill.update_property([Gtk.AccessibleProperty.LABEL], [f"Stage {i + 1} of {len(STAGES)}, {name}: {where}"])
            pills.append(pill)
        col.append(pills)
        head = Gtk.Box(orientation=V, spacing=12)
        icon = Gtk.Image.new_from_icon_name(v["icon"]); icon.set_pixel_size(72); icon.set_margin_bottom(6)
        icon.add_css_class(v["tone"]); head.append(icon)
        head.append(label(v["title"], "title-1", chars=30))
        head.append(label(v["body"], chars=52))
        if v.get("link"):
            url, text = v["link"]
            lk = Gtk.LinkButton.new_with_label(url, text); lk.set_halign(Gtk.Align.CENTER); head.append(lk)
        col.append(head)
        if v["rows"]:
            g = Adw.PreferencesGroup()
            for row in v["rows"]:
                g.add(self._wiz_row(*row))
            col.append(g)
        col.append(label(v["note"], "dim-label"))
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True); sc.set_child(clamp(col))
        page.append(sc)
        page.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        bar = Gtk.Box(spacing=12)
        for side, m in (("top", 12), ("bottom", 12), ("start", 12), ("end", 12)):
            getattr(bar, f"set_margin_{side}")(m)
        focus = None
        for b in v["start"]:
            bar.append(self._wiz_button(*b, v["busy"]))
        why = label(v["busy"], "dim-label", "caption"); why.set_hexpand(True); bar.append(why)
        for b in v["end"]:
            w = self._wiz_button(*b, v["busy"]); bar.append(w)
            focus = w if b[2] else focus
        page.append(clamp(bar))
        if focus is not None and not v["busy"]:
            focus.grab_focus()                           # the page was rebuilt: keep the keyboard on the next step
        said = f"{v['title']}. {v['body']}"
        if said != getattr(self, "_wiz_said", ""):       # tell a screen reader what changed (GTK 4.14+)
            self._wiz_said = said
            try:
                page.announce(said, Gtk.AccessibleAnnouncementPriority.MEDIUM)
            except (AttributeError, TypeError):
                pass

    def _wiz_button(self, action, text, primary, busy=""):
        b = self._button(text, lambda: self._wiz_act(action), "suggested-action" if primary else "")
        if busy:
            b.set_sensitive(False); b.set_tooltip_text(busy)
            b.update_property([Gtk.AccessibleProperty.DESCRIPTION], [busy])
        return b

    def _wiz_row(self, title, subtitle, mark, state, action, text):
        r = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
        r.set_subtitle_lines(3) if hasattr(r, "set_subtitle_lines") else None
        if mark == "run":
            pre = Gtk.Spinner(); pre.set_size_request(16, 16); pre.start()
        else:
            name, cls = {"ok": ("emblem-ok-symbolic", "success"), "warn": ("dialog-warning-symbolic", "warning"),
                         "fail": ("dialog-error-symbolic", "error"), "info": ("dialog-information-symbolic", "dim-label"),
                         }.get(mark, ("content-loading-symbolic", "dim-label"))
            pre = Gtk.Image.new_from_icon_name(name); pre.add_css_class(cls)
        pre.set_valign(Gtk.Align.CENTER); r.add_prefix(pre)
        if state:
            lb = Gtk.Label(label=state, valign=Gtk.Align.CENTER)
            lb.add_css_class({"run": "accent", "fail": "error"}.get(mark, "dim-label")); r.add_suffix(lb)
        if action:
            b = self._button(text, lambda: self._wiz_act(action), "", about=title)
            if self._wiz.running:
                b.set_sensitive(False)
            r.add_suffix(b); r.set_activatable_widget(b)
        return r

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

    def ask_condition(self, who_label, cb):
        dlg = message_dialog(self.win, f"Add a condition for {who_label}",
                             "Put it on first (glasses, headset…), then start: a short four-pose sweep. The calibrated gate is never loosened.")
        for c in CONDITIONS:
            dlg.add_response(c, c.capitalize())
        dlg.add_response("other", "Other…"); dlg.add_response("cancel", "Cancel")

        def on_resp(d, resp):
            if resp == "other":
                self.ask_text("Add a condition", "Name it", "e.g. mask", lambda c: cb(c.lower()),
                              validate=lambda t: "" if re.fullmatch(r"[a-z][a-z0-9-]{0,23}", t.lower()) else "one lowercase word")
            elif resp != "cancel":
                cb(resp)
        dlg.connect("response", on_resp); dlg.present()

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
        p = self.pages["people"]; self._clear(p)
        user = rep["user"]
        if self.people is None:
            g = self._group(p, "People who can unlock this login", "Face models are kept readable by root only.")
            # register directly without first unlocking the list — enrolment reveals the list on finish
            self._row(g, "Register my face", "set up your face in one guided window", "list-add-symbolic",
                      "Register", lambda: self.run_cmd(ENROL, people=True), style="suggested-action")
            self._row(g, "Show people", "asks for the administrator password", "changes-prevent-symbolic", "Show", self.load_people)
            return
        g = self._group(p, "People who can unlock this login",
                        "Any registered face unlocks this account. Register only people you would give your password to.")
        if not self.people:
            self._row(g, "Nobody registered yet", "one guided window in your usual light (it also works in the dark with an IR camera)",
                      "dialog-warning-symbolic", "Register my face", lambda: self.run_cmd(ENROL, people=True), style="suggested-action")
        for x in self.people:
            ident, name = x["identity"], x["name"]
            cams = " · ".join(f"{sp.upper()} {n}" for sp, n in sorted(x["models"].items())) or "no models"
            sub = [f"{cams} poses", f"registered {x['enrolled']}" if x["enrolled"] else "",
                   f"last unlock {x['last_seen'][:16].replace('T', ' ')}" if x["last_seen"] else "no unlock yet",
                   ("with " + ", ".join(x["conditions"])) if x["conditions"] else ""]
            ex = Adw.ExpanderRow(title=GLib.markup_escape_text(name + (" (account owner)" if x["owner"] else "")),
                                 subtitle=GLib.markup_escape_text(" · ".join(s for s in sub if s)))
            ex.add_prefix(Gtk.Image.new_from_icon_name("avatar-default-symbolic"))
            enrol = ENROL if x["owner"] else ["enroll", "--fresh", "--identity", ident]

            def sub_row(title, subtitle, label, cb, style="flat"):
                r = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
                r.add_suffix(self._button(label, cb, style)); ex.add_row(r)
            sub_row("Register again", "replaces this person's face models with a fresh guided sweep", "Register again",
                    lambda e=enrol: self.run_cmd(e, people=True))
            for c in x["conditions"]:
                sub_row(f"Condition: {c}", "extra models taken while wearing it", "Remove",
                        lambda c=c, i=ident, n=name: self.confirm(f"Remove “{c}” for {n}?", "Those extra models are deleted; the rest stay.", "Remove",
                                                                  lambda: self.run_cmd(["models", "--remove-condition", c, "--identity", i], people=True)))
            sub_row("Add a condition", "glasses, headset… — a short sweep while wearing it", "Add…",
                    lambda i=ident, n=name: self.ask_condition(n, lambda c: self.run_cmd(["enroll", "--add", c] + ([] if not i else ["--identity", i]), people=True)))
            if x["learned"]:
                sub_row("Learned models", f"{x['learned']} added automatically after confident unlocks", "Forget",
                        lambda i=ident, n=name: self.confirm(f"Forget learned models for {n}?", "Only the models added automatically are deleted; registered ones stay.", "Forget",
                                                             lambda: self.run_cmd(["models", "--forget-learned", "--identity", i], people=True)))
            if not x["owner"]:
                sub_row("Remove this person", "they can no longer unlock this login", "Remove",
                        lambda i=ident, n=name: self.confirm(f"Remove {n}?", f"All of {n}'s face models are deleted. They can no longer unlock {user}'s account.", "Remove",
                                                     lambda: self.run_cmd(["models", "--remove-identity", i], people=True)), style="destructive-action")
            else:
                sub_row("Delete all my face models", "face unlock stops working until you register again", "Delete",
                        lambda: self.confirm("Delete your face models?", "Other people registered on this login are kept. Your password keeps working.", "Delete",
                                             lambda: self.run_cmd(["models", "--remove-identity", ""], people=True)), style="destructive-action")
            g.add(ex)
        if self.people:
            self._row(g, "Register another person", "a family member or a second look — same guided window, under their name",
                      "list-add-symbolic", "Add…",
                      lambda: self.ask_text("Register another person", f"They will be able to unlock {user}'s account. Sit them in front of the camera after Continue.",
                                            "Name", lambda n: self.run_cmd(["enroll", "--identity", n], people=True),
                                            validate=lambda t: appdata.valid_name(t, user) or ("already registered" if any(t == x["name"] for x in self.people) else "")),
                      style="suggested-action")
        g = self._group(p, "Thresholds")
        self._row(g, "Recalibrate", f"calibrated {getattr(self, 'calibrated', '') or 'at registration'} · eight guided passes re-measure your real distances",
                  "view-refresh-symbolic", "Calibrate", lambda: self.run_cmd(["calibrate"]))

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

    def _queue_tune(self, key, value):
        """Record a Settings change instead of applying it immediately (collapses the per-toggle
        admin-password storm). set_selected/set_active ran before these handlers were connected, so
        only a real user change reaches here."""
        self._pending[key] = value
        n = len(self._pending)
        self._pending_row.set_title(f"{n} unsaved change{'' if n == 1 else 's'}")
        self._apply_btn.set_sensitive(True); self._discard_btn.set_sensitive(True)

    def _apply_settings(self):
        if not self._pending:
            return
        argv = ["tune"] + [f"{k}={v}" for k, v in self._pending.items()]
        self._pending = {}
        self.run_cmd(argv)                 # one pkexec; then_refresh re-renders this page

    def _settings(self, rep):
        p = self.pages["settings"]; self._clear(p)
        cfg = rep["cfg"]
        # Settings changes are collected and applied together (one `ward tune a=1 b=2 …`) so the page
        # asks for the admin password ONCE, not once per toggle. The daemon/keyring rows below are
        # single actions and stay immediate.
        self._pending = {}
        pg = self._group(p, "Unsaved changes", "Changes below are applied together in a single admin prompt.")
        self._pending_row = Adw.ActionRow(title="No unsaved changes")
        self._discard_btn = self._button("Discard", lambda: self._settings(self.report), style="flat")
        self._apply_btn = self._button("Apply", self._apply_settings, style="suggested-action")
        self._discard_btn.set_sensitive(False); self._apply_btn.set_sensitive(False)
        self._pending_row.add_suffix(self._discard_btn); self._pending_row.add_suffix(self._apply_btn)
        pg.add(self._pending_row)
        g = self._group(p, "Security", "Presets only ever tighten the gate measured at registration.")
        levels = list(polmod.LEVELS)
        dd = Gtk.DropDown.new_from_strings(levels); dd.set_valign(Gtk.Align.CENTER)
        if rep.get("policy") in levels:
            dd.set_selected(levels.index(rep["policy"]))
        dd.connect("notify::selected", lambda d, _p: self._queue_tune("policy", levels[d.get_selected()]))
        self._row(g, "Policy", polmod.describe(rep.get("policy") or "balanced"), "security-high-symbolic", suffix=dd)
        opts = ["", "convenience", "balanced", "strict", "off"]
        names = ["Same as overall", "Convenience", "Balanced", "Strict", "Password only"]
        for svc, key in (("sudo", "policy_sudo"), ("System prompts (polkit)", "policy_polkit"), ("Login screen", "policy_login"), ("Lock screen", "policy_unlock")):
            cur = cfg.get("security", {}).get(key, "") or ""
            d = Gtk.DropDown.new_from_strings(names); d.set_valign(Gtk.Align.CENTER)
            d.set_selected(opts.index(cur) if cur in opts else 0)
            d.connect("notify::selected", lambda d, _p, k=key: self._queue_tune(f"security.{k}", opts[d.get_selected()]))
            self._row(g, svc, "", suffix=d)
        g = self._group(p, "Behaviour")
        b = cfg["behaviour"]

        def switch(title, sub, key, val):
            s = Gtk.Switch(active=bool(val)); s.set_valign(Gtk.Align.CENTER)
            s.connect("notify::active", lambda w, _p: self._queue_tune(key, "true" if w.get_active() else "false"))
            self._row(g, title, sub, suffix=s)
        switch("First login uses the password", "keeps the keyring unlocking the classic way", "behaviour.skip_login", b.get("skip_login"))
        switch("Face unlock on text consoles", "Ctrl+Alt+F3 logins", "behaviour.tty_login", b.get("tty_login"))
        switch("Learn from unlocks", "add a model after a confident unlock in new conditions", "behaviour.learn", b.get("learn"))
        notes = ["accept", "all", "off"]
        d = Gtk.DropDown.new_from_strings(["After unlocks", "After every attempt", "Never"]); d.set_valign(Gtk.Align.CENTER)
        d.set_selected(notes.index(b.get("notify")) if b.get("notify") in notes else 0)
        d.connect("notify::selected", lambda d, _p: self._queue_tune("behaviour.notify", notes[d.get_selected()]))
        self._row(g, "Desktop notification", "", suffix=d)
        g = self._group(p, "Speed")
        ds = rep.get("daemon") or {"installed": False, "active": False}
        if ds["installed"]:
            sw = Gtk.Switch(active=bool(ds["active"])); sw.set_valign(Gtk.Align.CENTER)
            sw.connect("notify::active", lambda w, _p: self.run_cmd(["daemon", "enable" if w.get_active() else "disable"]))
            self._row(g, "Keep face unlock ready", "the face models stay loaded (~150 MB of memory) so an unlock starts about 1 s sooner", "power-profile-performance-symbolic", suffix=sw)
        else:
            self._row(g, "Keep face unlock ready", "not installed — run install.sh again", "power-profile-performance-symbolic")
        g = self._group(p, "Keyring", "After a face login, unlock GNOME Keyring / KWallet with your password sealed by the encrypted disk or TPM.")
        # the STATE item (enrolled / not / needs-root), not the "PAM lines were commented out" repair
        # warning — which also contains "keyring" and otherwise latches this row onto the wrong item.
        ks = next((it for s in rep["sections"] if s.key == "access" for it in s.items
                   if "keyring" in it.text and "commented out" not in it.text), None)
        known = ks is not None and "needs root" not in ks.text
        enabled = bool(ks) and ks.level == "ok"

        def disable():
            self.confirm("Disable keyring unlock?", "The sealed copy of your password is deleted.", "Disable", lambda: self.run_cmd(["keyring", "disable"]))
        if not known or not enabled:
            self._row(g, "Unlock the keyring by face", ks.text if ks else "", "dialog-password-symbolic", "Enable", self.keyring_enable)
        if not known or enabled:
            self._row(g, "Stop unlocking the keyring", "removes the sealed password", None if not known else "dialog-password-symbolic", "Disable",
                      disable, style="destructive-action" if known else "flat")

    def _advanced(self, rep):
        """By part: each part of Ward says how it is and opens to what can be done with it; then tools."""
        p = self.pages["advanced"]; self._clear(p)
        opened = self.__dict__.setdefault("_adv_open", set())        # survives the re-render after a command
        g = self._group(p, "Parts of Ward", "Open a part to test it or change it.")
        for part in advanced_parts(rep, *self._adv_recognisers()):
            if not part["rows"]:
                self._row(g, part["title"], part["state"], part["icon"]); continue
            ex = self._adv_expander(g, part["key"], part["title"], part["state"], part["icon"], opened)
            for row in part["rows"]:
                self._adv_row(ex, row, rep)
        note = daemon_note(rep.get("daemon"))
        if note:
            self._row(g, note["title"], note["sub"], "power-profile-performance-symbolic", note.get("label"),
                      lambda: self.run_cmd(["daemon", "enable"]), style="")
        g = self._group(p, "Tools")
        self._row(g, "Full check", "Goes through every part and says what to do", "utilities-terminal-symbolic", "Run",
                  lambda: self.run_cmd(["doctor"], then_refresh=False), style="")
        self._row(g, "All settings", "Every value Ward uses", "document-properties-symbolic", "Show",
                  lambda: self.run_cmd(["tune"], then_refresh=False), style="")
        ex = self._adv_expander(g, "lab", "Lab and recording", "For testing unlock rules", "utilities-system-monitor-symbolic", opened)
        frames = os.path.join(os.environ.get("WARD_ETC", "/etc/ward"), "lab", "frames")
        inside = SimpleNamespace(add=ex.add_row)
        self._row(inside, "Open the lab", "Live scores from the camera", None, "Open", lambda: self.run_cmd(["lab"], then_refresh=False), style="")
        self._row(inside, "Record camera frames", f"Saves pictures of you in {frames}", None, "Record",
                  lambda: self.run_cmd(["lab", "--record-frames", frames], then_refresh=False), style="")
        g = self._group(p, "")
        self._row(g, "Run the whole setup again", "Goes through every step. You can leave between steps", "system-run-symbolic", "Start",
                  self.start_setup_wizard, style="")

    def _adv_recognisers(self):
        """(ArcFace installed, dlib installed)"""
        try:
            from .engine import detect, recognise
            return recognise.available(), detect.dlib is not None
        except Exception:
            return False, True

    def _adv_expander(self, group, key, title, state, icon, opened):
        ex = Adw.ExpanderRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(state))
        ex.add_prefix(Gtk.Image.new_from_icon_name(icon))
        ex.set_expanded(key in opened)
        ex.connect("notify::expanded", lambda w, _p: opened.add(key) if w.get_expanded() else opened.discard(key))
        group.add(ex); return ex

    def _adv_row(self, ex, row, rep):
        """One action inside a part."""
        inside = SimpleNamespace(add=ex.add_row)
        rid = row["id"]
        if rid == "antispoof":
            sw = Gtk.Switch(active=row["on"]); sw.set_valign(Gtk.Align.CENTER)

            def toggled(s, _p):
                if s.get_active() and self._adv_busy():                                # nothing would run: do not show it on
                    s.handler_block(hid); s.set_active(False); s.handler_unblock(hid); return
                if s.get_active():
                    self.run_cmd(["antispoof", "on"]); return
                s.handler_block(hid); s.set_active(True); s.handler_unblock(hid)      # moves only once confirmed
                self.confirm("Turn off the check against photos?", photo_check_warning(rep), "Turn off",
                             lambda: self.run_cmd(["antispoof", "off"]))
            hid = sw.connect("notify::active", toggled)
            self._row(inside, row["title"], row["sub"], suffix=sw).set_activatable_widget(sw)
            return
        act = {"cameras": lambda: self.run_cmd(["setup", "--cameras-only"]), "emitter": self._adv_test_light}.get(rid) \
            or (lambda: self._adv_recogniser("arcface" if rid == "install" else rid, switching=rid != "install"))
        r = self._row(inside, row["title"], row["sub"], None, row["label"], act, style="")
        r.set_sensitive(not row.get("off"))

    def _adv_busy(self):
        if self.runner.busy:
            self._toast("Ward is still working on something. Try again in a moment")
        return self.runner.busy

    def _adv_test_light(self):
        if self._adv_busy():
            return

        def done(rc):
            if rc == 0:
                self.run_cmd(["emitter", "toggle-bench"]); return
            if rc == 2:                                  # measured, nothing to switch: not a failure
                self._toast("Ward cannot switch this light, so it stays as it is")
            self.refresh()
        self.runner.run(["emitter", "probe"], on_done=done)

    def _adv_recogniser(self, name, switching):
        """Install (if needed) and use a recogniser, after saying what it costs."""
        if self._adv_busy():
            return
        fetch = name == "arcface" and not self._adv_recognisers()[0]
        body = ("Faces registered so far stop working. Everyone must register again, and until then Ward asks for passwords. "
                if switching else "")
        if fetch:
            body += "ArcFace is downloaded first, about 16 MB. Its licence allows non-commercial use only."

        def used(rc):
            if rc == 0 and switching:
                self.people = None                       # the list on screen belongs to the other recogniser
                self._toast("Register your face again on the People page")
            self.refresh()

        def use(rc=0):
            if rc == 0:
                self.runner.run(["recogniser", "use", name], on_done=used)
            else:
                self.refresh()
        self.confirm(f"Switch to {RECOGNISERS[name]}?" if switching else f"Install {RECOGNISERS[name]}?", body.strip(),
                     ("Download and switch" if fetch else "Switch") if switching else "Download",
                     lambda: self.runner.run(["recogniser", "install", "-y"], on_done=use) if fetch else use(), destructive=False)

    def keyring_enable(self):
        self.ask_text("Unlock the keyring by face", "Your login password is verified and stored sealed (encrypted disk / TPM). It is released only after a face accept.", "",
                      lambda pw: self.run_cmd(["keyring", "enable", "--password-stdin"], stdin_text=pw), password=True)
