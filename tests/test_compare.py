"""`ward recogniser compare` without a camera or a model: synthetic embeddings and a patched detector."""
import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from ward import compare
from ward.engine import recognise
from ward.engine.capture import Frame
from ward.engine.detect import Box, Models


def person(seed, spread, n, dim=128, far=1.0):
    """n unit embeddings around one direction; `spread` = how much this person varies."""
    c = np.random.default_rng(seed).normal(size=dim); c /= np.linalg.norm(c)
    base = np.zeros(dim); base[0] = 1.0
    c = base + far * c; c /= np.linalg.norm(c)
    v = c + np.random.default_rng(seed + 1000).normal(size=(n, dim)) * spread / np.sqrt(dim)
    return (v / np.linalg.norm(v, axis=1, keepdims=True)).tolist()


def a_take(name, seed, kinds, n=24):
    """kinds: {recogniser: (spread, far)}"""
    part = lambda k: {"ir": {"q": [1.0] * n, "pose": [[(i % 5 - 2) * 12.0, 0.0] for i in range(n)],
                             **{r: person(seed, s, 2 * n, far=f)[k * n:(k + 1) * n] for r, (s, f) in kinds.items()}}}
    return {"name": name, "models": part(0), "probes": part(1)}


class Numbers(unittest.TestCase):
    def test_the_one_that_separates_people_wins(self):
        kinds = {"dlib": (0.5, 0.9), "sface": (0.5, 3.0)}                # dlib here puts people closer together
        rows = {r["recogniser"]: r for r in compare.results([a_take(n, i, kinds) for i, n in enumerate("abc")], 4)}
        self.assertGreater(rows["sface"]["apart"], rows["dlib"]["apart"])
        self.assertEqual(rows["sface"]["own_n"], 18)                     # 24 frames, 4 per try, three people
        self.assertTrue(compare.surely_better(rows["sface"], rows["dlib"]))

    def test_the_scale_of_a_recogniser_decides_nothing(self):
        takes = []
        for n, seed in (("a", 1), ("b", 2)):
            t = a_take(n, seed, {"dlib": (0.4, 2.0)})
            for p in ("models", "probes"):
                t[p]["ir"]["sface"] = t[p]["ir"]["arcface"] = t[p]["ir"]["dlib"]
            takes.append(t)
        rows = compare.results(takes, 4)
        self.assertEqual(len({round(r["apart"], 6) for r in rows}), 1)
        self.assertIn("No clear difference", compare.verdict(rows))

    def test_equal_ones_rarely_get_a_winner(self):
        """Two recognisers with the same truth and different luck, the same strangers for both."""
        rng, named = np.random.default_rng(3), 0
        for _ in range(60):
            mk = lambda: {"_own": np.repeat(rng.normal(0.2, 0.03, 8), 2), "_other": np.repeat(rng.normal(0.7, 0.05, 8), 2)}
            a, b = mk(), mk()
            named += compare.surely_better(a, b) or compare.surely_better(b, a)
        self.assertLess(named, 60 * 0.2)

    def row(self, kind, **kw):
        return {"camera": "ir", "recogniser": kind, "people": 2, "own_n": 9, "other_n": 9, "apart": 5.0, "let_in_0.4": 0.0, "missed_0.45": 0.0,
                "_own": np.linspace(0.1, 0.2, 9), "_other": np.linspace(0.6, 0.7, 9), **kw}

    def test_letting_a_stranger_in_never_wins(self):
        v = compare.verdict([self.row("dlib", apart=9.0, **{"let_in_0.4": 0.1}), self.row("sface")])
        self.assertIn("dlib let someone else in", v); self.assertIn("Only SFace", v)
        self.assertIn("None of them", compare.verdict([self.row(k, **{"let_in_0.4": 0.1}) for k in ("dlib", "sface")]))
        self.assertIn("Only dlib", compare.verdict([self.row("dlib"), self.row("sface", **{"missed_0.45": 0.5})]))

    def test_no_winner_without_grounds(self):
        k = {"dlib": (0.3, 1.0), "sface": (0.3, 1.0)}
        self.assertIn("Only one person", compare.verdict(compare.results([a_take("a", 1, k)], 4)))
        late = [a_take("a", 1, {"dlib": (0.3, 1.0)}), a_take("b", 2, k)]
        self.assertIn("not comparable", compare.verdict(compare.results(late, 4)))     # SFace never saw a
        self.assertEqual(compare.verdict([]), "Nothing measured yet.")

    def test_two_takes_of_one_person_are_not_strangers(self):
        k = {"dlib": (0.3, 1.0), "sface": (0.3, 1.0)}
        self.assertTrue(all(r["other_n"] == 0 for r in compare.results([a_take("a", 1, k), a_take("a", 1, k)], 4)))
        self.assertEqual({compare.clean_name(n) for n in ("Alex", "alex ", "ALEX")}, {"alex"})


