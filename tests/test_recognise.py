"""Pluggable recogniser (DESIGN.md §6.4a): alignment, distance scaling, store identity, installer."""
import hashlib
import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp())
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

from ward.engine import recognise, store
from ward.engine.detect import Box, Models


class Alignment(unittest.TestCase):
    def test_template_points_land_on_the_template(self):
        # a face drawn at 2x scale, rotated 10°, shifted: its 5 points must map back onto TEMPLATE
        th = np.deg2rad(10); R = np.array([[np.cos(th), -np.sin(th)], [np.sin(th), np.cos(th)]], dtype=np.float32)
        pts = (recognise.TEMPLATE @ R.T) * 2.0 + np.array([40, 30], dtype=np.float32)
        img = np.zeros((400, 400, 3), np.uint8)
        for (x, y) in pts:
            img[int(y) - 2:int(y) + 3, int(x) - 2:int(x) + 3] = 255
        crop = recognise.align(img, pts)
        self.assertEqual(crop.shape, (112, 112, 3))
        for (x, y) in recognise.TEMPLATE:
            self.assertGreater(crop[int(round(y)), int(round(x))].max(), 0, (x, y))

    def test_three_point_alignment_uses_eyes_and_nose(self):
        pts = recognise.TEMPLATE[:3] * 1.5 + 10
        img = np.zeros((300, 300, 3), np.uint8)
        crop = recognise.align(img, pts)
        self.assertEqual(crop.shape, (112, 112, 3))

    def test_box_scaling_keeps_landmarks(self):
        b = Box(10, 10, 20, 20, np.array([[1.0, 2.0]] * 5, dtype=np.float32)).scaled(2.0)
        self.assertEqual((b.x, b.w), (20, 40)); self.assertEqual(b.lm5[0].tolist(), [2.0, 4.0])
        self.assertIsNone(Box(1, 1, 1, 1).scaled(2.0).lm5)


class Scaling(unittest.TestCase):
    def test_scale_factor_maps_radius_to_dlib(self):
        self.assertAlmostEqual(recognise.scale_factor(recognise.ARCFACE_RADIUS) * recognise.ARCFACE_RADIUS, 0.6)
        self.assertEqual(recognise.scale_factor(0.6), 1.0)

    def test_store_scales_distances(self):
        a = np.zeros(512); a[0] = 1.0
        b = np.zeros(512); b[1] = 1.0                         # raw distance sqrt(2)
        st = store.Store(user="t", recogniser="arcface:mbf", scale=0.5)
        st.add("C/level", "ir", a, 0.9, None, samples=[a])
        d, label = st.min_distance(b, "ir")
        self.assertAlmostEqual(d, np.sqrt(2) * 0.5); self.assertEqual(label, "C/level")
        self.assertAlmostEqual(st.distance(a, b), np.sqrt(2) * 0.5)
        self.assertEqual(st.dim, 512)

    def test_models_default_is_dlib_and_scale_one(self):
        m = Models("yunet", 320)
        self.assertEqual(m.recogniser_kind, "dlib"); self.assertEqual(m.recogniser_name, recognise.DLIB_NAME)
        self.assertEqual(m.distance_scale, 1.0)
        self.assertEqual(Models("yunet", 320, recogniser="bogus").recogniser_kind, "dlib")

    def test_sface_is_a_selectable_kind_and_maps_to_dlib_units(self):
        self.assertEqual(Models("yunet", 320, recogniser="sface").recogniser_kind, "sface")
        self.assertAlmostEqual(recognise.scale_factor(recognise.SFACE_RADIUS) * recognise.SFACE_RADIUS, 0.6)

    def test_sface_gates_stay_clear_of_strangers(self):
        """Measured on LFW: strangers reach raw 1.027 once in 10,000 tries, 1.086 once in 1,000."""
        from ward.engine import calibration as cal
        k = recognise.scale_factor(recognise.SFACE_RADIUS)
        self.assertLess(cal.GATE_MAX / k, 1.027)               # the loosest gate Ward ever sets
        self.assertGreater(0.40 / k, 0.88)                     # the default gate is usable, not dlib's in disguise
        self.assertLess(cal.OTHER_FACE_DIST / k, 2 ** 0.5)     # an unrelated face still counts as someone else


