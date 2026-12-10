"""Brightness management: face metering, normalisation, exposure steering (fake camera)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from ward.engine import brightness  # noqa: E402
from ward.engine.detect import Box  # noqa: E402


class MeterTests(unittest.TestCase):
    def test_face_not_frame(self):
        frame = np.full((360, 640), 200, np.uint8)          # bright room
        frame[100:260, 240:400] = 20                         # dark face
        light = brightness.meter(frame, Box(240, 100, 160, 160))
        self.assertLess(light.mean, 30)
        self.assertEqual(light.state("ir"), "dark")
        self.assertEqual(brightness.FaceLight(110, 60, 180).state("ir"), "ok")
        self.assertEqual(brightness.FaceLight(60, 30, 100).state("ir"), "dim")
        self.assertEqual(brightness.FaceLight(240, 200, 255).state("rgb"), "blown")

    def test_clip_fraction_metered_and_blown_when_mean_in_band(self):
        # a face whose bright regions clip at 255 while the *mean* stays mid-band — the common
        # close-to-emitter case. meter() must report the clipped fraction and state() must call it
        # "blown" (not "ok") so the engine guides the user back / the shadow voter stays honest.
        frame = np.full((360, 640), 20, np.uint8)
        frame[100:180, 240:400] = 255                         # top half of the face clipped
        light = brightness.meter(frame, Box(240, 100, 160, 160))
        self.assertGreater(light.clip, 0.3)                   # ~half the inner face is clipped
        self.assertTrue(70.0 <= light.mean <= 150.0)          # mean sits inside the IR band…
        self.assertEqual(light.state("ir"), "blown")          # …yet it's correctly flagged blown
        # no clipping + in-band mean is still "ok"
        self.assertEqual(brightness.FaceLight(120, 80, 170, 0.0).state("ir"), "ok")
        # the clip threshold is the gate, not the p95/mean rule
        self.assertEqual(brightness.FaceLight(120, 80, 255, CLIP := brightness.CLIP_MAX).state("ir"), "blown")

    def test_normalise_identity_in_range_and_lifts_dark(self):
        ok = np.random.default_rng(0).integers(80, 160, (360, 640), dtype=np.uint8)
        self.assertIs(brightness.normalise(ok), ok)
        dark = (np.random.default_rng(1).integers(0, 40, (360, 640))).astype(np.uint8)
        out = brightness.normalise(dark)
        self.assertGreater(out.mean(), dark.mean() * 2)
        rgb = cv2.cvtColor(dark, cv2.COLOR_GRAY2RGB)
        self.assertGreater(brightness.normalise_rgb(rgb, dark).mean(), rgb.mean() * 2)


class FakeCap:
    """Camera with manual exposure support, like a typical UVC webcam."""
    def __init__(self, manual=True):
        self.props = {cv2.CAP_PROP_AUTO_EXPOSURE: 3.0, cv2.CAP_PROP_EXPOSURE: 250.0, cv2.CAP_PROP_GAIN: -1.0}
        self.manual = manual
    def get(self, p):
        return self.props.get(p, -1.0)
    def set(self, p, v):
        if p == cv2.CAP_PROP_EXPOSURE and not self.manual:
            return False
        self.props[p] = float(v)
        return True


class FirmwareCap(FakeCap):
    """Like the reference IR module: no exposure controls at all."""
    def __init__(self):
        self.props = {cv2.CAP_PROP_AUTO_EXPOSURE: -1.0, cv2.CAP_PROP_EXPOSURE: -1.0, cv2.CAP_PROP_GAIN: -1.0}
        self.manual = False


class GainCap(FakeCap):
    """A UVC camera that exposes a writable GAIN but no manual EXPOSURE (common)."""
    def __init__(self):
        self.props = {cv2.CAP_PROP_AUTO_EXPOSURE: 3.0, cv2.CAP_PROP_EXPOSURE: -1.0, cv2.CAP_PROP_GAIN: 100.0}
        self.manual = True
    def set(self, p, v):
        if p == cv2.CAP_PROP_EXPOSURE:
            return False                              # exposure not writable on this camera
        self.props[p] = float(v)
        return True


class ExposureTests(unittest.TestCase):
    def test_gain_only_camera_steers_gain(self):
        cap = GainCap()
        e = brightness.Exposure(cap, "rgb")
        self.assertTrue(e.manual)
        self.assertTrue(e.use_gain)                   # no exposure control → fall back to gain
        self.assertEqual(cap.props[cv2.CAP_PROP_GAIN], 100.0)   # restored to orig after probing
        e.last_step = 0.0
        self.assertTrue(e.steer(brightness.FaceLight(40, 10, 80)))  # dark face: take over, raise GAIN
        self.assertGreater(cap.props[cv2.CAP_PROP_GAIN], 100.0)
        self.assertEqual(cap.props[cv2.CAP_PROP_EXPOSURE], -1.0)    # exposure left untouched

    def test_probe_leaves_auto_and_steers_when_needed(self):
        cap = FakeCap()
        e = brightness.Exposure(cap, "rgb")
        self.assertTrue(e.manual)
        self.assertEqual(cap.props[cv2.CAP_PROP_AUTO_EXPOSURE], 3.0)     # restored to auto after probing
        self.assertEqual(cap.props[cv2.CAP_PROP_EXPOSURE], 250.0)
        # face in band: nothing happens
        self.assertFalse(e.steer(brightness.FaceLight(120, 80, 170)))
        # face too dark: takes over and raises exposure (bounded step)
        e.last_step = 0.0
        self.assertTrue(e.steer(brightness.FaceLight(40, 10, 80)))
        self.assertEqual(cap.props[cv2.CAP_PROP_AUTO_EXPOSURE], 1.0)
        self.assertGreater(cap.props[cv2.CAP_PROP_EXPOSURE], 250.0)
        self.assertLessEqual(cap.props[cv2.CAP_PROP_EXPOSURE], 250.0 * 1.6 + 1)
        e.restore()
        self.assertEqual(cap.props[cv2.CAP_PROP_AUTO_EXPOSURE], 3.0)

    def test_clipping_face_in_band_is_capped_down(self):
        # mean inside the band but the face clips → pull exposure DOWN (recover headroom), even
        # though the old mean-only rule would have left it alone.
        cap = FakeCap()
        e = brightness.Exposure(cap, "ir")
        e.last_step = 0.0
        self.assertTrue(e.steer(brightness.FaceLight(120, 60, 255, clip=0.5)))
        self.assertEqual(cap.props[cv2.CAP_PROP_AUTO_EXPOSURE], 1.0)   # took over
        self.assertLess(cap.props[cv2.CAP_PROP_EXPOSURE], 250.0)       # stepped down
        # an in-band, non-clipping face is still left alone
        e.last_step = 0.0
        self.assertFalse(e.steer(brightness.FaceLight(120, 80, 170, clip=0.0)))

    def test_firmware_auto_exposure_is_left_alone(self):
        cap = FirmwareCap()
        e = brightness.Exposure(cap, "ir")
        self.assertFalse(e.manual)
        self.assertFalse(e.steer(brightness.FaceLight(20, 5, 40)))
        self.assertFalse(e.steer(brightness.FaceLight(120, 60, 255, clip=0.6)))  # clipping: still a no-op
        self.assertIn("firmware", e.describe())


class EmbedInput(unittest.TestCase):
    """embed_rgb is the one crop-source enrol and auth share: identity in-range, normalised out."""

    def _frame(self, mean):
        import numpy as np
        g = np.full((64, 64), int(mean), np.uint8)
        rgb = np.stack([g, g, g], axis=-1)
        return rgb, g

    def test_in_range_is_identity_for_both_spectra(self):
        rgb, g = self._frame(120)                                   # inside [60, 190]
        for sp in ("ir", "rgb"):
            self.assertIs(brightness.embed_rgb(rgb, g, sp, 120.0), rgb)   # same object, untouched

    def test_out_of_range_is_normalised_not_raw(self):
        import numpy as np
        rgb, g = self._frame(20)                                   # dark, below the band
        ir = brightness.embed_rgb(rgb, g, "ir", 20.0)
        col = brightness.embed_rgb(rgb, g, "rgb", 20.0)
        self.assertEqual(ir.shape, rgb.shape); self.assertEqual(col.shape, rgb.shape)
        self.assertFalse(np.array_equal(ir, rgb))                  # IR luminance was normalised
        self.assertFalse(np.array_equal(col, rgb))                 # colour luminance was normalised

    def test_matches_the_auth_observe_logic(self):
        # the helper must stay byte-identical to engine.auth._observe's inline expression
        import numpy as np
        from ward.engine.auth import cv2_gray_to_rgb
        for mean in (20.0, 120.0, 230.0):
            rgb, g = self._frame(mean)
            gn = brightness.normalise(g, mean)
            ir_ref = rgb if gn is g else cv2_gray_to_rgb(gn)
            col_ref = brightness.normalise_rgb(rgb, g)
            self.assertTrue(np.array_equal(brightness.embed_rgb(rgb, g, "ir", mean), ir_ref))
            self.assertTrue(np.array_equal(brightness.embed_rgb(rgb, g, "rgb", mean), col_ref))


if __name__ == "__main__":
    unittest.main()
