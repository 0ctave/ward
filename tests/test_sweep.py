"""The continuous sweep (engine/sweep.py through gui.guided_setup): what may enrol, what the ring may
claim, two honest laps, the resting pose. Simulated people live in sweep_world.py; no camera, no GTK."""
from __future__ import annotations

import math
import os
import sys
import unittest
from collections import Counter
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import enroll_harness as H  # noqa: E402
import sweep_world as W  # noqa: E402
from ward import display, guide  # noqa: E402
from ward.engine import calibration as cal, sweep  # noqa: E402

RING = [p[1] for p in cal.RING_POSES[1:9]]


def feed(s, poses, t=0.0, dt=1 / 15, **k):
    """Feed display poses; returns [(cue, reach)] per frame."""
    out = []
    for i, p in enumerate(poses):
        s.feed(t + i * dt, p, **k); out.append((s.cue, s.reach))
    return out


class Frames(unittest.TestCase):
    """Which single frames may enrol a direction."""

    def setUp(self):
        self.s = sweep.Sweep(cal.RING_POSES)

    def test_directions_are_the_ring_poses_evenly_spread(self):
        for _l, cue, _t, target in cal.RING_POSES[1:9]:
            self.assertEqual(feed(sweep.Sweep(cal.RING_POSES), [target] * 3)[-1], (cue, "short"))
        a = sorted(sweep.CUE_ANGLE.values())
        self.assertTrue(all(38 < math.degrees(y - x) < 52 for x, y in zip(a, a[1:])))
        self.assertAlmostEqual(sweep.CUE_ANGLE["right"], 0.0)
        self.assertAlmostEqual(math.degrees(sweep.CUE_ANGLE["down"]), 90)       # clockwise on screen

    def test_a_level_head_is_never_up(self):
        for pose in ((0, 0), (0, 4), (0, 7), (3, 6), (-20, 4), (-27, 5), (25, 4)):       # even with a wide turn
            self.assertNotIn(feed(sweep.Sweep(cal.RING_POSES), [pose] * 6)[-1][0], sweep.UP_CUES, pose)

    def test_one_spike_is_not_a_turn(self):
        self.assertEqual({c for c, _r in feed(self.s, [(0, 0), (0, 12), (0, 0), (0, 12), (0, 12), (0, 0)])}, {None})

    def test_up_has_no_far_but_the_sides_and_down_do(self):
        self.assertEqual(feed(self.s, [(0, 25)] * 4)[-1], ("up", "short"))
        for pose in ((38, 0), (-38, 0), (0, -34), (30, -22)):
            self.assertEqual(feed(sweep.Sweep(cal.RING_POSES), [pose] * 4)[-1], (None, "far"), pose)

    def test_up_reading_that_falls_back_still_counts_only_while_the_face_says_so(self):
        rest, tipped = 1.0, 0.90
        s = sweep.Sweep(cal.RING_POSES, span0=rest)
        feed(s, [(0, 6), (0, 10), (0, 11), (0, 11)], span=0.96)
        self.assertEqual(feed(s, [(0, 5), (0, 1), (0, -4)], t=0.3, span=tipped), [("up", "short")] * 3)
        self.assertTrue(s.up_held)
        self.assertEqual(feed(s, [(0, 1)] * 3, t=0.6, span=0.99)[-1][0], None)              # came level: over at once
        self.assertEqual(feed(s, [(0, 1)] * 3, t=0.9, span=tipped)[-1][0], None)            # and it does not come back
        s = sweep.Sweep(cal.RING_POSES, span0=rest)
        feed(s, [(0, 11)] * 4, span=0.9)
        self.assertEqual(feed(s, [(0, -12)] * 3, t=0.3, span=tipped)[-1][0], "down")        # that is a look down
        s = sweep.Sweep(cal.RING_POSES)                                                     # nothing to confirm it
        feed(s, [(0, 11)] * 4)
        self.assertIsNone(feed(s, [(0, 2)] * 3, t=0.3)[-1][0])

    def test_up_hold_ends(self):
        s = sweep.Sweep(cal.RING_POSES, span0=1.0)
        feed(s, [(0, 11)] * 4, span=0.9)
        got = feed(s, [(0, 2)] * 90, t=0.3, span=0.9)
        self.assertEqual(got[10][0], "up"); self.assertIsNone(got[-1][0])

    def test_blurred_frames_do_not_enrol(self):
        self.assertIsNone(feed(self.s, [(28, 0)] * 5, blurred=True)[-1][0])

    def test_too_fast_is_said_and_scales_with_the_worker(self):
        def turning(deg_s, job):
            s = sweep.Sweep(cal.RING_POSES); s.sample_dt = job
            a = [math.radians(deg_s) * i / 15 for i in range(20)]
            return feed(s, [(28 * math.cos(x), -(20 if math.sin(x) > 0 else 12) * math.sin(x)) for x in a])[-1][1]
        self.assertEqual(turning(120, 0.35), "fast")
        self.assertEqual(turning(45, 0.35), "short")
        self.assertEqual(turning(45, 0.8), "fast")
        self.assertEqual(guide.word("fast", "x"), guide.FAST)

    def test_landmarks_that_left_the_face_never_enrol(self):
        for pose, said in (((28, 0), "far"), ((-28, 0), "far"), ((0, -20), "far"), ((0, 12), "short"), ((3, 2), "short")):
            self.assertEqual(feed(sweep.Sweep(cal.RING_POSES), [pose] * 5, slipped=True)[-1], (None, said), pose)

    def test_coarse_pose_must_go_further(self):
        self.assertIsNone(feed(sweep.Sweep(cal.RING_POSES, coarse=True), [(0, 8)] * 5)[-1][0])
        self.assertEqual(feed(self.s, [(0, 8)] * 5)[-1][0], "up")