class SFaceBackend(unittest.TestCase):
    def test_missing_model_is_a_clear_error(self):
        self.assertFalse(recognise.sface_available())
        with self.assertRaises(FileNotFoundError):
            recognise.SFace(Path(os.environ["WARD_ETC"]) / "does-not-exist.onnx")

    def test_opencv_gets_bgr(self):
        """The engine carries RGB; FaceRecognizerSF.feature() wants BGR."""
        class Rec:
            def feature(self, img):
                self.seen = img
                return np.ones((1, 128), np.float32)
        sf = recognise.SFace.__new__(recognise.SFace); sf.rec = Rec()
        red = np.zeros((112, 112, 3), np.uint8); red[..., 0] = 200
        sf.embed_aligned(red)
        self.assertEqual(sf.rec.seen[0, 0].tolist(), [0, 0, 200])
        self.assertTrue(sf.rec.seen.flags["C_CONTIGUOUS"])

    def test_checksum_is_enforced(self):
        with self.assertRaises(RuntimeError):
            recognise.install_sface(fetch=lambda url: b"not a model", say=lambda *_: None)
        self.assertFalse(recognise.sface_available())

    def test_faces_from_the_swapped_colours_are_refused(self):
        """Either version must refuse the other's store: the password, not a wrong reading."""
        self.assertNotEqual(recognise.SFACE_STORE, "sface")
        self.assertEqual(recognise.store_name("sface"), recognise.SFACE_STORE)
        self.assertEqual(recognise.store_name("dlib"), recognise.DLIB_NAME)
        st = store.Store(user="sfold", path=store.config.MODELS_DIR / "sfold.json", recogniser="sface")
        st.add("front", "ir", np.ones(128) / np.sqrt(128), 1.0); st.save()
        with self.assertRaises(store.StoreError) as e:
            store.load("sfold", recognise.SFACE_STORE)
        self.assertEqual(e.exception.saved_for, "sface")

    def test_a_store_loads_in_wards_units_without_being_told(self):
        """`ward calibrate` loaded it unscaled and so measured the loosest gate there is."""
        for kind, radius in (("sface", recognise.SFACE_RADIUS), ("arcface", recognise.ARCFACE_RADIUS), ("dlib", 0.6)):
            self.assertAlmostEqual(store.load("nobody", recognise.store_name(kind)).scale, 0.6 / radius)

    def test_store_refuses_a_sface_mismatch(self):
        st = store.Store(user="sfident", path=store.config.MODELS_DIR / "sfident.json", recogniser=recognise.SFACE_STORE)
        st.add("C/level", "ir", np.ones(128) / np.sqrt(128), 0.9, None)
        st.save()
        with self.assertRaises(store.StoreError):
            store.load("sfident")                              # default = dlib space
        back = store.load("sfident", recognise.SFACE_STORE, recognise.scale_factor(recognise.SFACE_RADIUS))
        self.assertEqual(back.recogniser, recognise.SFACE_STORE); self.assertEqual(back.dim, 128)

    def test_real_model_when_present(self):
        """If the pinned SFace ONNX is already on disk (scratchpad), run it end to end."""
        root = Path("/tmp/claude-1000")
        cand = [p for p in root.glob("**/sface*.onnx")
                if recognise.sha256_of(p) == recognise.SFACE_SHA256] if root.exists() else []
        if not cand:
            self.skipTest("model not on disk")
        sf = recognise.SFace(cand[0])
        a = sf.embed_aligned(np.full((112, 112, 3), 120, np.uint8))
        b = sf.embed_aligned(np.full((112, 112, 3), 121, np.uint8))
        self.assertEqual(a.shape, (128,)); self.assertAlmostEqual(float(np.linalg.norm(a)), 1.0, places=5)
        self.assertLess(float(np.linalg.norm(a - b)), 0.3)     # near-identical inputs → near-identical embeddings


class StoreIdentity(unittest.TestCase):
    def test_store_refuses_another_recogniser(self):
        os.environ["WARD_ETC"]  # set at import
        st = store.Store(user="ident", path=store.config.MODELS_DIR / "ident.json", recogniser="arcface:mbf")
        st.add("C/level", "ir", np.ones(512) / np.sqrt(512), 0.9, None)
        st.save()
        with self.assertRaises(store.StoreError):
            store.load("ident")                               # default = dlib space
        back = store.load("ident", "arcface:mbf", 0.55)
        self.assertEqual(back.recogniser, "arcface:mbf"); self.assertEqual(back.scale, 0.55); self.assertEqual(back.dim, 512)


class Installer(unittest.TestCase):
    def test_checksums_are_enforced(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("w600k_mbf.onnx", b"not a model")
        data = buf.getvalue()
        with self.assertRaises(RuntimeError):
            recognise.install("mbf", fetch=lambda url: data, say=lambda *_: None)   # zip hash differs from the pin
        with self.assertRaises(ValueError):
            recognise.install("nope", fetch=lambda url: data, say=lambda *_: None)
        self.assertFalse(recognise.available())

    def test_real_model_when_present(self):
        """If the pinned pack was already downloaded into the scratchpad, run it end to end."""
        cand = [p for p in Path("/tmp/claude-1000").glob("**/buffalo_sc/w600k_mbf.onnx")] if Path("/tmp/claude-1000").exists() else []
        if not cand:
            self.skipTest("model not on disk")
        self.assertEqual(recognise.sha256_of(cand[0]), recognise.PACKS["mbf"]["sha256"])
        arc = recognise.ArcFace(cand[0])
        a = arc.embed_aligned(np.full((112, 112, 3), 120, np.uint8))
        b = arc.embed_aligned(np.full((112, 112, 3), 121, np.uint8))
        self.assertEqual(a.shape, (512,)); self.assertAlmostEqual(float(np.linalg.norm(a)), 1.0, places=5)
        self.assertLess(float(np.linalg.norm(a - b)), 0.3)         # near-identical inputs → near-identical embeddings


if __name__ == "__main__":
    unittest.main()
