"""The manager app's camera page, played end to end: the shipped methods of app_window.App, with
stand-in commands in place of `pkexec ward …` (no camera, no root). Skipped without GTK 4 + libadwaita."""
import json
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

INTRO = {"phase": "intro", "style": "sweep", "manual_start": True, "face": True, "light_ok": True, "close_enough": True, "can_start": True}
RUN = {"phase": "run", "style": "sweep", "index": 1, "total": 3, "move": 2, "lap": 1, "laps": 2, "cue": "sweep", "text": "Turn", "state": "short",
       "ticks": [0.0] * 90, "ticks_off": [], "nose": {"angle": 0.0, "reach": 1.0}, "gaps": [], "progress": 0.1, "overall": 0.3}
DONE = {"phase": "done", "style": "sweep", "ok": True, "headline": "x", "summary": "", "saved": True, "models": 22, "poses_saved": 11,
        "poses_total": 11, "missed": [], "cameras": {}, "dark_ok": True, "offer_glasses": True}

# a stand-in capture process: "KEY? snapshot" steps, then an exit code; it notes when it holds the camera
FAKE = r"""
import json, os, sys, time
steps, rc, lock = json.loads(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
open(lock, "w").close()
for key, snap in steps:
    if key:
        got = sys.stdin.readline().strip()
        with open(lock + ".keys", "a") as f: f.write(got + "\n")
        if got in ("", "esc"): rc = rc if any(s and s.get("saved") for _k, s in steps[:1]) else 1; break
    if snap: print(json.dumps(snap), flush=True)
time.sleep(0.15)
os.unlink(lock)
sys.exit(rc)
"""
TEST = r"""
import os, sys
if os.path.exists(sys.argv[2]): print("camera busy"); sys.exit(3)
rc = int(sys.argv[1])
print("  \x1b[32m*\x1b[0m 2026-01-02T10:00:00 user=alex result=%s ir=0.21 frames=4 t=1240ms" % ("accept" if rc == 0 else "no-match"))
sys.exit(rc)
"""


class CameraPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
            from gi.repository import Gtk
            if not Gtk.init_check():
                raise RuntimeError("no display")
            sys.path.insert(0, ROOT)
            from tools import ui_enrol
        except Exception as e:
            raise unittest.SkipTest(f"GTK unavailable: {e}")
        cls.ue = ui_enrol

    def setUp(self):
        self.a = self.ue.Page()
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.lock = os.path.join(self.dir.name, "camera")
        self.steps, self.rc, self.test_rc, self.ran = [[None, INTRO], ["enter", RUN], [None, DONE], ["enter", None]], 0, 0, []

        def cmd(argv):
            self.ran.append(argv[0])
            if argv[0] == "auth":
                return [sys.executable, "-c", TEST, str(self.test_rc), self.lock]
            return [sys.executable, "-c", FAKE, json.dumps(self.steps), str(self.rc), self.lock]
        for p in (mock.patch.object(self.ue.aw, "priv_cmd", cmd), mock.patch.object(self.ue.aw, "ROOT", False)):
            p.start(); self.addCleanup(p.stop)
        self.got = []
        self.a.stack.set_visible_child_name("people")

    def start(self, wizard=True):
        if wizard:
            self.a._cam_then = self.got.append
        self.a.camera_session(["enroll", "--fresh"])
        self.cw = self.a.cam

    def until(self, what, why="", seconds=8.0):
        from gi.repository import GLib
        ctx, end = GLib.MainContext.default(), time.monotonic() + seconds
        while not what():
            self.assertLess(time.monotonic(), end, f"never happened: {why}; the page says {self.cw.headline.get_label()!r}")
            if not ctx.iteration(False):
                time.sleep(0.005)

    def page(self):
        return self.a.stack.get_visible_child_name()

    def to_done(self):
        self.start()
        self.until(lambda: self.cw._phase == "intro" and self.cw.btn_next.get_sensitive(), "the intro")
        self.cw.btn_next.emit("clicked")
        self.until(lambda: self.cw._phase == "done", "the finished card")

    def test_enrol_then_test_on_the_page_then_finish(self):
        self.to_done()
        self.assertEqual(self.cw.headline.get_label(), "Your face is registered")
        self.cw.btn_main.emit("clicked")                          # Test unlock: the camera process must end first
        self.until(lambda: self.cw.headline.get_label() == "It worked", "the test result")     # TEST fails while the camera is held
        self.assertIn("1.2 seconds", self.cw.summary.get_label())
        self.assertEqual((self.page(), self.got), ("camera", []))
        self.cw.btn_next.emit("clicked")
        self.until(lambda: self.page() == "people", "going back")
        self.assertEqual((self.got, self.ran), ([0], ["enroll", "auth"]))

    def test_failed_test_keeps_the_face_and_can_be_repeated(self):
        self.test_rc = 1; self.to_done(); self.cw.btn_main.emit("clicked")
        self.until(lambda: self.cw.headline.get_label() == "It did not work", "the failed result")
        self.assertIn("stays registered", self.cw.done_note.get_label())
        self.test_rc = 0; self.cw.btn_main.emit("clicked")
        self.until(lambda: self.cw.headline.get_label() == "It worked", "the second test")
        self.cw.btn_next.emit("clicked"); self.assertEqual(self.got, [0])

    def test_cancelled_admin_prompt_of_the_test_loses_nothing(self):
        self.test_rc = 126; self.to_done(); self.cw.btn_main.emit("clicked")
        self.until(lambda: self.cw.headline.get_label() == "The test did not run", "the refused test")
        self.cw.btn_next.emit("clicked"); self.assertEqual(self.got, [0])

    def test_finish_and_cancel(self):
        self.to_done(); self.cw.btn_next.emit("clicked")
        self.until(lambda: self.page() == "people", "finish"); self.assertEqual(self.got, [0])
        self.got.clear(); self.start()
        self.until(lambda: self.cw.btn_next.get_sensitive(), "the intro")
        self.cw.btn_cancel.emit("clicked")
        self.until(lambda: self.page() == "people", "cancel"); self.assertEqual(self.got, [1])

    def test_nothing_saved_then_try_again(self):
        self.steps[2][1] = dict(DONE, ok=False, saved=False, failed_kind="poses", poses_got=3); self.rc = 1
        self.to_done()
        self.assertEqual(self.cw.headline.get_label(), "Nothing was saved")
        self.steps[2][1] = DONE; self.rc = 0
        self.cw.btn_main.emit("clicked")
        self.until(lambda: len(self.ran) == 2 and self.cw._phase == "intro" and self.cw.btn_next.get_sensitive(), "the second go")
        self.cw.btn_next.emit("clicked"); self.until(lambda: self.cw._phase == "done", "done")
        self.assertEqual(self.got, [])
        self.cw.btn_next.emit("clicked"); self.until(lambda: self.got, "the wizard's answer")
        self.assertEqual((self.got, self.page()), ([0], "people"))

    def test_crash_shows_a_card_and_answers_once(self):
        self.steps, self.rc = [[None, INTRO], ["enter", RUN]], 1
        self.start(); self.until(lambda: self.cw.btn_next.get_sensitive(), "intro"); self.cw.btn_next.emit("clicked")
        self.until(lambda: self.cw.headline.get_label() == "Nothing was saved", "the crash card")
        self.cw.btn_next.emit("clicked"); self.assertEqual((self.got, self.page()), ([1], "people"))

    def test_refused_or_impossible_start_still_answers_the_wizard(self):
        self.steps, self.rc = [], 126
        self.start(); self.until(lambda: self.got, "the refusal"); self.assertEqual((self.got, self.page()), ([126], "people"))
        self.got.clear()
        with mock.patch.object(self.ue.aw, "priv_cmd", lambda argv: ["/nonexistent/ward"]):
            self.start()
        self.assertEqual((len(self.got), self.page()), (1, "people")); self.assertNotEqual(self.got[0], 0)

    def test_second_session_while_one_runs_is_turned_down(self):
        self.start(); self.a._cam_then, first = self.got.append, self.a._cam_then
        self.a.camera_session(["enroll"]); self.assertEqual(self.got, [1])
        self.a._cam_then = first
        self.until(lambda: self.cw.btn_next.get_sensitive(), "intro"); self.cw.btn_cancel.emit("clicked")
        self.until(lambda: len(self.got) == 2, "the first one's answer")

    def test_plain_test_button_is_unchanged(self):
        with mock.patch.object(self.a, "run_cmd", create=True) as r:
            self.a.test_unlock()
        r.assert_called_once_with(["auth", "-v"])


class FromSetup(CameraPage):
    """The setup wizard hands over to this page and gets it back, with both real."""
    for _n in [n for n in dir(CameraPage) if n.startswith("test_")]:
        locals()[_n] = None                                       # only the two below
    del _n

    def setUp(self):
        super().setUp()
        from tools import ui_gallery_setup as g
        self.a = g.Page(g.report(), []); self.a.refresh = lambda people=False: None
        self.cw = SimpleNamespace(headline=SimpleNamespace(get_label=lambda: "setup"))
        self.a.start_setup_wizard()
        self.flow = self.a._wiz
        self.until(lambda: not self.a.runner.busy and not self.flow.running, "setup's own checks")
        self.flow.status.pop("people", None); self.flow.got_people(0, [], ""); self.flow.stage = 1

    def register(self):
        self.a._wiz_register(); self.cw = self.a.cam
        self.until(lambda: self.cw._phase == "intro" and self.cw.btn_next.get_sensitive(), "the intro")

    def test_registered_then_turn_on(self):
        self.register(); self.cw.btn_next.emit("clicked")
        self.until(lambda: self.cw._phase == "done", "the finished card")
        self.assertEqual((self.page(), self.flow.running), ("camera", "register"))
        self.cw.btn_next.emit("clicked")
        self.until(lambda: self.page() == "setup", "back in setup")
        self.assertEqual((self.flow.running, self.flow.status["register"], self.flow.view()["stage"]), ("", "ok", 2))

    def test_cancelled_then_again(self):
        self.register(); self.cw.btn_cancel.emit("clicked")
        self.until(lambda: self.page() == "setup", "back in setup")
        self.assertEqual((self.flow.running, self.flow.view()["stage"]), ("", 1))
        self.assertNotEqual(self.flow.status.get("register"), "ok")
        self.test_registered_then_turn_on()


if __name__ == "__main__":
    unittest.main()
