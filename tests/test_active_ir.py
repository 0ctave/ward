"""Active-IR challenge (liveness/active_ir.py): the random emitter-modulation correlation verdict."""
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp())
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

from ward.engine import config
from ward.engine.detect import Box
from ward.engine.liveness import Result, active_ir

BOX = Box(20, 20, 60, 60)
PATTERN = [True, False, True, True, False, False]


def frames(levels, w=120, h=120, box=BOX):
    """One gray frame per level; the face ROI is filled to `level`, the surround to a mid grey."""
    out = []
    for lv in levels:
        g = np.full((h, w), 90, np.uint8)
        g[box.y:box.y + box.h, box.x:box.x + box.w] = np.uint8(np.clip(lv, 0, 255))
        out.append(g)
    return out


class Verdict(unittest.TestCase):
    def test_live_face_tracking_the_pattern_passes(self):
        levels = [180 if on else 70 for on in PATTERN]        # bright under LEDs, dim without
        v = active_ir.verdict(PATTERN, frames(levels), BOX)
        self.assertEqual(v.result, Result.PASS)
        self.assertGreaterEqual(v.metric, active_ir.PASS_CORR)

    def test_static_replay_with_no_response_abstains(self):
        levels = [120 + (i % 2) for i in range(len(PATTERN))]  # flat ± a hair of noise, ignores the LEDs
        v = active_ir.verdict(PATTERN, frames(levels), BOX)
        self.assertEqual(v.result, Result.ABSTAIN)             # no gap → cannot confirm; never counts against

    def test_inverted_response_fails(self):
        levels = [70 if on else 180 for on in PATTERN]         # dims when the LEDs turn ON — adversarial
        v = active_ir.verdict(PATTERN, frames(levels), BOX)
        self.assertEqual(v.result, Result.FAIL)

    def test_saturated_face_abstains(self):
        levels = [255 if on else 251 for on in PATTERN]        # clipped: no headroom to measure a gap
        v = active_ir.verdict(PATTERN, frames(levels), BOX)
        self.assertEqual(v.result, Result.ABSTAIN)

    def test_too_few_steps_abstains(self):
        self.assertEqual(active_ir.verdict([True, False], frames([180, 70]), BOX).result, Result.ABSTAIN)

    def test_one_sided_pattern_abstains(self):
        pat = [True, True, True, False]                        # only one OFF frame (< MIN_PER_STATE)
        self.assertEqual(active_ir.verdict(pat, frames([180, 180, 180, 70]), BOX).result, Result.ABSTAIN)

    def test_face_leaving_the_frame_abstains(self):
        grays = frames([180 if on else 70 for on in PATTERN])
        v = active_ir.verdict(PATTERN, grays[:-1] + [None], BOX)
        self.assertEqual(v.result, Result.ABSTAIN)

    def test_missing_inputs_abstain(self):
        self.assertEqual(active_ir.verdict(PATTERN, frames([0] * 6), None).result, Result.ABSTAIN)
        self.assertEqual(active_ir.verdict(PATTERN, [], BOX).result, Result.ABSTAIN)


class Config(unittest.TestCase):
    def test_active_ir_is_off_by_default(self):
        self.assertFalse(config.DEFAULTS["liveness"]["active_ir"])
        self.assertEqual(config.DEFAULTS["liveness"]["active_ir_steps"], 6)


if __name__ == "__main__":
    unittest.main()
