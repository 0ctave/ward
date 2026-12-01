"""Replay harness (roadmap L7): record → replay round trip, and the whole engine loop on recorded frames."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

from ward.engine import config, replay, store
from ward.engine.capture import CaptureError, Frame


def _frames(level: int, n: int = 6, size=(120, 160)):
    """n frame sets of flat grey `level` (no face) for IR and RGB."""
    d = Path(tempfile.mkdtemp())
    rec = replay.Recorder(d)
    for _ in range(n):
        g = np.full(size, level, np.uint8)
        rgb = np.repeat(g[..., None], 3, axis=2)
        rec.write({"ir": Frame("ir", 0.0, g, rgb), "rgb": Frame("rgb", 0.0, g, rgb)})
    rec.close()
    return d


class RoundTrip(unittest.TestCase):
    def test_record_then_replay(self):
        d = _frames(90, n=4)
        self.assertEqual(len(json.loads((d / "index.json").read_text())), 4)
        rc = replay.ReplayCapture(d)
        self.assertEqual(rc.spectra, ["ir", "rgb"])
        fs = rc.read_set()
        self.assertEqual(set(fs), {"ir", "rgb"}); self.assertEqual(int(fs["ir"].gray.mean()), 90)
        self.assertEqual(fs["rgb"].rgb.shape, (120, 160, 3))
        for _ in range(3):
            self.assertTrue(rc.read_set())
        self.assertEqual(rc.read_set(), {}); self.assertTrue(rc.exhausted)
        with self.assertRaises(CaptureError):
            replay.ReplayCapture(tempfile.mkdtemp())


class EngineOnReplay(unittest.TestCase):
    """Engine.authenticate end to end without a camera: the store has a model, frames have no face."""

    def _store(self, user):
        st = store.Store(user=user, path=store.path_for(user))
        e = np.random.default_rng(0).normal(size=128); e /= np.linalg.norm(e)
        st.add("C/level", "ir", e, 0.9, None, samples=[e]); st.add("C/level", "rgb", e, 0.9, None, samples=[e])
        st.save()

    def _run(self, d, user="replayuser"):
        from ward.engine.auth import Engine
        self._store(user)
        os.environ["WARD_REPLAY"] = str(d)
        try:
            cfg = config.load(); cfg["timing"]["window_ms"] = 400; cfg["timing"]["hard_timeout_ms"] = 800
            return Engine(cfg).authenticate(user)
        finally:
            del os.environ["WARD_REPLAY"]

    def test_dark_frames_end_in_dark(self):
        out = self._run(_frames(5))
        self.assertFalse(out.accepted); self.assertEqual(out.reason, "dark"); self.assertGreater(out.frames, 0)

    def test_blank_lit_frames_end_in_no_face(self):
        out = self._run(_frames(110))
        self.assertFalse(out.accepted); self.assertEqual(out.reason, "no-face")
        self.assertIn(out.reason, open(os.environ["WARD_LOG"]).read())          # one log line per attempt

    def test_missing_recording_is_a_camera_failure(self):
        out = self._run(Path(tempfile.mkdtemp()))
        self.assertEqual(out.reason, "camera")


class RecordAttempts(unittest.TestCase):
    """behaviour.record_dir saves each attempt's frames for offline replay, self-capped at RECORD_CAP."""

    def _store(self, user):
        st = store.Store(user=user, path=store.path_for(user))
        e = np.random.default_rng(2).normal(size=128); e /= np.linalg.norm(e)
        st.add("C/level", "ir", e, 0.9, None, samples=[e]); st.add("C/level", "rgb", e, 0.9, None, samples=[e]); st.save()

    def _run(self, recdir, user):
        from ward.engine.auth import Engine
        os.environ["WARD_REPLAY"] = str(_frames(110, n=4))
        try:
            cfg = config.load(); cfg["timing"]["window_ms"] = 400; cfg["timing"]["hard_timeout_ms"] = 800
            cfg["behaviour"]["record_dir"] = str(recdir)
            Engine(cfg).authenticate(user)
        finally:
            del os.environ["WARD_REPLAY"]

    def test_records_frames_for_replay(self):
        self._store("recuser")
        recdir = Path(tempfile.mkdtemp()) / "rec"
        self._run(recdir, "recuser")
        a0 = recdir / "attempt-00"
        self.assertTrue((a0 / "index.json").exists())
        self.assertTrue(list(a0.glob("*_ir.png")) and list(a0.glob("*_rgb.png")))
        # and it is replayable through the same engine
        self.assertTrue(replay.ReplayCapture(a0).read_set())

    def test_record_which_fail_discards_an_accepted_attempt(self):
        from ward.engine.auth import Engine
        from ward.engine.liveness import PASS
        self._store("failmode")
        recdir = Path(tempfile.mkdtemp()) / "rec"
        os.environ["WARD_REPLAY"] = str(_frames(110, n=4))
        try:
            cfg = config.load(); cfg["timing"]["window_ms"] = 400; cfg["timing"]["hard_timeout_ms"] = 800
            cfg["behaviour"]["record_dir"] = str(recdir); cfg["behaviour"]["record_which"] = "fail"
            eng = Engine(cfg)
            eng._decide = lambda *a, **k: (True, [PASS("cross")], {"ir": 0.20})   # force an accept
            eng._learn = lambda *a, **k: []
            eng._remember = lambda *a, **k: None
            out = eng.authenticate("failmode")
        finally:
            del os.environ["WARD_REPLAY"]
        self.assertTrue(out.accepted)
        self.assertEqual(list(recdir.glob("attempt-*")), [])      # accepted → discarded in record_which=fail

    def test_record_cap_is_configurable(self):
        from ward.engine.auth import Engine
        self._store("capcfg")
        recdir = Path(tempfile.mkdtemp()) / "rec"
        for _ in range(2):                                        # two failing (faceless) attempts
            os.environ["WARD_REPLAY"] = str(_frames(110, n=4))
            try:
                cfg = config.load(); cfg["timing"]["window_ms"] = 300; cfg["timing"]["hard_timeout_ms"] = 600
                cfg["behaviour"]["record_dir"] = str(recdir); cfg["behaviour"]["record_cap"] = 1
                Engine(cfg).authenticate("capcfg")
            finally:
                del os.environ["WARD_REPLAY"]
        self.assertEqual(len(list(recdir.glob("attempt-*"))), 1)  # record_cap=1 → only the first recorded

    def test_records_at_boundary_and_does_not_fill_gaps(self):
        from ward.engine.auth import RECORD_CAP
        self._store("gapuser")
        recdir = Path(tempfile.mkdtemp()) / "rec"
        for i in [0, 1, 2, 3, 5, 6, 7, 8, 9]:                  # 9 dirs (< cap), max index 9, a gap at 04
            (recdir / f"attempt-{i:02d}").mkdir(parents=True)
        self._run(recdir, "gapuser")
        self.assertTrue((recdir / "attempt-10" / "index.json").exists())   # next index = max+1, records
        self.assertFalse((recdir / "attempt-04").exists())                 # the gap is NOT overwritten/filled

    def test_self_caps_at_RECORD_CAP(self):
        from ward.engine.auth import RECORD_CAP
        self._store("capuser")
        recdir = Path(tempfile.mkdtemp()) / "rec"
        for i in range(RECORD_CAP):
            (recdir / f"attempt-{i:02d}").mkdir(parents=True)     # cap already reached
        self._run(recdir, "capuser")
        self.assertFalse((recdir / f"attempt-{RECORD_CAP:02d}").exists())   # nothing new recorded


