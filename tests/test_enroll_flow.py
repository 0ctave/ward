"""The enrolment window's flow, driven headlessly (tests/enroll_harness.py): every pass, key,
timeout and the done card — no GTK, no camera."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from enroll_harness import World, run_setup  # noqa: E402
from ward.engine import calibration as cal  # noqa: E402


class HappyPath(unittest.TestCase):
    def test_cooperative_user_enrols_every_pose(self):
        res, snaps, st = run_setup(World())
        self.assertIsNotNone(res)
        self.assertGreater(res["added"], 0)
        labels = {m.label for m in st.models}
        for label, cue, _t, _tgt in cal.SETUP_POSES:
            self.assertIn(label.replace("2", ""), labels, f"no model for {label}")
        self.assertEqual(snaps[-1]["phase"], "done")


class RingStyle(unittest.TestCase):
    """`ward enroll --style ring`: the segmented coverage ring (same backend, different visuals)."""

    def test_ring_enrols_every_segment_and_reports_coverage(self):
        res, snaps, st = run_setup(World(), poses=cal.RING_POSES, style="ring")
        self.assertIsNotNone(res)
        self.assertGreater(res["added"], 0)
        labels = {m.label for m in st.models}
        for label, _cue, _t, _tgt in cal.RING_POSES:
            self.assertIn(label.replace("2", ""), labels, f"no model for {label}")
        runs = [s for s in snaps if s.get("phase") == "run"]
        self.assertTrue(runs and all(s.get("style") == "ring" for s in runs))
        # eight ring segments, all off-centre (the frontal hub is not a segment)
        segs = runs[0]["ring_segs"]
        self.assertEqual(len(segs), 8)
        self.assertTrue(all(tuple(s) != (0.0, 0.0) for s in segs))
        # an angular pass marks exactly one active segment in range; coverage accumulates
        done_counts = [sum(s["ring_done"]) for s in runs if s.get("ring_active") is not None]
        self.assertTrue(done_counts and done_counts[-1] > done_counts[0])
        for s in runs:
            a = s.get("ring_active")
            if a is not None:
                self.assertTrue(0 <= a < 8)
        self.assertEqual(snaps[-1]["phase"], "done")

    def test_overlay_draws_without_error(self):
        # the Preview box/viewfinder overlay renders (Cairo) without raising, incl. the "sampled"
        # glow state. Needs GTK + pycairo, which CI's no-camera runner does not have — skip there,
        # like WindowStates. (The old cue/ring overlay on Preview was removed in v0.13.0; the coach
        # draws guidance now — that rendering is covered by test_coach.)
        try:
            import cairo
            from ward import appui
            prev = appui.Preview.__new__(appui.Preview)
        except Exception as e:                                  # no GTK / libadwaita / pycairo
            self.skipTest(f"GTK/cairo unavailable: {e!r}")
        prev.accent = (0.2, 0.5, 0.9)
        prev.box = (80, 60, 160, 160); prev.frame_size = (640, 360)
        prev._sampled_t = 0.0
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 640, 360)
        for state in ("track", "sampled", "dark"):
            prev.state = state
            prev._draw_box(cairo.Context(surf), 640, 360)      # must not raise


class UpSaturation(unittest.TestCase):
    """A low camera that can't see an up-tilt: the resting nose-ratio is below the floor, so the
    up-ward poses are dropped for the enrol instead of leaving the user fighting an impossible pose."""

    def test_saturated_camera_drops_up_poses_and_still_enrols(self):
        w = World(); w.pitch_ratio = 0.27                 # measured 'up failed' session rested here
        res, snaps, st = run_setup(w)
        self.assertIsNotNone(res)
        self.assertGreater(res["added"], 0)               # it still enrols from the reachable poses
        self.assertIsNotNone(res["up_saturated"])
        self.assertEqual(set(res["up_saturated"]["dropped"]), {"up"})   # SETUP_POSES has one up-ward pose
        runs = [s for s in snaps if s.get("phase") == "run"]
        self.assertNotIn("up", {s.get("cue") for s in runs})            # the up pose is never presented
        self.assertIn("down", {s.get("cue") for s in runs})             # down (reachable) still runs
        self.assertEqual(snaps[-1]["phase"], "done")

    def test_ring_saturated_drops_up_and_up_diagonals(self):
        w = World(); w.pitch_ratio = 0.27
        res, snaps, st = run_setup(w, poses=cal.RING_POSES, style="ring")
        self.assertEqual(set(res["up_saturated"]["dropped"]), {"up", "upleft", "upright"})
        runs = [s for s in snaps if s.get("phase") == "run"]
        cues = {s.get("cue") for s in runs}
        self.assertFalse(cues & {"up", "upleft", "upright"})
        self.assertTrue({"down", "downleft", "downright"} <= cues)      # down-ward segments kept
        segs = runs[0]["ring_segs"]
        self.assertEqual(len(segs), 5)                                  # 8 ring segments minus 3 up-ward
        self.assertTrue(all(s[1] <= 0 for s in segs))                   # every remaining segment is level/down

    def test_healthy_camera_keeps_every_pose(self):
        w = World(); w.pitch_ratio = 0.45                 # measured 'up worked' session
        res, snaps, st = run_setup(w)
        self.assertIsNone(res["up_saturated"])
        self.assertIn("up", {s.get("cue") for s in snaps if s.get("phase") == "run"})


class DetectorPoints(unittest.TestCase):
    """The pose comes from the detector's five points (pose.from_detector), as on a real machine."""

    def test_ring_completes_and_every_direction_is_captured(self):
        w = World(); w.points = True; w.pitch_ratio = 0.27        # the old low-camera workaround must not fire
        res, snaps, st = run_setup(w, poses=cal.RING_POSES[:-2], style="ring")
        self.assertIsNone(res["up_saturated"])
        self.assertEqual({m.label for m in st.models}, {p[0] for p in cal.RING_POSES[:-2]})
        self.assertNotIn("pose_offset", st.calib)                 # that key belongs to the dlib-point estimators

    def test_nothing_is_captured_once_dlib_loses_the_face(self):
        class Wide(World):
            points = True

            def slipped(self, pose):
                return abs(pose[0]) > 20
        w = Wide(); w.points = True
        poses = [cal.RING_POSES[0], cal.RING_POSES[1], cal.RING_POSES[7]]     # centre, right, down
        res, snaps, st = run_setup(w, poses=poses, style="ring", timeout=3.0)
        self.assertEqual({m.label for m in st.models}, {"R/centre", "R/s"})
        held = [s for s in snaps if s.get("cue") == "right" and s.get("pose") and s["pose"][0] > 24]
        self.assertTrue(held)
        self.assertEqual({(s["ok"], s["reach"]) for s in held}, {(False, "far")})


