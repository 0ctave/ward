"""What enrolment tells the user about their pose (ward/guide.py, calibration.reach): no camera, no GTK."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ward import guide  # noqa: E402
from ward.engine import calibration as cal  # noqa: E402

LEFT = (-28.0, 0.0)
DT = 1 / 30


class Reach(unittest.TestCase):
    def test_arrived_is_exactly_the_capture_band(self):
        for tol in (None, cal.POSE_TOLERANCE_COARSE_DEG):
            for _l, _c, _t, target in cal.RING_POSES:
                for y in range(-60, 61, 3):
                    for p in range(-45, 46, 3):
                        self.assertEqual(cal.reach((y, p), target, tol) == "arrived", cal.pose_ok((y, p), target, tol))

    def test_along_the_turn_it_reads_short_arrived_far(self):
        for _l, cue, _t, target in cal.RING_POSES:
            if target == (0.0, 0.0):
                continue
            seen = []
            for k in range(-10, 61):
                r = cal.reach((target[0] * k / 15, target[1] * k / 15), target)
                if not seen or seen[-1] != r:
                    seen.append(r)
            self.assertEqual(seen, ["short", "arrived", "far"], cue)

    def test_other_axis_is_not_too_far(self):
        self.assertEqual(cal.reach((-28.0, 25.0), LEFT), "aside")
        self.assertEqual(cal.reach((20.0, 0.0), LEFT), "short")
        self.assertEqual(cal.reach((25.0, 0.0), (0.0, 0.0)), "aside")
        self.assertIsNone(cal.reach(None, LEFT))


class Guide(unittest.TestCase):
    def setUp(self):
        self.g, self.t = guide.PoseGuide(), 100.0

    def run_for(self, s, pose=None, target=LEFT, key=1, **k):
        states = []
        for i in range(max(1, round(s / DT))):
            self.t += DT
            states.append(self.g.update(self.t, key, pose(i * DT) if callable(pose) else pose, target, **k))
        return states

    def test_turned_too_far_and_lost(self):
        self.run_for(0.8, lambda t: (-50.0 * t, 1.0))
        held = self.g.pose
        states = self.run_for(1.5)
        self.assertEqual(states[-1], "lost_far")
        self.assertNotIn("lost", states)
        self.assertEqual(self.g.pose, held)
        self.assertEqual(guide.word("lost_far", "Turn left"), guide.TOO_FAR)

    def test_fast_turn_lost_early_is_too_far(self):
        self.run_for(0.5, (0.0, 0.0))
        self.run_for(0.12, lambda t: (-90.0 * (t + DT), 0.0))
        self.assertEqual(self.run_for(0.6)[-1], "lost_far")

    def test_simply_gone(self):
        self.run_for(0.8, (-4.0, 1.0))
        held = self.g.pose
        self.assertEqual(self.run_for(1.0)[-1], "lost")
        self.assertEqual(self.g.pose, held)
        self.assertEqual(guide.word("lost", "Turn left"), guide.LOST)

    def test_leaving_from_a_held_pose_is_not_too_far(self):
        self.run_for(0.8, (-20.0, 0.0))
        self.assertEqual(self.run_for(1.0)[-1], "lost")

    def test_gives_up_and_eases_home_without_a_jump(self):
        self.run_for(0.8, (-30.0, 0.0))
        prev, biggest = self.g.pose, 0.0
        for _ in range(120):
            state = self.run_for(DT)[-1]
            biggest = max(biggest, math.dist(prev, self.g.pose)); prev = self.g.pose
        self.assertEqual((state, self.g.pose), ("searching", (0.0, 0.0)))
        self.assertLess(biggest, 2.0)

    def test_reduce_motion_never_drifts(self):
        self.g = guide.PoseGuide(still=True)
        self.run_for(0.5, (-30.0, 0.0))
        self.assertEqual(self.run_for(4.0)[-1], "searching")
        self.assertEqual(self.g.pose, (-30.0, 0.0))

    def test_a_blink_of_the_detector_changes_nothing(self):
        self.run_for(0.5, (-20.0, 0.0))
        self.assertEqual(set(self.run_for(0.2)), {"arrived"})

    def test_returning_face_does_not_leap(self):
        self.run_for(0.8, (-38.0, 0.0)); self.run_for(1.0)
        prev, biggest = self.g.pose, 0.0
        for _ in range(20):
            self.run_for(DT, (-5.0, 0.0))
            biggest = max(biggest, math.dist(prev, self.g.pose)); prev = self.g.pose
        self.assertLess(biggest, 5.0)
        self.assertEqual(self.g.pose, (-5.0, 0.0))

    def test_new_pose_forgets_too_far_but_not_the_place(self):
        self.run_for(0.8, (-38.0, 0.0)); self.run_for(1.0)
        self.assertEqual(self.g.state, "lost_far")
        states = self.run_for(1.0, key=2, target=(28.0, 0.0))
        self.assertNotIn("lost_far", states)
        self.assertEqual(self.g.pose, (-38.0, 0.0))

    def test_a_blink_as_the_pose_changes_does_not_carry_the_verdict_over(self):
        for last in ((-28.0, 0.0), (-45.0, 0.0)):                 # arrived, too far
            self.run_for(0.5, last, key=1); self.run_for(0.07, key=1)
            self.assertEqual(set(self.run_for(0.1, key=2, target=(28.0, 0.0))), {"short"})

    def test_never_seen_is_just_looking(self):
        self.assertEqual(set(self.run_for(1.0)), {"searching"})

    def test_a_dark_or_small_face_is_left_to_the_window(self):
        self.run_for(0.5, (-3.0, 0.0))
        self.assertEqual(self.run_for(4.0, blocked=True)[-1], "short")
        self.assertEqual(self.g.pose, (-3.0, 0.0))

    def test_a_face_shrunk_by_turning_is_too_far_not_small(self):
        self.run_for(0.8, (-37.0, 0.0))
        self.assertEqual(self.run_for(0.5, blocked=True)[-1], "lost_far")

    def test_band_edge_jitter_does_not_flicker(self):
        self.run_for(0.5, (-30.0, 0.0))
        self.assertEqual(set(self.run_for(1.0, lambda t: (-40.0 + 0.8 * math.sin(t * 40), 0.0))), {"arrived"})
        self.assertEqual(self.run_for(0.5, (-42.0, 0.0))[-1], "far")

    def test_lean_counts_on_width_not_pose(self):
        self.assertEqual(self.run_for(0.1, (0.0, 0.0), (0.0, 0.0), ok=False, directional=False)[-1], "short")
        self.assertEqual(self.run_for(0.1, None, (0.0, 0.0), ok=True, directional=False)[-1], "arrived")


if __name__ == "__main__":
    unittest.main()
