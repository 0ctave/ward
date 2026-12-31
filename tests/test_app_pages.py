"""The People and Settings pages, clicked through: real GTK widgets, a scripted command runner.

Opens windows, so it only runs when asked to, on a display nobody is looking at:

    xvfb-run env -u WAYLAND_DISPLAY GDK_BACKEND=x11 WARD_UI_TESTS=1 python3 -m unittest tests.test_app_pages
"""
import copy
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

try:
    if os.environ.get("WARD_UI_TESTS") != "1":
        raise ImportError("opens windows: set WARD_UI_TESTS=1 on a virtual display")
    from tools import ui_people_settings as ui
    from ward import app_window as aw, appsettings as sets
    from gi.repository import Adw, GLib, Gtk
    Adw.init()
    WHY = ""
except (ImportError, ValueError) as e:
    WHY = str(e)


class FakeRunner:
    """Records what would have run; the test decides when and how each command ends."""

    def __init__(self):
        self.calls, self.cb, self.foreign = [], None, False

    @property
    def busy(self):
        return self.foreign or self.cb is not None

    def run(self, argv, privileged=True, stdin_text=None, on_done=None, capture=False):
        assert not self.busy
        self.calls.append(argv); self.cb = on_done; self.capture = capture; self.stdin = stdin_text
        return True

    def end(self, rc=0):
        cb, self.cb = self.cb, None; cb(rc, "")


def spin(s=0.05):
    end = time.monotonic() + s
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)