class HeldOut(unittest.TestCase):
    """The unlock limit is honest only if its frames are not the model's, and come clearly later. The
    seconds are written out here on purpose: a test that used sweep.HELD_GAP_S would follow a mistake."""

    @staticmethod
    def rows(*laps_times, light=""):
        return [(1.0, f"{lap}@{t}", [], light, (0, 0), lap, t) for lap, t in laps_times]

    def split(self, rows, **k):
        out = sweep.split_laps(rows, 6, **k)
        return out and tuple([r[1] for r in part] for part in out)

    def test_first_lap_is_the_model_second_is_held_out(self):
        rows = self.rows((1, 1.0), (1, 1.4), (1, 1.8), (1, 2.2), (2, 12.0), (2, 12.4))
        for order in (rows, rows[::-1]):                            # arrival order does not matter
            model, held = self.split(order)
            self.assertTrue(set(model) <= {"1@1.0", "1@1.4", "1@1.8", "1@2.2"}); self.assertEqual(held, ["2@12.0", "2@12.4"])

    def test_a_direction_the_first_lap_missed_borrows_and_then_waits_two_seconds(self):
        model, held = self.split(self.rows((1, 1.0), (2, 10.0), (2, 10.5), (2, 11.0), (2, 12.4), (2, 12.6)))
        self.assertEqual(model, ["1@1.0", "2@10.0", "2@10.5"]); self.assertEqual(held, ["2@12.6"])

    def test_dark_or_few_frames_are_no_model(self):
        self.assertIsNone(self.split(self.rows((1, 1.0), (1, 2.0))))
        self.assertIsNone(self.split(self.rows((1, 1.0), (1, 2.0), (2, 9.0), light="dark")))
        self.assertEqual(self.split(self.rows((1, 1.0), (1, 2.0), (1, 9.0)), hold_out=False)[1], [])

    def test_whole_enrolment(self):
        real, seen = cal.build_from_captures, []

        def spy(st, caps, poses, *a, split, **k):
            seen.extend((poses[i][1], split(rows, poses[i])) for i, by in caps.items() for rows in by.values())
            return real(st, caps, poses, *a, split=split, **k)
        with mock.patch.object(cal, "build_from_captures", spy):
            H.run_setup(W.Mover(lap_s=6.0), poses=cal.RING_POSES, style="sweep", commit=lambda r: None)
        ring = [s for c, s in seen if c in RING]
        self.assertEqual(len(ring), 8)
        for model, held in ring:
            self.assertGreaterEqual(len(held), 2)
            self.assertEqual({r[5] for r in model}, {1}); self.assertEqual({r[5] for r in held}, {2})
            self.assertGreaterEqual(min(r[6] for r in held) - max(r[6] for r in model), 2.0)
            self.assertFalse({id(r) for r in held} & {id(r) for r in model})