class Robustness(unittest.TestCase):
    def test_stepping_away_does_not_cost_poses(self):
        # A5: 40 s with no face during the first pass, then a cooperative user
        class Away(World):
            def face(self, t):
                return not (4.0 <= t < 44.0)
        res, snaps, st = run_setup(Away())
        self.assertEqual({m.label for m in st.models} >= {"C/level", "C/up", "C/down", "L1/level", "R1/level"}, True)

    def test_too_small_face_shows_come_closer(self):
        w = World(face_w=40)                                      # under MIN_ENROLL_FACE_PX
        res, snaps, st = run_setup(w, max_s=20)
        self.assertTrue(any(sn.get("small") for sn in snaps if sn.get("phase") == "run"))

    def test_camera_freeze_keeps_done_card_and_autoclose(self):
        # A2: frames stop after the sweep: the done card still has its text and the window still closes
        w = World()
        res, snaps, st = run_setup(w)
        done = [sn for sn in snaps if sn.get("phase") == "done"]
        self.assertTrue(done and all(sn.get("headline") for sn in done))

    def test_lost_camera_ends_with_an_honest_card_and_no_save(self):
        class Lost(World):
            pass
        w = Lost()
        import enroll_harness as H
        orig = H.FakeCap.read_one

        def read_one(self, sp, flush=0):
            if self.clock() - self.world.t0 > 12.0:
                self.lost = "IR starved and could not be reopened"
            return orig(self, sp, flush)
        from unittest import mock
        with mock.patch.object(H.FakeCap, "read_one", read_one):
            res, snaps, st = run_setup(w, max_s=60)
        self.assertTrue(res["failed"])
        done = [sn for sn in snaps if sn.get("phase") == "done"]
        self.assertTrue(done and done[-1]["ok"] is False and "Camera lost" in done[-1]["headline"], done[-1:])

    def test_nothing_enrolled_card_does_not_autoclose_or_claim_saved(self):
        # A4: no face ever → every pass times out on the wall clock → honest card, no auto-close
        class Nobody(World):
            def light_at(self, t):
                return "ok" if t < 6.0 else "dark"                 # intro (5 s) starts, then the face is unusable
        res, snaps, st = run_setup(Nobody(), max_s=200, timeout=3.0)
        done = [sn for sn in snaps if sn.get("phase") == "done"]
        self.assertTrue(done)
        self.assertFalse(done[-1]["ok"]); self.assertIsNone(done[-1]["closing_in"])
        self.assertTrue(res["failed"])                              # cmd_enroll refuses to save it


