"""ward/enrolview.py: the words of the enrolment window and the order of things around its unlock test."""
import re
import unittest

from ward import enrolview as ev, guide

DONE = {"phase": "done", "style": "sweep", "ok": True, "headline": "x", "saved": True, "models": 22, "poses_saved": 11, "poses_total": 11,
        "missed": [], "dark_ok": True, "offer_glasses": True, "cameras": {"ir": {"median": 0.19, "p95": 0.28, "limit": 0.33, "checks": 25}}}
FAILED = {"phase": "done", "style": "sweep", "ok": False, "headline": "x", "saved": False, "failed_kind": "poses", "poses_got": 4, "poses_total": 11}
INTRO = {"phase": "intro", "style": "sweep", "face": True, "light_ok": True, "close_enough": True, "can_start": True, "manual_start": True}
LOG = "  \u2714 2026-01-02T10:00:00 user=alex result={} ir=0.21 frames=4 t=1240ms"


class Words(unittest.TestCase):
    def test_camera_check_names_the_first_thing_to_fix(self):
        def title(**k):
            return ev.camera_check({**INTRO, **k})[1]
        self.assertEqual(title(), "The camera sees you")
        self.assertEqual(title(face=False, light_ok=None, close_enough=None), "The camera does not see you")
        self.assertEqual(title(face=False, light_ok=False), "It is too dark")
        self.assertEqual(title(light_ok=False), "Your face is too dark")
        self.assertEqual(title(close_enough=False), "You are too far away")
        self.assertEqual(ev.camera_check({"phase": "intro", "waiting": True})[0], "wait")

    def test_start_says_why_it_could_not_work(self):
        v = ev.intro_view({**INTRO, "face": False, "start_refused": True})
        self.assertTrue(v.check[1].startswith("Not yet."))
        self.assertTrue(v.can_press)
        self.assertFalse(ev.intro_view({"phase": "intro", "style": "sweep", "waiting": True}).can_press)

    def test_each_style_has_its_own_intro(self):
        sweep = ev.intro_view(INTRO)
        self.assertEqual(len(sweep.moves), 3); self.assertEqual(sweep.starts, "")       # nothing starts by itself
        glasses = ev.intro_view({**INTRO, "condition": "glasses"})
        self.assertIn("glasses", glasses.moves[0][0])
        ring = {"phase": "intro", "intro_text": "Copy the coach", "ready": True, "countdown": 1.2, "light": "ok"}
        self.assertEqual(ev.kind_of(ring), "copy")
        self.assertEqual(ev.intro_view(ring).starts, "Starts by itself in 1 second")
        cal = {"phase": "intro", "ready": True, "countdown": None, "light": "ok"}
        self.assertEqual(ev.kind_of(cal), "calibrate")
        self.assertEqual(len({v.heading for v in (sweep, glasses, ev.intro_view(ring), ev.intro_view(cal))}), 4)

    def test_a_flickering_verdict_waits(self):
        s = ev.Steady(0.6, 0.25)
        self.assertEqual(s.feed(0.0, "good", good=True), "good")
        self.assertEqual(s.feed(0.1, "bad"), "good")
        self.assertEqual(s.feed(0.2, "good", good=True), "good")
        self.assertEqual(s.feed(0.3, "bad"), "good")
        self.assertEqual(s.feed(0.95, "bad"), "bad")
        self.assertEqual(s.feed(1.0, "good", at_once=True), "good")

    def test_scan_words(self):
        run = {"phase": "run", "style": "sweep", "index": 1, "total": 3, "move": 2, "lap": 1, "laps": 2, "cue": "sweep"}
        self.assertIn("first circle", ev.scan_view(run, "short", "Turn").step)
        again = ev.scan_view({**run, "lap": 2}, "short", "Once more, slowly round")
        self.assertIn("second circle", again.step); self.assertIn("first circle is done", again.hint)
        self.assertEqual(ev.scan_view({**run, "gaps": [1.0]}, "short", "Turn").word, "Turn towards the arrow")
        self.assertEqual(ev.scan_view({**run, "gaps": [1.0]}, "far", "Turn").word, guide.TOO_FAR)
        self.assertEqual(ev.scan_view({**run, "laps": 1}, "short", "Turn").step, "Step 2 of 2")
        self.assertEqual(ev.scan_view({**run, "light": "dark"}, "short", "Turn").level, "warn")
        self.assertEqual(ev.scan_view(run, "short", "Turn", earned=True).level, "ok")
        said = {ev.scan_view(run, st, "Turn").word for st in ("short", "far", "fast", "lost")}
        self.assertEqual(len(said), 4)                                    # each state has its own words

    def test_page_titles(self):
        self.assertEqual(ev.page_title(["enroll", "--fresh"]), "Register your face")
        self.assertEqual(ev.page_title(["enroll", "--identity", "Sam"]), "Register Sam")
        self.assertEqual(ev.page_title(["enroll", "--add", "glasses", "--identity", "Sam"]), "Add glasses for Sam")
        self.assertEqual(ev.page_title(["calibrate"]), "Measure again")


