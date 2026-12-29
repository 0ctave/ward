import importlib.util
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("pose_record", os.path.join(ROOT, "tools", "pose_record.py"))
pr = importlib.util.module_from_spec(spec); spec.loader.exec_module(pr)


def landmarks(yaw=0.0, pitch=0.0):
    """Points whose nose tip moves the way the estimator expects (image space, camera convention)."""
    lm = np.tile([320.0, 200.0], (68, 1))
    lm[36:42], lm[42:48] = [280, 160], [360, 160]
    lm[48], lm[54], lm[51], lm[57] = [290, 240], [350, 240], [320, 238], [320, 242]
    lm[30] = [320 + yaw, 202 - pitch]
    lm[31], lm[35] = lm[30] + [-10, 6], lm[30] + [10, 6]
    return lm


class Box:
    x, y, w, h = 240, 100, 160, 200
    lm5 = np.array([[280, 160], [360, 160], [320, 202], [290, 240], [350, 240]], float)


class PoseRecord(unittest.TestCase):
    STEPS = [("rest", "a", 1.0), ("up", "b", 1.0), ("left", "c", 1.0)]

    def run_it(self, seen=True):
        t = [0.0]

        def clock():
            t[0] += 0.02
            return t[0]
        cap = types.SimpleNamespace(spectra=["ir", "rgb"], close=lambda: None)
        frame = types.SimpleNamespace(gray=np.full((400, 640), 120, np.uint8))
        frame.gray[::2] = 40
        cap.read_one = lambda sp, flush=0: frame

        def lm68(gray, box):
            return landmarks() if t[0] < 1.0 else landmarks(pitch=12) if t[0] < 2.0 else landmarks(yaw=15)
        models = types.SimpleNamespace(max_height=320, has_dlib=True, detect=lambda g, p: Box() if seen else None, landmarks68=lm68)
        cfg = {"cameras": {"ir_dark_threshold": 10, "rgb_dark_threshold": 10}}
        return cap, models, cfg, clock

    def test_rows_hold_numbers_only_and_both_cameras(self):
        cap, models, cfg, clock = self.run_it()
        d = pr.record(cap, models, cfg, None, self.STEPS, say=lambda *_: None, clock=clock)
        self.assertEqual({r["cam"] for r in d["rows"]}, {"ir", "rgb"})
        self.assertEqual({k for r in d["rows"] for k in r}, {"t", "step", "label", "cam", "mean", "sharp", "box", "lm5", "lm68"})
        json.dumps(d)

    def test_readings_are_relative_and_signed_as_seen(self):
        cap, models, cfg, clock = self.run_it()
        r = pr.readings(pr.record(cap, models, cfg, None, self.STEPS, say=lambda *_: None, clock=clock))["ir"]
        self.assertGreater(r["up"][1], 5)
        self.assertLess(abs(r["up"][0]), 2)
        self.assertLess(r["left"][0], -5)          # camera-right is the user's left: negative on screen

    def test_saves_a_private_file_and_nothing_without_a_face(self):
        with tempfile.TemporaryDirectory() as d:
            for seen, rc in ((True, 0), (False, 1)):
                cap, models, cfg, clock = self.run_it(seen)
                rec = pr.record
                out = os.path.join(d, f"{seen}.json")
                with mock.patch.object(pr, "open_cameras", lambda: (cap, models, cfg, None)), \
                        mock.patch.object(pr, "record", lambda *a: rec(*a, self.STEPS, say=lambda *_: None, clock=clock)), \
                        mock.patch.object(sys, "stdout"):
                    self.assertEqual(pr.main(["--out", out]), rc)
                self.assertEqual(os.path.exists(out), seen)
                if seen:
                    self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
