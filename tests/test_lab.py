"""Lab evaluator: policy decisions and the per-subject summary (no camera)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LAB", tempfile.mkdtemp(prefix="ward-lab-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ward.engine import lab  # noqa: E402


def sample(raw, w=None, thr=4.0, votes=(("cross", "PASS", ""), ("motion", "ABSTAIN", "")),
           subject="me", kind="genuine"):
    return lab.Sample(0.0, subject, "ir", {"ir": raw is not None}, {"ir": raw}, {"ir": "C/level"},
                      {"ir": w}, {"ir": thr if w is not None else None}, list(votes), {"ir": "ok"}, 0.0, 0.0,
                      kind=kind)


class PolicyTests(unittest.TestCase):
    """The lab now decides via the real presets (policy.decide_from_signals), not a private copy."""

    def setUp(self):
        self.ev = lab.LiveEvaluator.__new__(lab.LiveEvaluator)
        self.ev.thresholds = {"certainty": 0.40, "rgb_certainty": 0.38, "hard_cap": 0.55, "required_votes": 2}
        self.ev.cfg = {"recognition": {"whitened": True, "require_rgb_match": False,
                                       "certainty": 0.40, "rgb_certainty": 0.38, "hard_cap": 0.55},
                       "liveness": {"required_votes": 2, "require_liveness_when_available": False,
                                    "accept_strong_when_saturated": False}}
        self.ev.devices = {"ir": "/dev/videoX"}   # IR-only, like a night unlock

    def test_presets_differ_where_they_should(self):
        # a clean IR match: convenience + balanced accept (one PASS, no FAIL); strict needs RGB agreement
        # (absent here) and a STRONG voter (cross is not strong), so it rejects — matching auth.
        d, _ = self.ev.decide(sample(0.30))
        self.assertEqual((d["convenience"], d["balanced"], d["strict"]), (True, True, False))
        # over the gate but inside the whitened path: convenience/balanced accept, strict (no whitened) rejects
        d, r = self.ev.decide(sample(0.48, w=3.0))
        self.assertEqual((d["convenience"], d["balanced"], d["strict"]), (True, True, False))
        self.assertIn("balanced", r)
        d, _ = self.ev.decide(sample(0.48, w=5.0))                      # whitened too far → nobody
        self.assertFalse(any(d.values()))
        d, _ = self.ev.decide(sample(0.58, w=1.0))                      # beyond the hard cap → nobody
        self.assertFalse(any(d.values()))
        # a liveness FAIL rejects every preset
        d, r = self.ev.decide(sample(0.30, votes=(("cross", "FAIL", ""), ("motion", "PASS", ""))))
        self.assertFalse(any(d.values())); self.assertIn("hold", r)
        d, _ = self.ev.decide(sample(None))
        self.assertFalse(any(d.values()))

    def test_sliders_change_decisions(self):
        s = sample(0.42, w=9.0)                                         # outside gate, whitened too far
        self.assertFalse(self.ev.decide(s)[0]["convenience"])
        self.ev.thresholds["certainty"] = 0.50                         # convenience gate rises to 0.45
        self.assertTrue(self.ev.decide(s)[0]["convenience"])

    def test_summary_per_subject_and_spectrum(self):
        self.ev.records = []
        for raw in (0.25, 0.30, 0.45):
            s = sample(raw, w=3.0); s.decisions, s.reason = self.ev.decide(s); self.ev.records.append(s)
        for raw in (0.62, 0.70):
            s = sample(raw, w=9.0, subject="friend", kind="impostor")
            s.decisions, s.reason = self.ev.decide(s); self.ev.records.append(s)
        rows = {r["subject"]: r for r in self.ev.summary()}
        self.assertEqual(rows["me"]["n"], 3)
        self.assertEqual(rows["me"]["kind"], "genuine")
        self.assertAlmostEqual(rows["me"]["convenience"], 1.0)         # all three IR matches accept
        self.assertEqual(rows["friend"]["kind"], "impostor")
        self.assertEqual(rows["friend"]["convenience"], 0.0)           # too far for every preset
        self.assertGreater(rows["friend"]["ir_raw_min"], 0.55)         # per-spectrum stat, not lst[0].primary
        text = lab.format_summary(self.ev.summary())
        self.assertIn("friend", text); self.assertIn("impostor", text)


if __name__ == "__main__":
    unittest.main()


class LivenessOutsideAuthenticate(unittest.TestCase):
    def test_shadow_voter_abstains_on_a_fresh_engine(self):
        """The lab (and the calibration session) call Engine._liveness without authenticate():
        the shadow test's per-attempt state must exist and yield ABSTAIN, never AttributeError."""
        import numpy as np
        from ward.engine.auth import Engine, Obs
        from ward.engine.detect import Box
        from ward.engine.capture import Frame
        from ward.engine.liveness import Result
        eng = Engine.__new__(Engine)
        eng.verbose = False; eng.events = None; eng.cfg = {"liveness": {"shadow_toggle_ms": 33}}
        # emulate what __init__ sets without loading models
        eng._cap = None; eng._emitter = None; eng._shadow_done = None
        g = np.zeros((60, 80), np.uint8)
        fr = Frame("ir", 0.0, g, np.repeat(g[..., None], 3, axis=2))
        obs = {"ir": [Obs(fr, None, Box(10, 10, 30, 30), None, False, "ok")]}
        live = {"cross_spectrum": False, "antispoof_cnn": False, "shadow_test": "auto", "shadow_toggle_ms": 33, "motion": False}
        votes = eng._liveness(None, obs, {"ir": "/dev/videoX"}, live)
        self.assertEqual([(v.voter, v.result) for v in votes], [("shadow", Result.ABSTAIN)])
        self.assertIn("unavailable", votes[0].reason)

    def test_engine_init_creates_the_per_attempt_state(self):
        import inspect
        from ward.engine.auth import Engine
        src = inspect.getsource(Engine.__init__)
        for name in ("_cap", "_emitter", "_shadow_done"):
            self.assertIn(f"self.{name} = None", src)