class Ticks(unittest.TestCase):
    def test_green_needs_an_enrolled_frame(self):
        s = sweep.Sweep(cal.RING_POSES)
        feed(s, [(28, 0)] * 3)
        self.assertEqual(set(s.ticks), {0.0})                      # merely passing lights nothing
        ticket = s.submitted(s.wants(0.2, 0), 0.2)
        self.assertEqual(s.ticks[0], 0.5)
        s.embedded(ticket, ["ir"], set())                          # no face found in it
        self.assertEqual(set(s.ticks), {0.0})
        feed(s, [(28, -5)] * 3, t=0.3)
        s.embedded(s.submitted(s.wants(0.5, 0), 0.5), ["ir"], {"ir"})
        self.assertEqual(sum(v == 1.0 for v in s.ticks), 4)

    def test_not_needed_directions_are_off_and_never_lit(self):
        up = {i for i, p in enumerate(cal.RING_POSES) if p[1] in sweep.UP_CUES}
        s = sweep.Sweep(cal.RING_POSES, skip=up)
        self.assertIsNone(feed(s, [(0, 12)] * 4)[-1][0])
        self.assertTrue(all(sweep.direction(2 * math.pi * i / sweep.TICKS) in sweep.UP_CUES for i in s.ticks_off))
        self.assertIn(3 * sweep.TICKS // 4, s.ticks_off)           # the top of the screen

    def test_the_next_lap_keeps_the_last_ones_ticks_for_the_drawing(self):
        s = sweep.Sweep(cal.RING_POSES)
        self.assertIsNone(s.before)
        feed(s, [(28, -5)] * 3, t=0.3)
        s.embedded(s.submitted(s.wants(0.5, 0), 0.5), ["ir"], {"ir"})
        was = s.ticks; self.assertEqual(max(was), 1.0)
        with mock.patch.object(sweep.Sweep, "missing", []):
            self.assertEqual(s.next_lap(), "lap")
        self.assertEqual(s.before, was); self.assertEqual(max(s.ticks), 0.0)


class People(unittest.TestCase):
    """Whole enrolments (sweep_world.SCENES run as a script prints all of them)."""

    def check_honest(self, w, snaps, facts):
        for cue in sweep.UP_CUES:
            self.assertTrue(all(p > 2.5 for _y, p in W.truth(w, facts, cue)), cue)
        for cue in RING:
            self.assertTrue(all(abs(y) <= 38 for y, _p in W.truth(w, facts, cue)), cue)
        for cue, side in (("left", -1), ("upleft", -1), ("downleft", -1), ("right", 1), ("upright", 1), ("downright", 1)):
            self.assertTrue(all(side * y > 5 for y, _p in W.truth(w, facts, cue)), cue)      # the user's own left is left
        for cue in ("down", "downleft", "downright"):
            self.assertTrue(all(p < -5 for _y, p in W.truth(w, facts, cue)), cue)
        for s in snaps:
            if s.get("move") == 2:
                self.assertFalse(any(s["ticks"][i] for i in s["ticks_off"]))
                self.assertLessEqual(s["overall"], 1.0)
        over = [s["overall"] for s in snaps if "overall" in s]
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(over, over[1:])), "progress never runs backwards")

    def test_two_cameras_two_laps(self):
        w = W.Mover()
        commits = []
        res, snaps, st, f = W.run(w, cap_spectra=("ir", "rgb"), commit=commits.append)
        self.check_honest(w, snaps, f)
        self.assertEqual({(m.label, m.spectrum) for m in st.models}, {(p[0], sp) for p in cal.RING_POSES for sp in ("ir", "rgb")})
        self.assertEqual({m.label: tuple(m.pose) for m in st.models if m.pose}, {p[0]: p[3] for p in cal.RING_POSES})
        for cue in RING:
            for rows in f["caps"][cue].values():
                laps = Counter(r[5] for r in rows)
                self.assertGreaterEqual(laps[1], sweep.NEED_MODEL); self.assertGreaterEqual(laps[2], sweep.NEED_HELD)
                model, held = sweep.split_laps(rows, 6)
                self.assertGreaterEqual(min(r[6] for r in held) - max(r[6] for r in model), sweep.HELD_GAP_S)
        self.assertTrue(all(n >= 20 for n in f["held"].values()), f["held"])
        self.assertLess(f["seconds"], 40)
        self.assertTrue(all(cal.GATE_MIN <= g <= cal.GATE_MAX for g in res["result"].gate.values()))
        self.assertEqual(len(commits), 1); self.assertTrue(res["saved"])
        first, second = ([s for s in snaps if s.get("move") == 2 and s.get("lap") == n] for n in (1, 2))
        self.assertIsNone(first[-1]["ticks_before"]); self.assertGreater(min(second[0]["ticks_before"]), 0.0)    # drawn as done
        done = snaps[-1]
        self.assertEqual((done["models"], done["poses_saved"], done["poses_total"], done["missed"], done["dark_ok"], done["saved"]),
                         (22, 11, 11, [], True, True))
        self.assertEqual(set(done["cameras"]), {"ir", "rgb"})
        self.assertEqual(set(done["cameras"]["ir"]), {"median", "p95", "limit", "checks"})

    def test_either_direction_and_the_moves_in_order(self):
        w = W.Mover(lap_s=-9.0, start=2.0)
        _res, snaps, _st, f = W.run(w)
        self.check_honest(w, snaps, f)
        moves = [s["move"] for s in snaps if "move" in s]
        self.assertEqual(sorted(moves), moves); self.assertEqual(set(moves), {1, 2, 3})
        self.assertEqual({s["lap"] for s in snaps if s.get("move") == 2}, {1, 2})
        self.assertTrue(snaps[-1]["ok"])

    def test_nose_and_ticks_share_one_geometry(self):
        # the tick that turns green is where the nose was: a mirrored axis would light the other side
        _res, snaps, _st, _f = W.run(W.Mover(jitter=0.5))
        runs = [s for s in snaps if s.get("move") == 2]
        s = next(s for s in runs if 1.0 in s["ticks"])
        lit = [i for i, v in enumerate(s["ticks"]) if v == 1.0]
        self.assertTrue(all(min(i, sweep.TICKS - i) <= 6 for i in lit), lit)     # started at screen right
        x = [(s["nose"]["angle"], s["pose"]) for s in runs if s["pose"] and s["nose"]["reach"] > 0.8]
        self.assertTrue(all((math.cos(a) > 0) == (p[0] > 0) for a, p in x if abs(math.cos(a)) > 0.2))
        self.assertTrue(all((math.sin(a) < 0) == (p[1] > 0) for a, p in x if abs(math.sin(a)) > 0.2))

    def test_low_camera_enrols_up_through_the_fold(self):
        w = W.Mover(up=20.0, low_camera=True)
        _res, snaps, st, f = W.run(w)
        self.check_honest(w, snaps, f)
        self.assertIn("R/n", {m.label for m in st.models})
        self.assertGreater(max(p for _y, p in W.truth(w, f, "up")), 16)          # frames beyond where the reading turned
        self.assertNotIn("far", {s["state"] for s in snaps if s.get("move") == 2})

    def test_camera_that_cannot_measure_up(self):
        w = W._with(W.Mover(points=False), pitch_ratio=0.27)
        res, snaps, st, f = W.run(w)
        self.check_honest(w, snaps, f)
        self.assertEqual(set(res["up_saturated"]["dropped"]), {"up", "upleft", "upright"})
        done = snaps[-1]
        self.assertTrue(done["ok"] and done["up_skipped"]); self.assertEqual((done["poses_total"], done["missed"]), (8, []))
        self.assertFalse({"R/n", "R/ne", "R/nw"} & {m.label for m in st.models})

    def test_a_still_head_enrols_nothing(self):
        saved = []
        _res, snaps, _st, f = W.run(W.Still(), commit=saved.append)
        self.assertFalse(snaps[-1]["ok"]); self.assertEqual(saved, [])
        self.assertEqual({c for c in RING if f["caps"][c]}, set())
        self.assertNotIn(1.0, {v for s in snaps if s.get("move") == 2 for v in s["ticks"]})

    def test_side_to_side_is_not_a_circle(self):
        w = W.Sideways(lap_s=8.0)
        _res, snaps, _st, f = W.run(w)
        self.assertFalse(snaps[-1]["ok"])
        self.assertFalse({c for c in RING if len(f["caps"][c].get("ir", [])) >= 3} - {"left", "right"})
        gaps = [s["gaps"] for s in snaps if s.get("gaps")]
        self.assertTrue(gaps and all(g not in (sweep.CUE_ANGLE["left"], sweep.CUE_ANGLE["right"]) for g in gaps[-1]))

    def test_unreachable_up_is_skipped_and_reported(self):
        w = W.NoUp()
        _res, snaps, st, f = W.run(w)
        self.check_honest(w, snaps, f)
        self.assertTrue(snaps[-1]["ok"]); self.assertIn("up", snaps[-1]["missed"])
        self.assertLess(f["seconds"], 75)
        self.assertNotIn("R/n", {m.label for m in st.models})

    def test_too_wide_says_come_back_and_still_finishes(self):
        w = W.Wide()
        _res, snaps, _st, f = W.run(w)
        self.check_honest(w, snaps, f)
        states = {s["state"] for s in snaps if s.get("move") == 2}
        self.assertTrue({"far", "lost_far"} <= states, states)
        self.assertTrue(snaps[-1]["ok"])

    def test_detector_points_are_used_and_slipped_frames_are_not(self):
        class Slips(W.Mover):
            def slipped(self, pose):
                return self.head[0] > 15                            # only turning right loses the landmarks
        w = Slips(); w.pitch_ratio = 0.27                           # what the older estimator calls "cannot see up"
        res, snaps, st, f = W.run(w)
        self.check_honest(w, snaps, f)
        self.assertIsNone(res["up_saturated"]); self.assertNotIn("pose_offset", st.calib)
        self.assertIn("R/n", {m.label for m in st.models}); self.assertNotIn("R/e", {m.label for m in st.models})
        self.assertFalse([y for c in RING for y, _p in W.truth(w, f, c) if y > 15])
        self.assertIn("far", {s["state"] for s in snaps if s.get("move") == 2})

    def test_someone_leaning_in_is_dropped_from_a_sweep(self):
        import numpy as np
        other = np.random.default_rng(77).normal(size=128); other /= np.linalg.norm(other)

        class Shared(W.Mover):
            def embedding(self):
                t = H.gui.time.monotonic() - self.t0
                return other if self.move2_t and 5 < t - self.move2_t < 9 else super().embedding()
        w = Shared()
        _res, snaps, st, f = W.run(w)
        self.assertTrue(any(np.linalg.norm(r[1] - other) < 0.1 for c in RING for r in f["caps"][c].get("ir", [])))     # they were seen
        self.assertTrue(snaps[-1]["ok"] and snaps[-1]["missed"])
        self.assertTrue(all(np.linalg.norm(np.asarray(e) - other) > 0.6 for m in st.models for e in [m.embedding, *m.samples]))

    def test_no_dlib_coarse_pose(self):
        with mock.patch.object(H.FakeModels, "has_dlib", False):
            w = W.Mover(jitter=2.5)
            _res, snaps, _st, f = W.run(w, cap_spectra=("rgb",))
        self.check_honest(w, snaps, f)
        self.assertTrue(snaps[-1]["ok"]); self.assertFalse(snaps[-1]["dark_ok"])

    def test_motion_blur_is_rejected_and_named(self):
        class Shaky(W.Mover):
            def blurred(self, t):
                return self.move2_t is not None and self.move2_t + 3 < t < self.move2_t + 5
        w = Shaky()
        _res, snaps, _st, f = W.run(w)
        t = [r[6] - w.t0 for c in RING for r in f["caps"][c]["ir"]]
        self.assertFalse([x for x in t if w.move2_t + 3 < x < w.move2_t + 5])
        self.assertIn("fast", {s["state"] for s in snaps if s.get("move") == 2})

    def test_a_dark_infrared_face_does_not_hold_up_the_colour_camera(self):
        orig = H.SlowSampler.submit

        def submit(self, cell, tag, items):
            return orig(self, cell, (tag[0], dict(tag[1], ir="dark")), items)
        with mock.patch.object(H.SlowSampler, "submit", submit):
            _res, snaps, st, f = W.run(W.Mover(), cap_spectra=("ir", "rgb"))
        self.assertTrue(snaps[-1]["ok"]); self.assertFalse(snaps[-1]["dark_ok"])
        self.assertEqual({m.spectrum for m in st.models}, {"rgb"}); self.assertLess(f["seconds"], 45)

    def test_a_restarted_worker_blocks_no_direction(self):
        made = []

        class Dies(H.SlowSampler):
            def submit(self, *a):
                ok = super().submit(*a)
                self.n = getattr(self, "n", 0) + 1
                if len(made) == 1 and self.n == 16:            # mid-lap, with jobs in flight
                    self.alive = False
                return ok
        w = W.Mover()
        _res, snaps, _st, f = W.run(w, sampler_cls=lambda m: made.append(1) or Dies(w, H.gui.time.monotonic))
        self.assertEqual(len(made), 2); self.assertTrue(snaps[-1]["ok"]); self.assertLess(f["seconds"], 45)

    def test_saving_that_fails_is_said(self):
        def boom(_res):
            raise OSError("disk full")
        res, snaps, _st, _f = W.run(W.Mover(lap_s=8.0), commit=boom)
        self.assertFalse(snaps[-1]["ok"]); self.assertFalse(snaps[-1]["saved"]); self.assertIn("disk full", res["failed"])