@unittest.skipIf(WHY, WHY)
class Pages(unittest.TestCase):
    def app(self, key="settings", people=None, **sec):
        a = ui._open(key, ui._report(**sec), people); a.runner = FakeRunner(); a.asked = []
        a.confirm = lambda h, b, label, cb, destructive=True: a.asked.append((h, b, cb))
        a._settings_ask = lambda ch, low: a.asked.append((ch, low, lambda: aw.App._queue_tune(a, ch)))
        a.reads = 0

        def refresh(people=False):
            a.reads += 1
        a.refresh = refresh
        spin()
        self.addCleanup(a.win.destroy)
        return a

    def sel(self, a, key, value, options):
        a._set_w[key].set_selected([v for v, _l in options].index(value))

    def test_one_change_saves_quietly_and_undoes(self):
        a = self.app()
        self.sel(a, sets.NOTIFY, "off", sets.NOTIFY_OPTIONS)
        self.assertEqual(a.runner.calls, [["tune", "behaviour.notify=off"]]); self.assertTrue(a.runner.capture)
        a.runner.end(0)
        self.assertFalse(a.console_btn.get_active()); self.assertEqual(a.reads, 1)
        self.assertEqual(a._set_toast.get_title(), "Desktop notification: never. Saved.")
        spin()
        a.win.activate_action("win.settings-undo", None)
        self.assertEqual(a.runner.calls[-1], ["tune", "behaviour.notify=accept"])
        self.assertEqual(a._set_w[sets.NOTIFY].get_selected(), 0)
        a.runner.end(0)
        self.assertIn("Put back", a._set_toast.get_title()); self.assertIsNone(a._set_toast.get_button_label())
        self.assertEqual(len(a.runner.calls), 2)

    def test_refused_prompt_puts_every_control_back(self):
        a = self.app()
        a._set_w[sets.LEARN].set_active(False); a._set_w[sets.SKIP].set_active(True)
        self.assertEqual(len(a.runner.calls), 1)                      # the second click waits
        a.runner.end(126); spin()
        self.assertEqual(len(a.runner.calls), 1)                      # no loop, no second prompt
        self.assertTrue(a._set_w[sets.LEARN].get_active()); self.assertFalse(a._set_w[sets.SKIP].get_active())
        self.assertIn("Not saved", a._set_toast.get_title())

    def test_rapid_clicks_are_merged(self):
        a = self.app()
        a._set_w["convenience"].set_active(True)
        for on in (False, True, False):
            a._set_w[sets.LEARN].set_active(on)
        a._set_w["strict"].set_active(True)
        a.runner.end(0)
        self.assertEqual(a.runner.calls, [["tune", "policy=convenience"], ["tune", "behaviour.learn=false", "policy=strict"]])
        a.runner.end(0); self.assertEqual(a.reads, 1); self.assertTrue(a._set_w["strict"].get_active())

    def test_waits_for_another_command(self):
        a = self.app(); a.runner.foreign = True
        a._set_w[sets.LEARN].set_active(False); spin(1.3)
        self.assertEqual(a.runner.calls, []); self.assertIn("Another command", a._set_toast.get_title())
        self.assertIn("Not saved yet", a._set_w["levels"].get_description())          # said for as long as it is true
        self.assertFalse(a._set_w[sets.LEARN].get_active()); self.assertTrue(a._settings_closing()); self.assertEqual(len(a.asked), 1)
        a.runner.foreign = False; spin(0.4)
        self.assertEqual(a.runner.calls, [["tune", "behaviour.learn=false"]])
        self.assertNotIn("Not saved yet", a._set_w["levels"].get_description())

    def test_no_undo_while_a_later_click_is_being_saved(self):
        """Undoing the first of two merged writes could leave sudo at a level nobody picked."""
        a = self.app(policy_sudo="", policy_polkit="")
        a._set_w["admin"].set_active(True); a._set_w["convenience"].set_active(True)
        a.runner.end(0); self.assertIsNone(a._set_toast.get_button_label()); self.assertIsNone(a._set_undo)
        a.runner.end(0); self.assertEqual(a._set_undo, {"policy": "balanced"})

    def test_a_failed_command_reads_the_file_again(self):
        a = self.app(); a._set_w["strict"].set_active(True); a.runner.end(1)
        self.assertEqual(a.reads, 1); self.assertNotIn("Nothing was changed", a._set_toast.get_title())

    def test_an_older_read_that_ends_late(self):
        a = self.app(); old = dict(copy.deepcopy(a.report), began=time.monotonic())
        self.sel(a, "sudo", "balanced", sets.LEVEL_OPTIONS); a.asked[0][2](); a.runner.end(0)
        new = copy.deepcopy(a.report); new["cfg"]["security"]["policy_sudo"] = "balanced"
        a.render(dict(new, began=time.monotonic())); a.render(old); spin()
        self.assertEqual(sets.LEVEL_OPTIONS[a._set_w["sudo"].get_selected()][0], "balanced"); self.assertFalse(a._set_w["admin"].get_active())

    def test_the_question_itself(self):
        a = self.app(); del a._settings_ask
        def ask():
            before = set(Gtk.Window.list_toplevels()); a._set_w["admin"].set_active(False)
            return next(w for w in Gtk.Window.list_toplevels() if w not in before)
        d = ask(); self.assertEqual((d.get_default_response(), d.get_close_response(), d.get_modal()), ("cancel", "cancel", True))
        d.response("cancel"); spin(); self.assertEqual(a.runner.calls, []); self.assertTrue(a._set_w["admin"].get_active())
        d = ask(); rep = copy.deepcopy(a.report); rep["cfg"]["security"]["policy"] = "convenience"; a._settings(rep)
        before = set(Gtk.Window.list_toplevels()); d.response("ok"); spin()
        self.assertEqual(a.runner.calls, [])                                     # "balanced" was agreed, not this
        d2 = next(w for w in Gtk.Window.list_toplevels() if w not in before)
        self.assertIn("convenience", d2.get_body()); d2.response("ok"); spin()
        self.assertEqual(a.runner.calls, [["tune", "security.policy_sudo=", "security.policy_polkit="]])

    def test_strict_off_asks_first(self):
        a = self.app()
        a._set_w["admin"].set_active(False)
        self.assertTrue(a._set_w["admin"].get_active()); self.assertEqual(a.runner.calls, []); self.assertEqual(len(a.asked), 1)
        a.asked[0][2]()
        self.assertEqual(a.runner.calls, [["tune", "security.policy_sudo=", "security.policy_polkit="]])
        self.assertFalse(a._set_w["admin"].get_active())
        a.runner.end(127); self.assertTrue(a._set_w["admin"].get_active())

    def test_place_dropdown_lowering_sudo_asks_too(self):
        a = self.app()
        self.sel(a, "sudo", "balanced", sets.LEVEL_OPTIONS)
        self.assertEqual((a.runner.calls, len(a.asked)), ([], 1))
        self.assertEqual(sets.LEVEL_OPTIONS[a._set_w["sudo"].get_selected()][0], "strict")
        self.sel(a, "login", "strict", sets.LEVEL_OPTIONS)
        self.assertEqual(a.runner.calls, [["tune", "security.policy_login=strict", "security.policy_unlock=strict"]])

    def test_refresh_keeps_focus_and_open_row(self):
        a = self.app()
        a._set_w["places"].set_expanded(True); a._set_w["admin"].grab_focus(); spin()
        sw = a._set_w["admin"]
        a.render(copy.deepcopy(a.report)); spin()
        self.assertIs(a._set_w["admin"], sw); self.assertTrue(sw.is_focus()); self.assertTrue(a._set_w["places"].get_expanded())
        rep = copy.deepcopy(a.report); rep["cfg"]["security"]["policy_login"] = "strict"      # the rows split: a rebuild
        a._settings(rep); spin()
        self.assertIsNot(a._set_w["admin"], sw); self.assertTrue(a._set_w["admin"].is_focus()); self.assertTrue(a._set_w["places"].get_expanded())
        self.assertEqual(a.runner.calls, [])

    def test_password_only_everywhere_picks_nothing(self):
        a = self.app(policy="off", policy_sudo="", policy_polkit="")
        self.assertFalse(any(a._set_w[lv].get_active() for lv in ("convenience", "balanced", "strict")))
        a._set_w["balanced"].set_active(True)
        self.assertEqual(a.runner.calls, [["tune", "policy=balanced", "security.policy_sudo=strict", "security.policy_polkit=strict"]])

    def test_keyring_password_goes_to_stdin_only(self):
        a = self.app(); a._set_w[sets.LEARN].set_active(False)
        a.ask_text = lambda *x, **k: x[3]("s3cret"); a.keyring_enable()
        a.runner.end(0)
        self.assertEqual(a.runner.calls[-1], ["keyring", "enable", "--password-stdin"]); self.assertEqual(a.runner.stdin, "s3cret")
        a.runner.end(1); self.assertEqual(a._set_toast.get_button_label(), "Details")

    def test_the_real_runner(self):
        from unittest import mock
        a = self.app(); a.runner = aw.Runner(a.console, on_start=lambda: a.console_btn.set_active(True))
        for script, saved in (("exit 126", False), ("echo done", True), ("echo no >&2; exit 1", False)):
            with mock.patch.object(aw, "priv_cmd", lambda argv, s=script: ["sh", "-c", s]):
                before = a._set_w[sets.LEARN].get_active(); a._set_w[sets.LEARN].set_active(not before)
                for _ in range(40):
                    spin()
                    if a._changes().running is None:
                        break
            self.assertEqual(a._set_w[sets.LEARN].get_active(), (not before) if saved else before, script)
            self.assertFalse(a.console_btn.get_active()); self.assertEqual("Saved." in a._set_toast.get_title(), saved)

    def test_old_libadwaita_shell_and_dialogs(self):
        from unittest import mock
        with mock.patch.object(aw, "adw_at_least", lambda minor: False):
            rep = ui._report(); a = ui._Mock(); a.set_flags(1 << 5); a.register(None); a.on_activate(); a.report = rep
            self.addCleanup(a.win.destroy)
            a.people = [ui.ALEX, ui.SAM]; a._people(rep); a._settings(rep); got = []
            before = set(Gtk.Window.list_toplevels()); a.ask_condition("Alex", got.append, ["glasses"]); a._keyring_manage()
            new = [w for w in Gtk.Window.list_toplevels() if w not in before]
            self.assertEqual({type(w).__name__ for w in new}, {"_Dialog"}); self.assertEqual(len(new), 2)
            next(w for w in new if "look" in w.get_title())._respond("ok"); self.assertEqual(got, ["sunglasses"])      # not the one already stored
            for w in new:
                w.destroy()

    # -- people
    def flow(self, a):
        def find(w):
            while w is not None:
                if isinstance(w, Gtk.FlowBox):
                    return w
                hit = find(w.get_first_child())
                if hit:
                    return hit
                w = w.get_next_sibling()
        return find(a.pages["people"].get_first_child())

    def test_pick_and_delete_the_selected_person(self):
        a = self.app("people", [ui.ALEX, ui.SAM])
        f = self.flow(a); f.select_child(f.get_child_at_index(1)); spin()
        self.assertEqual(a._who, "Sam"); self.assertEqual(a._who_groups[0].get_title(), "Looks Ward knows for Sam")
        self.assertEqual(len(a._groups[a.pages["people"]]), 4)
        a._people(a.report); self.assertIs(self.flow(a), f)            # nothing changed: nothing rebuilt
        a._quiet_cmd(["models", "--remove-identity", "Sam"], "gone", people=True); a.runner.end(0); spin()
        self.assertEqual(a._who_groups[0].get_title(), "Looks Ward knows for Alex")
        self.assertFalse(a.console_btn.get_active())

    def test_arrow_keys_reach_the_tiles(self):
        a = self.app("people", [ui.ALEX, ui.SAM])
        f = self.flow(a); f.child_focus(Gtk.DirectionType.TAB_FORWARD); spin()
        f.emit("move-cursor", Gtk.MovementStep.VISUAL_POSITIONS, 1, False, False); spin()
        self.assertEqual(a._who, "Sam"); self.assertTrue(f.get_child_at_index(1).is_focus())

    def test_camera_actions_say_when_busy(self):
        a = self.app("people", [ui.ALEX, ui.SAM]); said = []; a._toast = said.append; a.runner.foreign = True
        a._people_camera(["calibrate"]); self.assertEqual(len(said), 1)


@unittest.skipIf(WHY, WHY)
class SavedForAnotherRecogniser(unittest.TestCase):
    def test_go_back(self):
        """The one button that makes the saved face work again runs the switch, on both pages."""
        from tools import ui_home
        for build in (ui_home.overview_other, ui_home.people_other):
            build(); app = ui_home._keep[-1]; app.runner = r = FakeRunner()
            app.confirm = lambda *a, **k: self.fail("going back loses nothing: no question")
            todo, found = [app.stack.get_visible_child()], []
            while todo:
                w = todo.pop(); c = w.get_first_child()
                if isinstance(w, Gtk.Button) and w.get_label() == "Use dlib":
                    found.append(w)
                while c:
                    todo.append(c); c = c.get_next_sibling()
            self.assertEqual(len(found), 1); found[0].emit("clicked")
            self.assertEqual([c[0] if isinstance(c, tuple) else c for c in r.calls][:1], [["recogniser", "use", "dlib"]])


if __name__ == "__main__":
    unittest.main()