def mk(*, ir=0.2, rgb=None, decisions=None, kind="genuine", yaw=0.0, pitch=0.0, face_w=140,
       light_ir="ok", votes=(), recognised=None, timings=None, subject="me"):
    """A Sample with the fields the insight aggregators read."""
    faces = {"ir": ir is not None, "rgb": rgb is not None}
    return lab.Sample(
        0.0, subject, "ir", faces, {"ir": ir, "rgb": rgb}, {"ir": "me", "rgb": "me"},
        {"ir": None, "rgb": None}, {"ir": None, "rgb": None}, list(votes),
        {"ir": light_ir, "rgb": "dark"}, yaw, pitch,
        decisions=decisions or {}, face_w=face_w, kind=kind,
        timings=timings or {}, recognised=recognised or {})


class AggregatorTests(unittest.TestCase):
    """The pure insight aggregators the lab's Insights view consumes."""

    def test_error_rates_by_kind(self):
        recs = [
            mk(kind="genuine", decisions={"balanced": True}),
            mk(kind="genuine", decisions={"balanced": False}),   # one genuine rejected -> FRR 0.5
            mk(kind="impostor", decisions={"balanced": True}),   # impostor accepted -> FAR 1.0
            mk(kind="spoof", decisions={"balanced": False}),     # spoof rejected -> spoof_pass 0.0
        ]
        er = lab.error_rates(recs)["balanced"]
        self.assertAlmostEqual(er["frr"], 0.5)
        self.assertAlmostEqual(er["far"], 1.0)
        self.assertAlmostEqual(er["spoof_pass"], 0.0)
        self.assertEqual(lab.error_rates(recs)["n"], {"genuine": 2, "impostor": 1, "spoof": 1})
        self.assertIsNone(lab.error_rates([mk(kind="genuine")])["balanced"]["far"])  # no impostors

    def test_voter_rates_and_vote_mix(self):
        recs = [
            mk(votes=(("cross", "PASS", ""), ("motion", "ABSTAIN", ""))),
            mk(votes=(("cross", "ABSTAIN", ""), ("motion", "PASS", ""), ("cnn", "PASS", ""))),
            mk(votes=(("cross", "FAIL", ""),)),
        ]
        vr = lab.voter_rates(recs)
        self.assertEqual(vr["cross"], {"PASS": 1, "FAIL": 1, "ABSTAIN": 1})
        self.assertEqual(vr["cnn"]["PASS"], 1)
        self.assertEqual(lab.vote_mix(recs), {"0": 1, "1": 1, "2+": 1})

    def test_spectrum_agreement(self):
        recs = [
            mk(ir=0.2, rgb=0.2, recognised={"ir": True, "rgb": True}),
            mk(ir=0.2, rgb=0.2, recognised={"ir": True, "rgb": False}),   # ir carries alone
            mk(ir=0.2, rgb=None, recognised={"ir": True}),                # rgb no face -> excluded
        ]
        sa = lab.spectrum_agreement(recs)
        self.assertEqual((sa["n_both_faces"], sa["agree"], sa["ir_only"]), (2, 1, 1))

    def test_distance_histogram(self):
        recs = [mk(ir=v) for v in (0.12, 0.17, 0.17, 0.9)]
        h = lab.distance_histogram(recs, "ir")
        self.assertEqual(h["n"], 4)
        self.assertEqual(sum(h["counts"]), 4)
        self.assertEqual(h["counts"][1], 1)   # 0.10-0.15 bin: 0.12
        self.assertEqual(h["counts"][2], 2)   # 0.15-0.20 bin: two 0.17s

    def test_accept_by_pose_and_light_and_distance(self):
        recs = [
            mk(yaw=0, pitch=0, face_w=150, light_ir="ok", decisions={"balanced": True}),
            mk(yaw=-30, pitch=20, face_w=60, light_ir="dark", decisions={"balanced": False}),
        ]
        pose = lab.accept_by_pose(recs)
        self.assertAlmostEqual(pose["level/centre"]["accept"], 1.0)
        self.assertAlmostEqual(pose["up/left"]["accept"], 0.0)
        self.assertAlmostEqual(lab.accept_by_light(recs)["ok"]["accept"], 1.0)
        self.assertAlmostEqual(lab.accept_by_light(recs)["dark"]["accept"], 0.0)
        self.assertIn("far (<90)", lab.accept_by_distance(recs))

    def test_latency_stats(self):
        recs = [mk(timings={"recognise": v, "capture": 5}) for v in (80, 90, 100, 110)]
        ls = lab.latency_stats(recs)
        self.assertEqual(ls["recognise"]["n"], 4)
        self.assertEqual(ls["recognise"]["max"], 110)
        self.assertEqual(ls["capture"]["median"], 5)

    def test_face_fraction_and_insights_bundle(self):
        ev = lab.LiveEvaluator.__new__(lab.LiveEvaluator)
        ev.n_steps, ev.n_face = 10, 4
        self.assertAlmostEqual(ev.face_fraction(), 0.4)
        ev.n_steps, ev.n_face = 0, 0                     # no frames yet -> 0.0, not ZeroDivision
        self.assertEqual(ev.face_fraction(), 0.0)
        keys = set(lab.insights([mk(votes=(("cross", "PASS", ""),), decisions={"balanced": True})]))
        self.assertTrue({"error_rates", "voter_rates", "vote_mix", "spectrum_agreement",
                         "ir_hist", "latency", "accept_by_pose"} <= keys)