class DoneCard(unittest.TestCase):
    def test_success_offers_the_test_and_the_glasses(self):
        d = ev.done_view(DONE)
        self.assertEqual((d.title, d.primary, d.footer), ("Your face is registered", ("Test unlock", "test"), ("Finish", "finish")))
        self.assertEqual(d.rows[0][3], ("Add glasses", "glasses"))
        self.assertTrue(any("0.33" in sub for _t, sub, _v in d.details))

    def test_the_terminal_window_never_promises_a_test_it_cannot_run(self):
        d = ev.done_view(DONE, app=False)
        self.assertEqual(d.primary, ("Finish and test", "finish")); self.assertIsNone(d.footer)
        self.assertIn("terminal", d.body)
        self.assertIsNone(ev.done_view(FAILED, app=False).primary)

    def test_missed_angles_are_named(self):
        d = ev.done_view({**DONE, "missed": ["up", "up and to the right"], "up_skipped": True})
        subs = " ".join(r[2] for r in d.rows)
        self.assertIn("up, up and to the right", subs); self.assertIn("too low", subs)

    def test_glasses_afterwards(self):
        extra = {"condition": "glasses", "models": 8, "missed": [], "stopped": False}
        self.assertTrue(any(r[1] == "Also with glasses" for r in ev.done_view({**DONE, "extra": extra}).rows))
        self.assertTrue(any("not added" in r[1] for r in ev.done_view({**DONE, "extra": {**extra, "stopped": True}}).rows))

    def test_nothing_saved_says_why_and_that_the_old_face_stands(self):
        bodies = set()
        for kind in ("poses", "camera", "worker", "save", ""):
            d = ev.done_view({**FAILED, "failed_kind": kind, "error": "disk full"})
            self.assertEqual((d.badge, d.registered, d.primary[1]), ("warn", False, "retry"))
            self.assertIn("still works", d.body); bodies.add(d.body)
        self.assertEqual(len(bodies), 5)

    def test_calibration_has_its_own_card(self):
        d = ev.done_view({"phase": "done", "ok": True, "headline": "x", "summary": "a\nb"}, kind="calibrate")
        self.assertNotIn("registered", d.title); self.assertTrue(d.registered)
        bad = ev.done_view({"phase": "done", "ok": False, "headline": "x", "summary": ""}, kind="calibrate")
        self.assertEqual((bad.registered, bad.badge), (False, "warn"))

    def test_results(self):
        ok = ev.test_result(0, LOG.format("accept"))
        self.assertEqual((ok.title, ok.reason), ("It worked", "Ward recognised you in 1.2 seconds."))
        self.assertIn("Sam", ev.test_result(0, LOG.format("accept") + " who=Sam").reason)
        for reason in ev.WHY:
            r = ev.test_result(1, "  looking\n" + LOG.format(reason if reason != "spoof" else "spoof:shadow"))
            self.assertEqual((r.ok, r.title), (False, "It did not work")); self.assertEqual(r.reason, ev.WHY[reason][0]); self.assertTrue(r.todo)
        self.assertEqual(ev.test_result(126).title, "The test did not run")
        self.assertEqual(ev.test_result(None).title, "The test did not run")
        self.assertEqual(ev.test_result(-14).reason, ev.WHY["timeout"][0])       # the engine's own time limit

    def test_every_failure_the_engine_can_report_is_explained(self):
        from pathlib import Path
        src = Path(ev.__file__).with_name("engine").joinpath("auth.py").read_text()
        listed = re.search(r"reason: str\s+# ([^\n]+)", src).group(1).replace("spoof:<voter>", "spoof").split(" | ")
        self.assertEqual({r.strip() for r in listed} - {"accept", "ssh"} - set(ev.WHY), set())

    def test_plain_words(self):
        views = [ev.done_view(DONE), ev.done_view(FAILED), ev.intro_view(INTRO)]
        views += [ev.done_view(DONE, stage="result", result=ev.test_result(1, LOG.format(r))) for r in ev.WHY]
        self.assertNotRegex(repr(views).lower(), r"gate|embedding|liveness|whiten|p95|threshold|—")