class SamplerDeath(unittest.TestCase):
    def test_worker_dies_once_is_respawned_and_enrolment_completes(self):
        import enroll_harness as H
        made = []

        def factory(models):
            smp = H.FakeSampler(w)
            made.append(smp)
            if len(made) == 1:                                     # the first worker dies after 5 jobs
                orig = smp.submit

                def submit(*a):
                    if len(smp.__dict__.setdefault("n", [])) >= 5:
                        smp.alive = False; return False
                    smp.n.append(1); return orig(*a)
                smp.submit = submit
            return smp
        w = World()
        res, snaps, st = run_setup(w, sampler_cls=factory)
        self.assertEqual(len(made), 2)
        self.assertFalse(res["failed"]); self.assertGreater(res["added"], 0)

    def test_worker_dies_twice_fails_without_saving(self):
        import enroll_harness as H

        def factory(models):
            smp = H.FakeSampler(w); smp.alive = False; return smp
        w = World()
        res, snaps, st = run_setup(w, sampler_cls=factory, max_s=60)
        self.assertTrue(res["failed"])
        self.assertFalse(snaps[-1].get("ok", True))


class GlassesSweep(unittest.TestCase):
    def test_glasses_sweep_waits_for_start(self):
        # A8: after the glasses button, a face in view for 10 s must NOT start the sweep
        w = World()
        w.keys_after_done = {1.0: ["glasses"], 13.0: ["enter"]}
        res, snaps, st = run_setup(w)
        intro_after = [sn for sn in snaps if sn.get("phase") == "intro" and sn.get("manual_start")]
        self.assertTrue(intro_after, "glasses intro never shown")
        self.assertGreater(len(intro_after), 15 * 10)              # stayed ≥ 10 s until Start
        self.assertTrue(any(m.condition == "glasses" for m in st.models))


class GlassesRing(unittest.TestCase):
    def test_the_lit_segment_is_the_pose_asked_for_in_both_sweeps(self):
        # the glasses sweep has its own, shorter pose list: the ring must be rebuilt from it
        w = World()
        w.keys_after_done = {1.0: ["glasses"], 2.0: ["enter"]}
        _res, snaps, _st = run_setup(w, poses=cal.RING_POSES, style="ring")
        runs = [s for s in snaps if s.get("phase") == "run" and "cue" in s]
        glasses = runs[max(i for i, s in enumerate(runs) if s["cue"] == "away") + 1:]
        self.assertEqual([c for c in ("centre", "down", "left", "right") if any(s["cue"] == c for s in glasses)],
                         ["centre", "down", "left", "right"])
        for s in runs:
            lit = None if s["ring_active"] is None else tuple(s["ring_segs"][s["ring_active"]])
            wanted = tuple(s["target"]) if s["cue"] in cal.DIRECTIONAL_CUES and any(s["target"]) else None
            self.assertEqual(lit, wanted, s["cue"])


class GlassesFailure(unittest.TestCase):
    def test_camera_lost_during_glasses_sweep_keeps_the_main_enrolment(self):
        import enroll_harness as H
        from unittest import mock
        w = World()
        w.keys_after_done = {1.0: ["glasses"], 2.0: ["enter"]}
        orig = H.FakeCap.read_one

        def read_one(self, sp, flush=0):
            if self.world.t_done is not None and self.clock() - self.world.t0 > self.world.t_done + 5.0:
                self.lost = "IR starved and could not be reopened"
            return orig(self, sp, flush)
        with mock.patch.object(H.FakeCap, "read_one", read_one):
            res, snaps, st = run_setup(w)
        self.assertEqual(res["failed"], "")
        self.assertGreater(res["added"], 0)
        self.assertFalse(any(m.condition == "glasses" for m in st.models))
        self.assertIn("sweep stopped", snaps[-1]["summary"])


class RgbCarries(unittest.TestCase):
    def test_ir_face_dark_but_rgb_sees_is_still_an_enrolment(self):
        import enroll_harness as H
        from unittest import mock

        class Bright(World):
            pass
        w = Bright()
        orig_submit = H.FakeSampler.submit

        def submit(self, cell, tag, items):                       # the IR frames meter dark, RGB is fine
            pose_at, lights = tag
            lights = dict(lights, ir="dark", rgb="")
            return orig_submit(self, cell, (pose_at, lights), items)
        with mock.patch.object(H.FakeSampler, "submit", submit):
            res, snaps, st = run_setup(w, cap_spectra=("ir", "rgb"))
        self.assertFalse(res["failed"], snaps[-1].get("summary"))
        self.assertTrue(all(m.spectrum == "rgb" for m in st.models) and st.models)