class Taking(unittest.TestCase):
    def test_the_kept_face_embeds_like_the_whole_frame(self):
        """Cut out or not, the aligned crop a recogniser gets must be the same picture."""
        rgb = np.random.default_rng(0).integers(0, 255, (360, 640, 3), np.uint8)
        lm = np.array([[290, 150], [340, 150], [315, 180], [295, 205], [335, 205]], np.float32)
        shot = compare._Keep("yunet", 320).embed(rgb, Box(260, 100, 110, 140, lm))
        self.assertLess(shot.rgb.size, rgb.size)
        np.testing.assert_allclose(recognise.align(shot.rgb, shot.box.lm5).astype(int), recognise.align(rgb, lm).astype(int), atol=2)

    def test_take_goes_through_the_engine(self):
        from ward.engine import config
        from ward.engine.auth import Engine
        cfg = config.load(); cfg["recognition"]["detector"] = "yunet"
        g = np.full((360, 640), 120, np.uint8); g[::2, ::3] = 150
        lm = np.array([[290, 150], [340, 150], [315, 180], [295, 205], [335, 205]], np.float32)

        class Cap:
            t = 0.0

            def read_set(self, pair_drop=True):
                assert not pair_drop
                Cap.t += 0.05
                return {"ir": Frame("ir", Cap.t, g, np.dstack([g] * 3))}

            def meter(self, sp, gray, box):
                from ward.engine import brightness
                return brightness.meter(gray, box)
        keep = compare._Keep("yunet", 320)
        with mock.patch.object(Models, "detect", lambda *a, **k: Box(260, 100, 110, 140, lm)), \
             mock.patch.object(compare.time, "monotonic", lambda: Cap.t):
            rows = compare.take(Cap(), Engine(cfg, keep), seconds=2.0)
        self.assertEqual(set(rows), {"ir"}); self.assertIn(len(rows["ir"]), range(7, 12))        # 0.2 s apart, not every frame
        m = mock.Mock(); m.embed.return_value = np.ones(128)
        out = compare.measure(rows, {"sface": m})
        self.assertEqual(len(out["ir"]["sface"]), len(rows["ir"]))
        json.dumps(out)                                                                           # numbers only, no picture


    def test_says_when_it_is_too_dark(self):
        cap = mock.Mock(spectra=["ir", "rgb"])
        self.assertTrue(compare.too_dark("rgb", {"ir": [False] * 9, "rgb": [False] + [True] * 8}, cap))
        self.assertFalse(compare.too_dark("rgb", {"ir": [False] * 9, "rgb": [False] * 9}, cap))       # light enough, just no face
        cap.spectra = ["ir"]                                                                              # given up in the dark
        self.assertTrue(compare.too_dark("rgb", {"ir": [False] * 9, "rgb": [False]}, cap))
        self.assertFalse(compare.too_dark("ir", {"ir": [False] * 9, "rgb": [False]}, cap))


class Files(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()) / "compare"
        p = mock.patch.object(compare, "folder", lambda: self.d); p.start(); self.addCleanup(p.stop)

    def run_main(self, *a):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = compare.main(*a)
        return rc, out.getvalue()

    def test_save_is_private_and_forget_takes_only_that_name(self):
        k = {"dlib": (0.3, 1.0), "sface": (0.3, 1.0)}
        for i, n in enumerate(("a", "b")):
            t = a_take(n, i, k); f = compare.save(n, {"models": t["models"], "probes": t["probes"]})
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.d).st_mode), 0o700)
        rc, out = self.run_main(); self.assertEqual(rc, 0); self.assertIn("SFace", out); self.assertIn("Two people", out)
        rc, out = self.run_main("nobody", True, True); self.assertEqual(rc, 1); self.assertIn("nothing was deleted", out)
        (self.d / "a-20260101-000000.json").write_text("{broken")
        self.assertIn("cannot be read", self.run_main()[1])
        self.assertEqual(self.run_main("A ", True, True)[0], 0)                                  # any spelling, the damaged file too
        self.assertFalse(list(self.d.glob("a-*")))
        self.assertEqual([t["name"] for t in compare.load()], ["b"])
        self.run_main("", True, True); self.assertEqual(compare.load(), [])

    def test_another_version_is_left_out(self):
        t = a_take("a", 1, {"dlib": (0.3, 1.0), "arcface": (0.3, 1.0)})
        with mock.patch.object(recognise, "installed_variant", lambda: "mbf"):
            compare.save("a", {"models": t["models"], "probes": t["probes"]})
        with mock.patch.object(recognise, "installed_variant", lambda: "r50"), contextlib.redirect_stdout(io.StringIO()):
            back, = compare.load()
        self.assertNotIn("arcface", back["models"]["ir"]); self.assertIn("dlib", back["probes"]["ir"])

    def test_names_and_missing_model(self):
        self.assertEqual(self.run_main("../x")[0], 1); self.assertEqual(self.run_main(".x")[0], 1)
        with mock.patch.object(compare, "installed", lambda: ["dlib"]):
            rc, out = self.run_main("alex")
        self.assertEqual(rc, 1); self.assertIn("install sface", out); self.assertFalse(self.d.exists())


if __name__ == "__main__":
    unittest.main()