class Order(unittest.TestCase):
    def done(self, **k):
        s = ev.Session(); s.snapshot(INTRO); s.press("enter"); s.snapshot({"phase": "run", "style": "sweep"}); s.snapshot({**DONE, **k})
        return s

    def test_the_test_waits_for_the_camera(self):
        s = self.done()
        self.assertEqual(s.press("test"), ["send:enter", "card"]); self.assertEqual(s.view, "closing")
        self.assertEqual(s.press("test"), [])                              # a second click starts nothing
        self.assertEqual(s.exited(0), ["card", "test"]); self.assertEqual(s.view, "testing")
        self.assertEqual(s.press("finish"), [])
        self.assertEqual(s.tested(1, LOG.format("dark")), ["card"]); self.assertEqual(s.view, "result")
        self.assertEqual(s.press("test"), ["card", "test"])                # test again needs no camera process
        s.tested(0, LOG.format("accept"))
        self.assertEqual(s.press("finish"), ["leave"]); self.assertEqual(s.code, 0)
        self.assertEqual(s.press("finish"), [])                            # once

    def test_a_failed_refused_or_impossible_test_keeps_the_enrolment(self):
        for rc in (1, 126, None):
            s = self.done(); s.press("test"); s.exited(0); s.tested(rc)
            self.assertEqual((s.registered, s.code), (True, 0))

    def test_finish(self):
        s = self.done()
        self.assertEqual(s.press("finish"), ["send:enter", "card"]); self.assertEqual(s.exited(0), ["leave"])
        s = self.done(); s.press("finish")
        self.assertEqual(s.press("finish"), ["leave"])                     # a camera that takes long to close
        self.assertEqual(s.exited(0), [])

    def test_saved_counts_even_if_the_process_dies_afterwards(self):
        s = self.done(); s.press("test")
        self.assertEqual(s.exited(-9), ["card", "test"]); self.assertEqual(s.code, 0)

    def test_other_styles_are_saved_when_their_process_says_so(self):
        s = self.done(saved=False)
        self.assertFalse(s.registered); s.press("test"); self.assertEqual(s.exited(0), ["card", "test"])
        s = self.done(saved=False); s.press("test")
        self.assertEqual(s.exited(1), ["card"]); self.assertEqual(s.code, 1)
        self.assertFalse(s.last["ok"])                                     # never "registered" over a failed save
        self.assertEqual(s.press("test"), [])
        s = self.done(saved=False); s.press("finish")
        self.assertEqual(s.exited(1), ["card"]); self.assertFalse(s.last["ok"])   # Finish does not hide it either
        s = self.done(saved=False); self.assertEqual(s.exited(0), ["leave"])      # their card closes by itself

    def test_cancelling_the_glasses_returns_to_the_finished_card(self):
        s = self.done()
        self.assertEqual(s.press("glasses"), ["send:glasses"])
        s.snapshot({**INTRO, "condition": "glasses"})
        self.assertEqual(s.press("esc"), ["send:esc"])
        self.assertEqual(s.exited(0), ["card"]); self.assertFalse(s.last["offer_glasses"])
        self.assertEqual(s.press("test"), ["card", "test"])

    def test_cancel(self):
        s = ev.Session(); s.snapshot(INTRO)
        self.assertEqual(s.press("esc"), ["send:esc"]); self.assertEqual(s.exited(1), ["leave"]); self.assertEqual(s.code, 1)
        s = ev.Session()                                                   # still at the administrator prompt
        self.assertEqual(s.press("esc"), ["send:esc", "leave"]); self.assertEqual(s.exited(126), [])

    def test_refused_prompt_leaves_with_its_code(self):
        s = ev.Session(); self.assertEqual(s.exited(126), ["leave"]); self.assertEqual(s.code, 126)

    def test_nothing_saved(self):
        s = ev.Session(); s.snapshot(INTRO); s.snapshot(FAILED)
        self.assertEqual(s.press("retry"), ["send:enter", "card"]); self.assertEqual(s.exited(1), ["retry"])
        s = ev.Session(); s.snapshot(INTRO); s.snapshot(FAILED); s.press("finish")
        self.assertEqual(s.exited(1), ["leave"]); self.assertEqual(s.code, 1)

    def test_a_crash_is_shown_not_hidden(self):
        s = ev.Session(); s.snapshot(INTRO); s.snapshot({"phase": "run", "style": "sweep"})
        self.assertEqual(s.exited(1), ["card"]); self.assertFalse(s.last["ok"])
        self.assertEqual(s.press("retry"), ["retry"])
        s = ev.Session(); s.snapshot(INTRO); s.exited(1); self.assertEqual(s.press("finish"), ["leave"])



class FinishedCircle(unittest.TestCase):
    def test_only_saved_angles_are_green(self):
        from ward.engine import sweep
        top = 3 * sweep.TICKS // 4
        full, off = ev.done_ring({"style": "sweep", "missed": []}, True)
        self.assertEqual((set(full), off), ({1.0}, []))
        ticks, off = ev.done_ring({"style": "sweep", "missed": ["up", "leaning in"]}, True)
        self.assertEqual((ticks[top], ticks[0], ticks[sweep.TICKS // 4], off), (0.0, 1.0, 1.0, []))
        ticks, off = ev.done_ring({"style": "sweep", "missed": [], "up_skipped": True}, True)
        self.assertEqual(ticks[top], 0.0); self.assertIn(top, off); self.assertNotIn(0, off)
        self.assertEqual(set(ev.done_ring({"style": "sweep", "missed": []}, False)[0]), {0.0})
        self.assertEqual(set(ev.done_ring({"summary": "x"}, True)[0]), {1.0})          # the other styles name no angles


if __name__ == "__main__":
    unittest.main()