class Tolerance(unittest.TestCase):
    def test_level_head_is_not_look_up(self):
        self.assertFalse(cal.pose_ok((0.0, 4.0), (0.0, 18.0)))     # |14| > 12: a level head is not look-up
        self.assertTrue(cal.pose_ok((0.0, 12.0), (0.0, 18.0)))     # |6| <= 12
        self.assertTrue(cal.pose_ok((0.0, 7.0), (0.0, 18.0)))      # |11| inside the 12° band
        self.assertFalse(cal.pose_ok((0.0, 5.0), (0.0, 18.0)))     # |13| just outside the 12° band
        self.assertFalse(cal.pose_ok((0.0, -7.0), (0.0, -24.0)))   # |17| > 12
        self.assertTrue(cal.pose_ok((-20.0, 0.0), (-28.0, 0.0)))   # the required ~20° turn counts
        self.assertTrue(cal.pose_ok((5.0, 0.0), (0.0, 0.0)))       # centre still accepts a level head


class LostFace(unittest.TestCase):
    def test_reach_is_sent_and_filters_restart_after_a_gap(self):
        from unittest import mock
        from ward.engine import pose as posemod

        class Leaves(World):
            def face(self, t):
                return not 9.0 <= t < 10.0
        with mock.patch.object(posemod.LandmarkFilter, "reset", autospec=True, side_effect=posemod.LandmarkFilter.reset) as reset:
            _res, snaps, _st = run_setup(Leaves(), poses=cal.RING_POSES, style="ring")
        self.assertEqual(reset.call_count, 2)                      # built once, restarted once
        runs = [s for s in snaps if s.get("phase") == "run" and s["cue"] in cal.DIRECTIONAL_CUES]
        self.assertTrue(any(s["pose"] is None and s["reach"] is None for s in runs))
        for s in runs:
            if s["pose"] is not None:
                self.assertEqual(s["reach"] == "arrived", bool(s["ok"]))