class ShadowRetry(unittest.TestCase):
    """P3: a single shadow FAIL re-tests once before it sticks (transient false-positives cleared),
    but two FAILs still end the attempt as spoof:shadow. _decide is mocked so the loop's spoof
    handling is what's under test, not recognition."""

    def _run(self, decisions, user="shadowuser"):
        from ward.engine.auth import Engine
        st = store.Store(user=user, path=store.path_for(user))
        e = np.random.default_rng(1).normal(size=128); e /= np.linalg.norm(e)
        st.add("C/level", "ir", e, 0.9, None, samples=[e]); st.add("C/level", "rgb", e, 0.9, None, samples=[e]); st.save()
        os.environ["WARD_REPLAY"] = str(_frames(110, n=8))
        try:
            cfg = config.load(); cfg["timing"]["window_ms"] = 600; cfg["timing"]["hard_timeout_ms"] = 1200
            eng = Engine(cfg)
            it = iter(decisions)
            eng._decide = lambda *a, **k: next(it, None)      # None once exhausted = "keep collecting"
            return eng.authenticate(user)
        finally:
            del os.environ["WARD_REPLAY"]

    def test_single_shadow_fail_retries_and_is_not_spoof(self):
        from ward.engine.liveness import ABSTAIN, FAIL
        d = {"ir": 0.30}
        out = self._run([(False, [FAIL("shadow")], d),                 # first FAIL -> re-test, not sticky
                         (False, [ABSTAIN("shadow"), ABSTAIN("motion")], d)])   # cleared on re-test
        self.assertFalse(out.accepted)
        self.assertNotEqual(out.reason, "spoof:shadow")

    def test_two_shadow_fails_still_sticks_as_spoof(self):
        from ward.engine.liveness import FAIL
        d = {"ir": 0.30}
        out = self._run([(False, [FAIL("shadow")], d)] * 3)           # FAILs on the re-test too
        self.assertEqual(out.reason, "spoof:shadow")

    def test_cnn_fail_sticks_immediately_no_retry(self):
        from ward.engine.liveness import FAIL
        d = {"ir": 0.30}
        out = self._run([(False, [FAIL("cnn")], d),                   # cnn is already multi-frame-confirmed
                         (False, [FAIL("cnn")], d)])
        self.assertEqual(out.reason, "spoof:cnn")


if __name__ == "__main__":
    unittest.main()
