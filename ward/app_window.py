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
from datetime import datetime
from types import SimpleNamespace

import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import __version__, appdata, appui, attempts as att, enrolview, health, history  # noqa: E402,F401
from .app import (  # noqa: E402,F401
    CAMERA_CMDS, CONDITIONS, ENROL, PROFILE_TEXT, child_env, describe_stats, setup_steps, ward_cmd, priv_cmd, strip_ansi,
)
from .engine import config as cfgmod, pam as pammod, policy as polmod  # noqa: E402,F401
from . import appsettings as sets, peopleview as pv  # noqa: E402
from .setupflow import RECOGNISERS, SFACE_MB, STAGES, SetupFlow, advanced_parts, daemon_note, photo_check_warning  # noqa: E402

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
    return {"ok": "object-select-symbolic", "warn": "dialog-warning-symbolic", "fail": "dialog-error-symbolic"}.get(level, "dialog-information-symbolic")


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="org.ward.App")
        self.connect("activate", self.on_activate)
        self.report = None
        self.people = None                 # None = not loaded (needs admin), else appdata.people() records
        self._groups = {}

    # ---- window
    PAGES = (("overview", "Overview", "go-home-symbolic"), ("people", "People", "system-users-symbolic"),
             ("reliability", "Reliability", "object-select-symbolic"), ("settings", "Settings", "emblem-system-symbolic"),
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
            # the page reports "ready"): install, THEN switch the config to it so the embedder is live.
            name = "sface" if "sface" in fix else "arcface"
            self.runner.run(fix if "-y" in fix else [*fix, "-y"], True, None,
                            on_done=lambda rc: (self.run_cmd(["recogniser", "use", name], people=True)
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
            cw.app = True                                 # it can offer the unlock test: this window runs it
            cw.push_key = self._send_key                  # its buttons drive the privileged process
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.cam_title = Gtk.Label(xalign=0.5); self.cam_title.add_css_class("title-2"); self.cam_title.set_margin_top(12)
            self.cam_title.set_visible(not getattr(self, "split", None))      # the newer shell has it in the header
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
        """A soft opacity ramp so the page settles in instead of appearing hard (reduce-motion safe:
        Adw.TimedAnimation snaps to the end value when gtk-enable-animations is off)."""
        view = self.cam.view
        try:
            view.set_opacity(0.0)
            tgt = Adw.PropertyAnimationTarget.new(view, "opacity")
            anim = Adw.TimedAnimation.new(view, 0.0, 1.0, 260, tgt)
            anim.set_easing(Adw.Easing.EASE_OUT_CUBIC)
            self.cam._fade = anim          # keep a ref so it isn't GC'd mid-animation
            anim.play()
        except Exception:
            view.set_opacity(1.0)

    def camera_session(self, argv):
        """Run `ward enroll|calibrate --stream-ui` with administrator rights and draw its
        window here: snapshots arrive on stdout, the buttons go back as key lines on stdin,
        messages land in the console. One application, start to finish. What each button and each
        ending leads to is decided by enrolview.Session."""
        if self.runner.busy or getattr(self, "cam_proc", None) is not None:
            self.console.write("… a command is still running\n")
            self._toast("Ward is still busy with the last request. Try again in a moment")
            self._cam_report(1); return
        cw = self._camera_page()
        self._cam_argv = list(argv)
        ses = self._cam_ses = enrolview.Session()
        self.cam_title.set_label(enrolview.page_title(argv))
        cw._phase = None; cw._pending = False; cw.stage, cw.result = "card", None
        cond = next((argv[i + 1] for i, a in enumerate(argv) if a == "--add" and i + 1 < len(argv)), "")
        cw._apply({"phase": "intro", "waiting": True, "condition": cond, **({} if argv[0] == "calibrate" else {"style": "sweep"})})
        here = self.stack.get_visible_child_name() or "people"
        if here != "camera":                             # "Try again" starts from the camera page itself
            self._back_page = here
        self._go("camera", Gtk.StackTransitionType.SLIDE_LEFT)   # drill-in slides left (also locks the nav)
        self._cam_hold(True)
        self._coach_fade_in()                                    # the page settles in, not a hard pop
        self.console.write(f"$ {'🔑 ' if not ROOT else ''}ward {' '.join(argv)}\n")
        appui._set_pill(self.console.state, "running", "accent")
        try:
            proc = subprocess.Popen(priv_cmd(argv + ["--stream-ui"]), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, env=child_env(), bufsize=1)
        except OSError as e:
            self.console.write(f"cannot start: {e}\n"); self._camera_done(1, ses); return
        self.cam_proc = proc
        from . import display as dispmod
        state = {"pending": False}

        def apply(snap):
            state["pending"] = False
            if ses is self._cam_ses and ses.stage in ("live", "closing") and not ses.left:
                ses.snapshot(snap)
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
            last = None
            for line in proc.stdout:
                if rec_f is not None:
                    try:
                        rec_f.write(line if line.endswith("\n") else line + "\n"); rec_f.flush()
                    except (OSError, ValueError):
                        pass
                snap = dispmod.decode_snapshot(line)
                if not snap or snap.get("phase") == "closed":
                    continue
                if not state["pending"] or snap.get("phase") != last:      # drop frames, never a change of phase
                    state["pending"] = True
                    GLib.idle_add(apply, snap, priority=GLib.PRIORITY_HIGH_IDLE)
                last = snap.get("phase")

        def read_err():
            for line in proc.stderr:
                GLib.idle_add(self.console.write, strip_ansi(line))
            rc = proc.wait()
            out.join(timeout=2.0)                        # its last picture says whether the face was saved
            GLib.idle_add(self._camera_done, rc, ses)
        out = threading.Thread(target=read_out, daemon=True); out.start()
        threading.Thread(target=read_err, daemon=True).start()

    def _cam_hold(self, on):
        """In a narrow window the page list replaces the page, and it is locked during a camera session:
        keep this page in front and take the header's back arrow away (the wizard keeps it away too)."""
        if getattr(self, "split", None):
            self.split.set_show_content(True)
            self._content_page.set_can_pop(not on)

    def _send_key(self, k):
        """A button on the camera page (or a key name) was pressed."""
        ses = getattr(self, "_cam_ses", None)
        if ses is not None:
            self._cam_do(ses.press(k))

    def _cam_do(self, todo):
        """Carry out what enrolview.Session answered."""
        ses, cw = self._cam_ses, self.cam
        for what in todo:
            if what.startswith("send:"):
                proc = getattr(self, "cam_proc", None)
                try:
                    if proc is not None:
                        proc.stdin.write(what[5:] + "\n"); proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass                                 # it is ending already: _camera_done follows
            elif what == "card":
                cw.stage, cw.result = ses.view, ses.result
                cw._apply(dict(ses.last, frame=None))
            elif what == "test":
                self.test_unlock(lambda rc, out, ses=ses: ses is self._cam_ses and self._cam_do(ses.tested(rc, out)))
            elif what == "retry":
                self.camera_session(self._cam_argv)
            elif what == "leave":
                self._cam_hold(getattr(self, "_back_page", "") == "setup")
                self._go(getattr(self, "_back_page", "people"), Gtk.StackTransitionType.SLIDE_RIGHT)
                self.refresh(people=ses.registered)
                self._cam_report(ses.code)

    def _cam_report(self, rc):
        """Tell the setup wizard, if it asked for this camera session, how it ended: once, whatever happened."""
        then, self._cam_then = getattr(self, "_cam_then", None), None
        if then is not None:
            then(rc)

    def _toast(self, text):
        """A transient banner over the whole window (survives page changes)."""
        try:
            self.toast.add_toast(Adw.Toast(title=text))
        except Exception:
            pass

    def _camera_done(self, rc, ses):
        """The capture process ended and the camera is free."""
        self.cam_proc = None
        if rc in (126, 127) and not ROOT:
            self.console.write("administrator authorisation was cancelled or refused\n")
            self._toast("Nothing was changed: the administrator prompt was closed")
        appui._set_pill(self.console.state, "done" if rc == 0 else f"exit {rc}", "ok" if rc == 0 else "warn")
        if ses is self._cam_ses:
            self._cam_do(ses.exited(rc))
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
            if rk in RECOGNISERS:
                rep["embedder_ok"] = self._adv_recognisers()[rk]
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
            name, cls = {"ok": ("object-select-symbolic", "success"), "warn": ("dialog-warning-symbolic", "warning"),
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

    # ---- overview and reliability (what they say comes from history.py and reasons.py)
    def _strip(self, rows, height, grow=True):
        """One bar per attempt, oldest first. A failure is taller as well as red, so colour is not the only cue."""
        now = datetime.now()
        box = Gtk.Box(accessible_role=Gtk.AccessibleRole.IMG, spacing=2, homogeneous=grow, valign=Gtk.Align.CENTER)
        for r in rows:
            t = Gtk.Box(valign=Gtk.Align.END); t.add_css_class("fu-tick")
            t.set_size_request(-1 if grow else 6, int(height * 0.55) if r["accepted"] else height)
            if not r["accepted"]:
                t.add_css_class("failed")
            t.set_tooltip_text(f"{history.cap(history.when(r, now))}: {history.outcome(r)}")
            box.append(t)
        box.update_property([Gtk.AccessibleProperty.LABEL], [history.strip_text(rows, now)])
        return box

    def _text(self, text, *classes, wrap=True):
        lb = Gtk.Label(label=text, xalign=0, wrap=wrap)
        for c in classes:
            lb.add_css_class(c)
        return lb

    def _count(self, text):
        lb = self._text(text, "numeric", wrap=False); lb.set_width_chars(8); lb.set_xalign(1); return lb

    def _log_row(self, group):
        self._row(group, "Ward cannot read its record of attempts", f"Your account may not open {cfgmod.LOG_PATH}. Join the group that owns it "
                  "(adm or wheel), then log out and in again. Face unlock itself is not affected.", "dialog-warning-symbolic")

    def _help_fix(self, fix):
        """A cause's fix button. run_fix() handles the special cases; two more are known from Advanced."""
        argv = list(fix)
        if argv[:1] == ["setup"]:
            return self.run_cmd(argv)                    # only the camera search, not the whole wizard
        if argv == ["emitter", "probe"]:                 # find the light's switch, then time it
            self.runner.run(argv, on_done=lambda rc: self.run_cmd(["emitter", "toggle-bench"]) if rc == 0 else self.refresh())
            return
        self.run_fix(argv)

    def _overview(self, rep):
        p = self.pages["overview"]; self._clear(p)
        now = datetime.now()
        on = bool(rep.get("pam"))
        rows = history.of_user(rep["rows"], rep["user"])
        known = history.registered(rep, self.people, rows)
        other = history.saved_for(rep, self.people, rows)
        if other:
            known = False
            self._saved_for_other(p, rep, other, history.saved_store(rep, self.people, rows))
        setup = known is False or (not on and known is None)
        if setup and not other:                                    # not set up yet → lead straight into the guided wizard
            g = self._group(p, "Get started", "Nobody is registered yet, so every prompt asks for the password." if on else
                            "Set up face unlock in a few guided steps, right here in this window.")
            self._row(g, "Set up Ward", "Find the cameras, register your face, then turn face unlock on.", "system-run-symbolic",
                      "Start setup", self.start_setup_wizard, style="suggested-action")
        g = self._group(p, "")
        sw = Gtk.Switch(active=on); sw.set_valign(Gtk.Align.CENTER)

        def toggled(s, _p):
            if s.get_active():
                # never enable PAM with nobody enrolled — route through the wizard, which registers first
                if self.people is not None and not any(x["owner"] and x["models"] for x in self.people):
                    s.handler_block(hid); s.set_active(False); s.handler_unblock(hid)
                    self.start_setup_wizard(); return
                self.run_cmd(["pam", "enable"]); return
            s.handler_block(hid); s.set_active(True); s.handler_unblock(hid)   # only flips once confirmed
            self.confirm("Turn face unlock off?", "Login, sudo and admin prompts will ask for your password only. Registered faces are kept.", "Turn off",
                         lambda: self.run_cmd(["pam", "disable"]))
        hid = sw.connect("notify::active", toggled)
        # while off, the switch works only once a face is registered (a quick way back on);
        # before that the 'Start setup' card above is the single entry point
        if not on and known is not True:
            sw.set_sensitive(False)
            sw.set_tooltip_text("Register a face first, with “Set up Ward” above")
        self._row(g, "Face unlock is on" if on else "Face unlock is off",
                  "Your password always works too." if on else "Every prompt asks for your password.", "avatar-default-symbolic", suffix=sw)
        self._overview_places(p, rep, rows, on, known, now)
        self._overview_todo(p, rep, on, setup)

    def _saved_for_other(self, p, rep, other, saved):
        """Faces are saved, but the recogniser in use cannot read them: going back needs no new registration."""
        from .engine import recognise
        now, was = RECOGNISERS.get(rep.get("recogniser"), "the new recogniser"), RECOGNISERS[other]
        # only when that recogniser, in the version installed now, really reads the saved faces
        back = other != rep.get("recogniser") and self._adv_recognisers().get(other) and saved == recognise.store_name(other)
        if other == rep.get("recogniser"):
            g = self._group(p, "Register your face again", f"Your face was saved with another version of {now}, which this one cannot read. "
                            "Until then, every prompt asks for the password.")
        elif not back:
            g = self._group(p, "Register your face again", f"Your face was saved for {was}, and Ward now uses {now}, which cannot read it. "
                            "Until then, every prompt asks for the password.")
        else:
            g = self._group(p, "Your face needs a decision", f"Your face was saved for {was}, and Ward now uses {now}, which cannot read it. "
                            "Until you choose, every prompt asks for the password.")
        if back:
            self._row(g, f"Go back to {was}", "Your saved face works again right away", "edit-undo-symbolic", f"Use {was}",
                      lambda: self._quiet_cmd(["recogniser", "use", other], f"Ward uses {was} again", people=True), style="suggested-action")
        self._row(g, f"Keep {now}", "Register again. This replaces the saved face", "avatar-default-symbolic", "Register",
                  lambda: self.confirm("Register your face again?", f"This replaces the face saved for {was}. Nothing is deleted if you stop before the end.", "Register",
                                       lambda: self._people_camera(ENROL), destructive=False))

    def _overview_places(self, p, rep, rows, on, known, now):
        real = history.visits(rows)[-history.WINDOW:]
        locked = history.log_problem(cfgmod.LOG_PATH)
        if not real and not locked and (not on or known is False):
            return                                   # nothing to report and nowhere it could work yet
        n = len(real)
        counts = f"Counts are from your last {history.count_of(n, 'attempt')}."
        bars = f"Bars show the last {history.STRIP} in each place; a tall red bar is a failure." if n > history.STRIP else "A tall red bar is a failure."
        desc = "" if locked else f"Face unlock is off now. {counts}" if not on else \
            "Lock your screen and unlock it with your face, or use Test unlock." if not n else \
            counts if all(r["accepted"] for r in real) else f"{counts} {bars}"
        g = self._group(p, "Where you use it", desc)
        if on and known is not False and hasattr(g, "set_header_suffix"):      # libadwaita 1.1
            test = self._button("Test unlock", self.test_unlock, style=""); test.set_margin_start(12); g.set_header_suffix(test)
        if locked:
            self._log_row(g)
        for c in history.place_cards(rows, rep["cfg"], history.screens_here(), now):
            if locked and not c.password_only:
                continue
            r = self._row(g, c.place.title, "\n".join(c.lines), c.place.icon,
                          "Change" if c.password_only else None, lambda: self.stack.set_visible_child_name("settings"))
            if c.attempts and not c.password_only:
                r.add_suffix(self._strip(c.recent, 24, grow=False)); r.add_suffix(self._count(f"{c.accepted} of {c.attempts}"))

    def _overview_todo(self, p, rep, on, setup):
        """What would make face unlock better, then every check. Left out here: what another row of this
        page already says (the setup card, the switch, the counts per place)."""
        done = ("setup", "enroll", "pam", "emitter", "antispoof", "recogniser", "keyring") if setup else () if on else ("pam",)
        todo, said = [], {}                              # said: fix → its row; two checks can ask for the same one
        for s in rep["sections"]:
            for it in s.items:
                key = tuple(it.fix) if it.fix else it.text
                if it.level not in ("warn", "fail") or s.key == "attempts" or (it.fix and it.fix[0] in done and it.fix[1:] != ["repair"]):
                    continue
                if key in said:
                    said[key][2] = f"{said[key][2]} {it.detail}".strip()
                    continue
                said[key] = [s, it, it.detail]; todo.append(said[key])
        todo.sort(key=lambda x: x[1].level != "fail")    # broken first; the sort keeps the rest in order
        g = self._group(p, "Make it better") if todo else None
        for i, (s, it, detail) in enumerate(todo):
            r = self._row(g, it.text, detail or s.title, level_icon(it.level), (it.fix_label or "Fix") if it.fix else None,
                      (lambda fix=it.fix: self._help_fix(fix) if fix[0] == "emitter" else self.run_fix(fix)) if it.fix else None,
                      style="flat" if i or setup else "suggested-action")
            if hasattr(r, "set_subtitle_lines"):
                r.set_subtitle_lines(0)                  # a narrow window must not cut the explanation
        g = self._group(p, "")
        bad = health.problems(rep)
        ex = Adw.ExpanderRow(title="All checks", subtitle=history.count_of(sum(len(s.items) for s in rep["sections"]), "item") + ", "
                             + ("nothing needs attention" if not bad else f"{bad} need{'s' if bad == 1 else ''} attention"))
        for s in rep["sections"]:
            for it in s.items:
                r = Adw.ActionRow(title=GLib.markup_escape_text(it.text), subtitle=GLib.markup_escape_text(s.title + (f": {it.detail}" if it.detail else "")))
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
        other = history.saved_for(rep, self.people, history.of_user(rep["rows"], user))
        key = repr((other, user, people, uses, getattr(self, "calibrated", ""), GLib.DateTime.new_now_local().format("%F")))
        if self._groups.get(p) and getattr(self, "_people_key", None) == key:
            return
        self._people_key = key
        focus = self.win.get_focus()
        had_focus = focus is not None and focus.is_ancestor(p)
        self._clear(p)
        if other:
            self._saved_for_other(p, rep, other, history.saved_store(rep, self.people, history.of_user(rep["rows"], user))); return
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
        now = datetime.now()
        mine = history.of_user(rep["rows"], rep["user"])
        rows = history.tried(mine)[-history.WINDOW:]
        g = self._group(p, "")
        if history.log_problem(cfgmod.LOG_PATH):
            self._log_row(g)
        else:
            g.add(self._reliability_card(rows, now))
        if rows:
            self._reliability_causes(p, rows, rep["cfg"], now)
            g = self._group(p, "Where it works", "Attempts that unlocked, by light and by place.")
            for x in history.rates(rows, rep["cfg"]):
                r = self._row(g, x.title, x.note, x.icon)
                bar = Gtk.ProgressBar(fraction=x.fraction, valign=Gtk.Align.CENTER); bar.add_css_class("fu-rate"); bar.set_size_request(120, -1)
                bar.update_property([Gtk.AccessibleProperty.LABEL], [f"{x.title}: {x.text} attempts unlocked"])
                r.add_suffix(bar); r.add_suffix(self._count(x.text))
            found = history.notes(rows, rep["cfg"])
            g = self._group(p, "Also worth knowing") if found else None
            for title, detail, fix in found:
                self._row(g, title, detail, "dialog-information-symbolic", fix.button if fix else None,
                          (lambda f=fix: self._help_fix(f.argv)) if fix else None)
        if mine:
            g = self._group(p, "")
            self._row(g, "All attempts", "Every attempt with its time and place.", "document-open-recent-symbolic", "Show", self._show_attempts)
        if getattr(self, "attempts_page", None) is not None:
            self._attempts(rep)

    def _reliability_card(self, rows, now):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for c in ("card", "fu-panel"):
            card.add_css_class(c)
        title, text = history.headline(rows)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        words.append(self._text(title, "title-2"))
        if text:
            words.append(self._text(text))
        head = Gtk.Box(spacing=12); head.append(words); head.append(self._button("Test unlock", self.test_unlock, style="")); card.append(head)
        if not rows:
            return card
        few = len(rows) < 20                             # full-width bars would be huge blocks
        strip = self._strip(rows, 36, grow=not few)
        if few:
            strip.set_halign(Gtk.Align.START)
        card.append(strip)
        key = Gtk.Box(spacing=18)
        for word, h in (("Unlocked", 12), ("Failed", 18)):
            k = Gtk.Box(spacing=6); t = Gtk.Box(valign=Gtk.Align.CENTER); t.add_css_class("fu-tick"); t.set_size_request(6, h)
            if h > 12:
                t.add_css_class("failed")
            k.append(t); k.append(self._text(word, "caption", "dim-label", wrap=False)); key.append(k)
        if few:
            card.append(key); return card
        foot = Gtk.CenterBox()
        foot.set_start_widget(self._text(history.cap(history.day(rows[0], now)), "caption", "dim-label", wrap=False))
        foot.set_center_widget(key)
        foot.set_end_widget(self._text(history.cap(history.day(rows[-1], now)), "caption", "dim-label", wrap=False))
        card.append(foot)
        return card

    def _reliability_causes(self, p, rows, cfg, now):
        found = history.causes(rows, cfg, now)
        g = self._group(p, "Why it failed", "Most common first." if len(found) > 1 else "")
        if not found:
            self._row(g, "No failures", f"Nothing to fix in your last {history.count_of(len(rows), 'attempt')}.", "object-select-symbolic")
        for i, c in enumerate(found):
            ex = Adw.ExpanderRow(title=GLib.markup_escape_text(c.title), subtitle=GLib.markup_escape_text(c.subtitle))
            ex.add_prefix(Gtk.Image.new_from_icon_name("dialog-error-symbolic"))

            def line(title, subtitle, icon, fix=None, style="flat", ex=ex):
                r = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
                r.add_prefix(Gtk.Image.new_from_icon_name(icon))
                if fix:
                    b = self._button(fix.button, lambda: self._help_fix(fix.argv), style, about=title); r.add_suffix(b); r.set_activatable_widget(b)
                ex.add_row(r)
            if c.advice:
                line("Why your face cannot work there" if c.hopeless else "What helps right away", c.advice, "dialog-information-symbolic")
            for n, f in enumerate(c.fixes):
                line(f.title, f.detail, "emblem-system-symbolic", f, "flat" if i or n else "suggested-action")
            line("When it happened", history.happened(c.rows, now), "x-office-calendar-symbolic")
            ex.set_expanded(i == 0)
            g.add(ex)

    def _show_attempts(self):
        if getattr(self, "attempts_page", None) is None:
            self.attempts_page = Adw.PreferencesPage(); self.attempts_page.set_margin_top(6)
            self.stack.add_named(self.attempts_page, "attempts"); self._titles["attempts"] = "All attempts"
        self._attempts_shown = 100
        self._attempts(self.report)
        self.stack.set_visible_child_name("attempts")
        self._attempts_back.grab_focus()

    def _attempts(self, rep):
        """Every attempt in the part of the log that was read, newest first, grouped by day."""
        p = self.attempts_page; self._clear(p)
        now = datetime.now()
        rows = history.of_user(rep["rows"], rep["user"])
        g = self._group(p, "")
        back = self._attempts_back = self._button("Back to Reliability", lambda: self.stack.set_visible_child_name("reliability"), style="flat")
        back.set_child(Adw.ButtonContent(icon_name="go-previous-symbolic", label="Back to Reliability"))
        back.set_halign(Gtk.Align.START); g.add(back)
        if not rows:
            self._row(g, "No attempts yet", "")
        for title, mine in history.by_day(rows[-self._attempts_shown:], now):
            g = self._group(p, title)
            for r in mine:
                icon = "object-select-symbolic" if r["accepted"] else "dialog-information-symbolic" if r["reason"] in history.reasons.NOT_TRIED else "dialog-error-symbolic"
                row = self._row(g, *history.attempt_text(r), icon)
                detail = history.readings(r)
                if detail:
                    row.set_tooltip_text(detail)

        def more():
            self._attempts_shown += 100; self._attempts(self.report)
        g = self._group(p, "")
        if len(rows) > self._attempts_shown:
            self._row(g, "Older attempts", f"{len(rows) - self._attempts_shown} more.", "document-open-recent-symbolic", "Show more", more)
        elif len(rep["rows"]) >= 500:                    # refresh() reads that many
            self._row(g, "That is all this window shows", "For older attempts, run “ward log” in a terminal.", "utilities-terminal-symbolic")

    def test_unlock(self, on_done=None):
        """One real attempt, logged like any other. With `on_done` (the finished card of the camera page)
        the outcome goes there instead of opening the console: on_done(exit code or None, output)."""
        if on_done is None:
            return self.run_cmd(["auth", "-v"])

        def done(rc, out):
            if rc == 0:                                  # a failed read is written there by the runner itself
                self.console.write(strip_ansi(out))
            on_done(rc, strip_ansi(out))
        if not self.runner.run(["auth", "-v"], capture=True, on_done=done):
            on_done(None, "")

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
        """By part: each part of Ward says how it is and opens to what can be done with it; then tools."""
        p = self.pages["advanced"]; self._clear(p)
        opened = self.__dict__.setdefault("_adv_open", set())        # survives the re-render after a command
        g = self._group(p, "Parts of Ward", "Open a part to test it or change it.")
        for part in advanced_parts(rep, **self._adv_recognisers()):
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
        ex = self._adv_expander(g, "lab", "Lab and recording", "For testing unlock rules", "media-record-symbolic", opened)
        frames = os.path.join(os.environ.get("WARD_ETC", "/etc/ward"), "lab", "frames")
        inside = SimpleNamespace(add=ex.add_row)
        self._row(inside, "Open the lab", "Live scores from the camera", None, "Open", lambda: self.run_cmd(["lab"], then_refresh=False), style="")
        self._row(inside, "Record camera frames", f"Saves pictures of you in {frames}", None, "Record",
                  lambda: self.run_cmd(["lab", "--record-frames", frames], then_refresh=False), style="")
        g = self._group(p, "")
        self._row(g, "Run the whole setup again", "Goes through every step. You can leave between steps", "system-run-symbolic", "Start",
                  self.start_setup_wizard, style="")

    def _adv_recognisers(self):
        """{recogniser: is it installed}"""
        try:
            from .engine import detect, recognise
            return {"arcface": recognise.available(), "dlib": detect.dlib is not None, "sface": recognise.sface_available()}
        except Exception:
            return {"arcface": False, "dlib": True, "sface": False}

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
            or (lambda: self._adv_recogniser({"install": "arcface", "install-sface": "sface"}.get(rid, rid), switching=not rid.startswith("install")))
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
        fetch = name != "dlib" and not self._adv_recognisers()[name]
        body = ("Faces registered so far stop working. Everyone must register again, and until then Ward asks for passwords. "
                if switching else "")
        if fetch:
            body += ("ArcFace is downloaded first, about 16 MB. Its licence allows non-commercial use only." if name == "arcface" else
                     f"SFace is downloaded first, about {SFACE_MB} MB.")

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
                     lambda: self.runner.run(["recogniser", "install", *(["sface"] if name == "sface" else []), "-y"], on_done=use) if fetch else use(), destructive=False)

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