class Start(unittest.TestCase):
    """The intro waits for Start, and the resting pose survives a look at the keyboard to press it."""
    BIAS = (6.0, 15.0)                       # a low camera reads this for a level head

    class Presser(W.Mover):
        down = (0.0, 0.0)                    # looks down from … to … seconds

        def really(self, t):
            if self.down[0] <= t < self.down[1]:
                self.t_prev = t
                return (0.0, -18.0)
            return super().really(t)

        def pose(self, t):
            y, p = super().pose(t)
            return y + Start.BIAS[0], p + Start.BIAS[1]

        def ratio(self, t):                  # a face looking down has a higher ratio
            return self.pitch_ratio + (0.12 if self.down[0] <= t < self.down[1] else 0.0)

    def neutral_error(self, w, snaps):
        """The largest offset between what ward thinks the pose is and what the head does, during move 2."""
        d = [(s["pose"][0] - y, s["pose"][1] - p) for s, (y, p) in self.pairs if s.get("move") == 2 and s["pose"]]
        d.sort(key=lambda v: v[1])
        return abs(d[len(d) // 2][1])

    def go(self, w, **k):
        self.pairs = []
        saw = w.saw
        w.saw = lambda s, t: (saw(s, t), self.pairs.append((s, w.head)))[0]
        return W.run(w, **k)

    def test_nothing_starts_by_itself(self):
        w = W.Mover(); w.keys_at = {20.0: ["enter"]}
        _res, snaps, _st, _f = W.run(w)
        intro = [s for s in snaps if s["phase"] == "intro"]
        self.assertGreater(len(intro), 19 * H.FPS)
        self.assertTrue(all(s["manual_start"] and s["countdown"] is None for s in intro))
        self.assertTrue(intro[-1]["face"] and intro[-1]["light_ok"] and intro[-1]["close_enough"] and intro[-1]["can_start"])

    def test_looking_down_to_press_start_does_not_move_the_neutral(self):
        for down in ((2.5, 4.6), (1.5, 5.0), (3.6, 5.5)):
            w = self.Presser(); w.down = down
            _res, snaps, _st, f = self.go(w)
            self.assertLess(self.neutral_error(w, snaps), 4.0, down)
            self.assertTrue(snaps[-1]["ok"], down)
            self.assertTrue(all(p > 2.5 for c in sweep.UP_CUES for _y, p in W.truth(w, f, c)), down)

    def test_looking_down_the_whole_time_is_corrected_by_move_one(self):
        w = self.Presser(); w.down = (0.0, 6.0)
        _res, snaps, _st, f = self.go(w)
        self.assertLess(self.neutral_error(w, snaps), 4.0)
        self.assertTrue(snaps[-1]["ok"])
        self.assertTrue(all(p > 2.5 for c in sweep.UP_CUES for _y, p in W.truth(w, f, c)))
        centre = [w.log[r[6] - w.t0][1] for r in f["caps"]["centre"]["ir"]]
        self.assertGreater(min(centre), -9)                        # the look down is not enrolled as "straight ahead"

    def test_reading_the_screen_instead_of_looking_at_the_camera_is_not_up_later(self):
        # 4 to 7 degrees low: too little for `correct`, enough to make a level head read as up
        class Screen(W.Mover):
            low, level = 6.0, False

            def really(self, t):
                if t < 6.0:
                    self.t_prev = t
                    return (0.0, -self.low)
                y, p = super().really(t)
                return y, 0.0 if self.level else p
        for low in (6.0, -9.0):
            w = Screen(); w.low = low
            _res, snaps, _st, f = W.run(w)
            People.check_honest(self, w, snaps, f); self.assertEqual(snaps[-1]["missed"], [], low)
            w = Screen(); w.low, w.level = low, True               # then only turns left and right
            saved = []
            _res, snaps, _st, f = W.run(w, commit=saved.append)
            self.assertEqual({c for c in RING if f["caps"][c]} - {"left", "right"}, set(), low)
            self.assertEqual(saved, [])

    def test_looking_down_does_not_hide_a_camera_that_cannot_see_up(self):
        w = self.Presser(points=False); w.down = (0.0, 6.0); w.pitch_ratio = 0.27        # 0.39 while looking down: seems fine
        res, _snaps, _st, _f = self.go(w)
        self.assertIsNotNone(res["up_saturated"])

    def test_start_without_a_face_is_refused_and_says_why(self):
        class Late(W.Mover):
            def face(self, t):
                return t > 6.0
        w = Late(); w.keys_at = {4.0: ["enter"], 8.0: ["enter"]}
        _res, snaps, _st, _f = W.run(w)
        self.assertTrue(any(s.get("start_refused") for s in snaps))
        first = next(s for s in snaps if s["phase"] == "intro")
        self.assertFalse(first["can_start"] or first["face"]); self.assertIsNone(first["close_enough"])
        self.assertTrue(snaps[-1]["ok"])

    def test_double_press_does_not_skip_the_first_move(self):
        w = W.Mover(); w.keys_at = {4.0: ["enter", "enter"], 4.3: ["enter"]}
        _res, _snaps, st, _f = W.run(w)
        self.assertIn("R/centre", {m.label for m in st.models})


class Done(unittest.TestCase):
    def test_card_waits_for_the_user(self):
        w = W.Mover(lap_s=8.0); w.keys_after_done = {60.0: ["enter"]}
        _res, snaps, _st, _f = W.run(w)
        done = [s for s in snaps if s["phase"] == "done"]
        self.assertGreater(len(done), 55 * H.FPS); self.assertIsNone(done[-1]["closing_in"])

    def test_glasses_one_lap_four_labels_same_gate(self):
        class Glasses(W.Mover):
            def saw(self, snap, t):
                if snap.get("phase") == "intro" and self.move2_t is not None:
                    self.move2_t = self.lean_t = None
                super().saw(snap, t)
        w = Glasses(lap_s=10.0); w.keys_after_done = {1.0: ["glasses"], 5.0: ["enter"], 60.0: ["enter"]}
        gates = []
        res, snaps, st, _f = W.run(w, commit=lambda r: gates.append(r["result"] and dict(r["result"].gate)))
        with_glasses = [m for m in st.models if m.condition == "glasses"]
        self.assertEqual(sorted(m.label for m in with_glasses), sorted(p[0] for p in cal.CONDITION_POSES))
        done = snaps[-1]
        self.assertEqual((done["poses_saved"], done["extra"]["models"], done["extra"]["missed"]), (11, 4, []))
        self.assertEqual(res["result"].gate, gates[0])
        self.assertEqual(gates[1:], [None])                        # the glasses models are saved too, without a gate
        self.assertEqual({s["laps"] for s in snaps if s.get("condition") == "glasses" and s["phase"] == "intro"}, {1})
        self.assertEqual(done["cameras"]["ir"]["limit"], round(gates[0]["ir"], 3))

    def test_every_snapshot_survives_the_stream(self):
        _res, snaps, _st, _f = W.run(W.Mover(lap_s=8.0), commit=lambda r: None)
        for s in snaps:
            back = display.decode_snapshot(display.encode_snapshot(s))
            self.assertEqual(back.keys(), s.keys())
            for k in ("ticks", "ticks_off", "nose", "gaps", "state", "move", "lap", "laps", "cameras", "missed", "can_start"):
                self.assertEqual(back.get(k), s.get(k), k)

    def test_command_saves_before_the_card_and_only_the_owner_sets_the_gate(self):
        import argparse
        import contextlib
        import io
        import tempfile
        from ward import cli, gui
        from ward.cli import enroll as cmd
        from ward.engine import config, store
        for identity, gate_set in (("", True), ("Alex", False)):
            st = store.Store(user="alex", path=store.Path(tempfile.mkdtemp()) / "alex.json")
            order = []
            result = cal.derive_from_holdout({"ir": [(0.32, None, "")] * 20})

            def window(st_, cap, *a, style, commit, **k):
                order.append(style)
                commit({"result": result, "added": 11, "failed": ""})
                order.append("card")
                return {"result": result, "added": 11, "failed": "", "saved": True}
            cfg = config.load()
            cfg["recognition"]["certainty"] = 0.40
            with contextlib.ExitStack() as es:
                for target, name, new in ((cmd, "need_root", lambda *_: None), (cmd, "real_user", lambda _a: "alex"), (cmd, "selfcheck", lambda *a, **k: 0),
                                          (cmd, "_display_available", lambda: True), (config, "load", lambda *a: cfg),
                                          (config, "camera_paths", lambda c: ({"ir": "/dev/null"}, [])), (config, "save", lambda c: order.append("config")),
                                          (store, "load", lambda *a, **k: st), (st, "save", lambda: order.append("store")), (gui, "guided_setup", window)):
                    es.enter_context(mock.patch.object(target, name, new))
                es.enter_context(mock.patch("ward.engine.capture.Capture", mock.MagicMock()))
                es.enter_context(mock.patch("ward.engine.detect.Models", mock.MagicMock()))
                es.enter_context(contextlib.redirect_stdout(io.StringIO()))
                self.assertEqual(cmd.cmd_enroll(argparse.Namespace(user=None, identity=identity, style=None, fresh=False)), 0)
            self.assertEqual(order[0], "sweep")
            self.assertIn("store", order[:order.index("card")])
            self.assertEqual("config" in order, gate_set)
            self.assertEqual(cfg["recognition"]["certainty"], 0.37 if gate_set else 0.40)

    def test_limits_that_cannot_be_written_put_the_old_face_back(self):
        import argparse
        import contextlib
        import io
        import tempfile
        from ward import gui
        from ward.cli import enroll as cmd
        from ward.engine import config, store
        cfg = config.load()
        for existed in (True, False):
            st = store.Store(user="alex", path=store.Path(tempfile.mkdtemp()) / "alex.json")
            st.add("R/centre", "ir", [1.0] + [0.0] * 127, 1.0, (0.0, 0.0))
            if existed:
                st.save()
            before = st.path.read_bytes() if existed else None
            result = cal.derive_from_holdout({"ir": [(0.32, None, "")] * 20})

            def window(st_, cap, *a, commit, **k):
                st_.models.clear()                                 # what a sweep did to the store in memory
                try:
                    commit({"result": result, "added": 11, "failed": ""})
                except OSError as e:
                    return {"result": result, "added": 11, "failed": f"could not save: {e}", "saved": False}
                self.fail("the failure was swallowed")
            with contextlib.ExitStack() as es:
                for target, name, new in ((cmd, "need_root", lambda *_: None), (cmd, "real_user", lambda _a: "alex"),
                                          (cmd, "_display_available", lambda: True), (config, "load", lambda *a: cfg),
                                          (config, "camera_paths", lambda c: ({"ir": "/dev/null"}, [])), (config, "save", mock.Mock(side_effect=OSError("disk full"))),
                                          (store, "load", lambda *a, **k: st), (gui, "guided_setup", window)):
                    es.enter_context(mock.patch.object(target, name, new))
                es.enter_context(mock.patch("ward.engine.capture.Capture", mock.MagicMock()))
                es.enter_context(mock.patch("ward.engine.detect.Models", mock.MagicMock()))
                es.enter_context(contextlib.redirect_stdout(io.StringIO()))
                self.assertEqual(cmd.cmd_enroll(argparse.Namespace(user=None, identity="", style=None, fresh=False)), 1)
            self.assertEqual(st.path.read_bytes() if st.path.exists() else None, before)

    def test_sweep_is_the_default_style(self):
        from ward import cli
        got = {}
        with mock.patch.object(cli, "cmd_enroll", lambda a: got.update(style=a.style) or 0):
            for argv, want in ((["enroll"], "sweep"), (["enroll", "--style", "ring"], "ring"), (["enroll", "--style", "guided"], "guided")):
                try:
                    cli.main(argv)
                except SystemExit:
                    pass
                self.assertEqual(got.get("style"), want)


class Geometry(unittest.TestCase):
    def test_face_span_shrinks_with_up_and_ignores_size_and_yaw(self):
        import numpy as np
        from ward.engine import pose

        def face(yaw=0.0, pitch=0.0, size=1.0):
            """Eyes and mouth of a flat face, turned and projected."""
            a, b = math.radians(yaw), math.radians(pitch)
            lm = np.zeros((68, 2))
            for idx, (x, y) in {tuple(range(36, 42)): (-30, -30), tuple(range(42, 48)): (30, -30), (48,): (-22, 30), (54,): (22, 30), (51, 57): (0, 30)}.items():
                lm[list(idx)] = (size * x * math.cos(a), size * y * math.cos(b))
            return lm
        self.assertAlmostEqual(pose.face_span(face()), 1.0)
        self.assertAlmostEqual(pose.face_span(face(size=2.0)), 1.0)
        self.assertAlmostEqual(pose.face_span(face(yaw=20), 33), 1.0, delta=0.03)          # the older yaw is overstated
        for yaw in range(0, 36, 5):                                 # a level head turned aside never passes for tipped back
            for over in (1.0, 1.25, 1.5):
                self.assertGreater(pose.face_span(face(yaw=yaw), yaw * over), sweep.SPAN_SHRUNK, (yaw, over))
        self.assertLess(pose.face_span(face(pitch=30)) / pose.face_span(face(pitch=15)), sweep.SPAN_SHRUNK)


if __name__ == "__main__":
    unittest.main()
