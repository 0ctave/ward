"""Head pose from the detector's five points. The numbers come from a real recording (2026-12-29); the
points here are drawn from its summary, not from anyone's face."""
import unittest

import numpy as np

from ward.engine import pose
from ward.engine.detect import Box

EYES = 40.0


def box(nose_x=0.0, nose_y=0.51, in_box=0.49, eyes=EYES, drop=43.0, roll=0.0):
    """nose_x: sideways, in eye distances. nose_y: share of the way from eyes to mouth. in_box: height in the box."""
    n = np.array([nose_x * eyes, nose_y * drop])
    pts = np.array([[-eyes / 2, 0], [eyes / 2, 0], n, [-eyes / 3, drop], [eyes / 3, drop]])
    c, s = np.cos(np.radians(roll)), np.sin(np.radians(roll))
    pts = pts @ np.array([[c, s], [-s, c]]) + [320, 180]
    side = 98
    return Box(270, int(round(pts[2, 1] - in_box * side)), side, side, pts.astype(np.float32))


class FromDetector(unittest.TestCase):
    rest = pose.from_detector(box())

    def rel(self, **kw):
        p = pose.from_detector(box(**kw))
        return p.yaw - self.rest.yaw, p.pitch - self.rest.pitch

    def test_level_is_near_zero(self):
        self.assertLess(max(abs(self.rest.yaw), abs(self.rest.pitch), abs(self.rest.roll)), 3)

    def test_measured_up_and_down_keep_their_sign(self):
        self.assertGreater(self.rel(nose_y=0.43, in_box=0.38)[1], 9)          # what dlib's points called down
        self.assertLess(self.rel(nose_y=0.67, in_box=0.62)[1], -15)

    def test_yaw_matches_the_narrowing_of_the_eyes(self):
        for nose_x, eyes, angle in ((0.27, 0.87, 30), (0.45, 0.72, 44), (-0.45, 0.72, -44)):
            self.assertAlmostEqual(self.rel(nose_x=nose_x, eyes=EYES * eyes)[0], angle, delta=5)

    def test_a_turn_alone_is_not_up(self):
        self.assertLess(abs(self.rel(nose_x=-0.45, nose_y=0.43, in_box=0.48, eyes=30)[1]), 7.2)

    def test_roll_does_not_leak(self):
        yaw, pitch = self.rel(roll=12)
        self.assertLess(abs(yaw), 2); self.assertLess(abs(pitch), 3)
        self.assertAlmostEqual(pose.from_detector(box(roll=12)).roll, 12, delta=0.5)

    def test_no_points_no_pose(self):
        self.assertIsNone(pose.from_detector(Box(0, 0, 90, 90)))


class PointsAgree(unittest.TestCase):
    def test_frontal_layout_on_a_turned_face_is_refused(self):
        turned = box(nose_x=0.63, eyes=19)
        good, slid = pose.stub68_from5(turned.lm5), pose.stub68_from5(box().lm5)
        self.assertTrue(pose.points_agree(good, turned))
        self.assertTrue(pose.points_agree(good + 5, turned))
        slid[30] = turned.lm5[2] + [30, 0]
        self.assertFalse(pose.points_agree(slid, turned))
        self.assertTrue(pose.points_agree(slid, Box(0, 0, 90, 90)))          # nothing to compare with


if __name__ == "__main__":
    unittest.main()