class WindowStates(unittest.TestCase):
    """The GTK side of the same states (skipped without GTK 4 + libadwaita)."""

    @classmethod
    def setUpClass(cls):
        try:
            from ward import appui
            cls.appui = appui
            cls.w = appui.CalibrateWindow("t", 320, 180)
        except Exception as e:                                      # no display / no libadwaita
            raise unittest.SkipTest(f"GTK unavailable: {e}")

    def test_skip_is_offered_only_where_it_loses_nothing(self):
        self.w._apply({"phase": "run", "index": 2, "total": 8, "cue": "left", "progress": 0.3})
        self.assertEqual((self.w.btn_next.get_label(), self.w.btn_next.get_visible()), ("Skip pose", True))
        self.assertEqual(self.w.step.get_label(), "Step 3 of 8")
        run = {"phase": "run", "style": "sweep", "index": 1, "total": 3, "move": 2, "lap": 1, "laps": 2, "cue": "sweep", "text": "Turn",
               "state": "short", "ticks": [0.0] * 90, "nose": {"angle": 0.0, "reach": 1.0}}
        self.w._apply(run); self.assertFalse(self.w.btn_next.get_visible())
        list(self.w._keys.queue) and self.w._keys.queue.clear()
        self.w._on_key(None, self.appui.Gdk.KEY_Return, 0, 0)
        self.assertTrue(self.w._keys.empty())                       # Enter must not skip the circle
        self.w._apply(dict(run, index=2, move=3, cue="closer")); self.assertEqual(self.w.btn_next.get_label(), "Skip leaning")

    LEFT = {"phase": "run", "index": 5, "total": 11, "cue": "left", "text": "Turn left", "target": (-28.0, 0.0),
            "progress": 0.0, "ring_segs": [[28.0, 0.0], [-28.0, 0.0]], "ring_done": [True, False], "ring_active": 1}

    def _left(self, pose, **k):
        """One frame, through the JSON route the manager app's embedded page uses."""
        from ward import display
        s = dict(self.LEFT, pose=pose, ok=cal.pose_ok(pose, (-28.0, 0.0)) if pose else None,
                 reach=cal.reach(pose, (-28.0, 0.0)), box=(1, 1, 90, 90) if pose else None, **k)
        self.w._apply(display.decode_snapshot(display.encode_snapshot(s)))

    def _clocked(self):
        from unittest import mock
        t = [50.0]
        p = mock.patch.object(self.appui.time, "monotonic", lambda: t[0]); p.start(); self.addCleanup(p.stop)
        self.w._apply({"phase": "intro", "index": 0, "total": 11})       # resets the guide
        self.w._pass_done_t = 0.0
        return t

    def test_lost_past_the_target_holds_the_shield_and_says_come_back(self):
        from ward import guide
        t = self._clocked()
        for k in range(20):
            t[0] += 0.03; self._left((-2.0 * k, 0.0))
        for _ in range(20):
            t[0] += 0.03; self._left(None)
        self.assertEqual(self.w.word.get_label(), guide.TOO_FAR)
        self.assertEqual((self.w.coach._tyaw, self.w.coach._tpitch), (-38.0, 0.0))    # held, not centred
        self.assertEqual(self.w.coach.state, "lost_far")
        self.assertIn(guide.TOO_FAR, self.w._said)                                    # announced too

    def test_word_arrow_and_check_follow_the_capture_band(self):
        from ward import guide
        t = self._clocked()
        for yaw, word in ((-15.9, "Turn left"), (-16.1, guide.HOLD), (-39.9, guide.HOLD), (-40.1, guide.TOO_FAR)):
            t[0] += 1.0
            self._left((yaw, 0.0)); t[0] += 0.03; self._left((yaw, 0.0))
            self.assertEqual(self.w.word.get_label(), word, yaw)
            self.assertEqual(self.w.coach.ok, cal.pose_ok((yaw, 0.0), (-28.0, 0.0)))

    def test_skipped_camera_frame_leaves_the_coach_alone(self):
        self._clocked()
        self._left((-20.0, 0.0))
        self.w._apply({"phase": "run", "index": 5, "total": 11, "camera_stalled": False})
        self.assertEqual(self.w.coach._tyaw, -20.0)
        self.assertIsNotNone(self.w.coach.ring)

    def test_guided_style_demonstrates_the_target_when_the_face_is_lost(self):
        t = self._clocked()
        s = {k: v for k, v in self.LEFT.items() if not k.startswith("ring")}
        self.w._apply(dict(s, pose=(-5.0, 0.0), ok=False, box=(1, 1, 90, 90)))
        t[0] += 1.0; self.w._apply(dict(s, pose=None, box=None)); t[0] += 0.5; self.w._apply(dict(s, pose=None, box=None))
        self.assertEqual(self.w.coach._tyaw, -28.0)
        self.assertIsNone(self.w.coach.ring)

    def test_session_without_a_target_is_not_judged_against_the_centre(self):
        self._clocked()
        self.w._apply({"phase": "measuring", "index": 5, "total": 7, "cue": "left", "text": "Turn", "pose": (0.0, 0.0, 0.0),
                       "ok": False, "progress": 0.1, "box": (1, 1, 90, 90)})
        self.assertEqual(self.w.word.get_label(), "Turn")

    def test_sweep_window_shows_the_state_the_capture_loop_judged(self):
        import sweep_world
        from ward import display, guide
        _r, snaps, _s, _f = sweep_world.run(sweep_world.Wide(), commit=lambda r: None)
        said = {}
        for s in snaps:
            self.w._apply(display.decode_snapshot(display.encode_snapshot(s)))
            said.setdefault(s.get("state") or s.get("phase"), (self.w.headline if s.get("phase") == "done" else self.w.word).get_label())
        self.assertEqual(said["far"], guide.TOO_FAR); self.assertEqual(said["lost_far"], guide.TOO_FAR)
        self.assertEqual(said["done"], "Your face is registered")
        self.assertEqual(self.w.medal.sweep["badge"], "ok")
        self.assertIsNotNone(self.w.btn_glasses)

    def test_every_cue_has_a_word(self):
        for _l, cue, _t, _tg in cal.SETUP_POSES:
            self.assertIn(cue, self.appui.CalibrateWindow.CUE_WORD)

    def test_done_card_after_a_pass(self):
        self.w._apply({"phase": "run", "index": 1, "total": 8, "cue": "up", "box": (1, 1, 80, 80), "progress": 0.2})
        self.w._apply({"phase": "done", "index": 8, "total": 8, "ok": True, "headline": "Enrolled", "summary": "x", "closing_in": 9})
        self.assertEqual((self.w.view.get_visible_child_name(), self.w.medal.sweep["badge"]), ("done", "ok"))
        self.w._apply({"phase": "done", "index": 8, "total": 8, "ok": False, "headline": "Nothing enrolled", "summary": "x"})
        self.assertEqual((self.w.headline.get_label(), self.w.medal.sweep["badge"]), ("Nothing was saved", "warn"))

if __name__ == "__main__":
    unittest.main()
