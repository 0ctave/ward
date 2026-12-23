"""Text-flow enrollment pose capture: dim/blurred IR frames and alternating dark frames."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ward.engine import enroll, quality  # noqa: E402
from ward.engine.capture import Frame  # noqa: E402
from ward.engine.detect import Box  # noqa: E402


class FakeCap:
    def __init__(self, frames):
        self.spectra = ["ir"]
        self.frames = list(frames)
        self.n = 0

    def read_set(self, sync=True):
        i = min(self.n, len(self.frames) - 1)
        self.n += 1
        return {"ir": self.frames[i]}


class FakeModels:
    max_height = 320

    def __init__(self):
        self.embedded = 0

    def detect(self, gray):
        return Box(100, 50, 120, 120)

    def embed(self, rgb, box):
        self.embedded += 1
        v = np.ones(8, dtype=float)
        return v / np.linalg.norm(v)


def frame(mean: float) -> Frame:
    g = np.full((180, 320), mean, np.uint8)
    return Frame("ir", 0.0, g, cv2.cvtColor(g, cv2.COLOR_GRAY2RGB))


class CapturePoseTests(unittest.TestCase):
    def test_dim_ir_frame_rejected_as_blurred_by_quality_is_still_enrolled(self):
        f = frame(120)
        self.assertEqual(quality.measure(f.gray).reason(25), "blurred")
        res = enroll.capture_pose(FakeCap([f]), FakeModels(), {"ir_dark_threshold": 25},
                                  seconds=0.0, max_seconds=0.5)
        self.assertIn("ir", res.embeddings)
        self.assertEqual(res.problems, [])

    def test_dark_frames_are_skipped_then_lit_frames_are_used(self):
        frames = [frame(0), frame(0), frame(0), frame(120)]
        models = FakeModels()
        res = enroll.capture_pose(FakeCap(frames), models, {"ir_dark_threshold": 25},
                                  seconds=0.0, max_seconds=0.5)
        self.assertIn("ir", res.embeddings)
        self.assertEqual(res.problems, [])
        self.assertGreaterEqual(models.embedded, 9)     # kept sampling until enough usable candidates

    def test_only_dark_frames_report_dark(self):
        res = enroll.capture_pose(FakeCap([frame(0)]), FakeModels(), {"ir_dark_threshold": 25},
                                  seconds=0.0, max_seconds=0.02)
        self.assertNotIn("ir", res.embeddings)
        self.assertIn("ir: frames too dark", res.problems)


if __name__ == "__main__":
    unittest.main()
