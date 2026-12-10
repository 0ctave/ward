"""Security policy (DESIGN.md §6.8): presets, per-service overrides, lockout; identities and
conditions in the store; the engine honouring them on the replay harness."""
import os
import sys
import tempfile
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

from ward.engine import config, policy, store


def _cfg(**sec):
    cfg = config.load()
    cfg["recognition"]["certainty"] = 0.40; cfg["recognition"]["rgb_certainty"] = 0.38
    cfg["security"].update(sec)
    return cfg


class Presets(unittest.TestCase):
    def test_levels_resolve_and_only_tighten(self):
        cfg = _cfg(policy="balanced")
        e = policy.effective(cfg, "login")   # login defaults to the base policy (sudo/polkit now default strict)
        self.assertEqual(e["level"], "balanced"); self.assertEqual(e["certainty"], 0.40); self.assertTrue(e["rgb_when_bright"])
        self.assertEqual(e["required_votes"], 2); self.assertTrue(e["learn"])
        self.assertFalse(e["whitened"])                                    # off by default (measured never to fire)
        on = _cfg(policy="balanced"); on["recognition"]["whitened"] = True
        self.assertTrue(policy.effective(on, "login")["whitened"])         # still available as an opt-in
        e = policy.effective(_cfg(policy="strict"), "gdm-password")
        self.assertEqual(e["certainty"], 0.35); self.assertTrue(e["require_rgb_match"]); self.assertFalse(e["whitened"])
        self.assertTrue(e["need_strong_voter"]); self.assertFalse(e["learn"])
        e = policy.effective(_cfg(policy="convenience"))
        self.assertEqual(e["required_votes"], 1); self.assertFalse(e["rgb_when_bright"])
        # the preset never loosens a measured gate: strict caps at 0.35 even when the gate is 0.45
        cfg = _cfg(policy="strict"); cfg["recognition"]["certainty"] = 0.45
        self.assertEqual(policy.effective(cfg)["certainty"], 0.35)

    def test_per_service_override_and_off(self):
        cfg = _cfg(policy="balanced", policy_sudo="strict", policy_login="off")
        self.assertEqual(policy.level_for(cfg, "sudo"), "strict")
        self.assertEqual(policy.level_for(cfg, "su-l"), "strict")
        self.assertEqual(policy.level_for(cfg, "login"), "off"); self.assertTrue(policy.effective(cfg, "login")["off"])
        self.assertEqual(policy.level_for(cfg, "gdm-password"), "balanced")
        self.assertEqual(policy.level_for(_cfg(policy="bogus")), "balanced")

    def test_sudo_and_polkit_default_to_strict(self):
        # elevation is hardened by default: a strong liveness voter is required to sudo / authenticate a
        # polkit prompt (tighter against a 2-D photo), while login / screen-unlock stay on the base policy.
        cfg = _cfg(policy="balanced")      # no per-service overrides → stock defaults
        self.assertEqual(policy.level_for(cfg, "sudo"), "strict")
        self.assertEqual(policy.level_for(cfg, "polkit-1"), "strict")
        self.assertTrue(policy.effective(cfg, "sudo")["need_strong_voter"])
        self.assertEqual(policy.level_for(cfg, "login"), "balanced")
        self.assertEqual(policy.level_for(cfg, "gdm-password"), "balanced")   # screen unlock
        # still user-overridable in both directions
        self.assertEqual(policy.level_for(_cfg(policy_sudo="balanced"), "sudo"), "balanced")

    def test_active_ir_is_a_strong_and_spoof_voter(self):
        # active_ir is a hardware-rooted challenge: it must satisfy strict's need_strong_voter and back
        # the low-confidence spoof check, or enabling only active_ir+motion leaves no real anti-spoof.
        self.assertIn("active_ir", policy.STRONG_VOTERS)
        self.assertIn("active_ir", policy.SPOOF_VOTERS)

    def test_cosmic_greeter_is_a_login_service(self):
        # Pop!_OS / COSMIC greeter must map to the login policy (issue #30), like the other greeters
        self.assertEqual(policy.SERVICE_KEYS["cosmic-greeter"], "policy_login")
        cfg = _cfg(policy="balanced", policy_login="strict")
        self.assertEqual(policy.level_for(cfg, "cosmic-greeter"), "strict")
        self.assertEqual(policy.level_for(cfg, "COSMIC-GREETER"), "strict")   # case-folded like the rest

    def test_apply_preset(self):
        cfg = _cfg()
        self.assertEqual(policy.apply_preset(cfg, "strict"), {"security.policy": ("balanced", "strict")})
        with self.assertRaises(ValueError):
            policy.apply_preset(cfg, "paranoid")
        for lvl in policy.LEVELS:
            self.assertTrue(policy.describe(lvl))


class Lockout(unittest.TestCase):
    def test_spoof_fails_pause_face_unlock(self):
        log = os.path.join(tempfile.mkdtemp(), "log")
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        lines = [f"{now} user=eve result=spoof:cross ir=0.20 frames=3 t=900ms"] * 3 + [f"{now} user=eve result=no-match ir=0.7 frames=9 t=2500ms"]
        open(log, "w").write("\n".join(lines) + "\n")
        cfg = _cfg(lockout_failures=3, lockout_minutes=15)
        locked, remaining = policy.locked_out(cfg, log, "eve")
        self.assertTrue(locked); self.assertGreater(remaining, 14 * 60)
        self.assertEqual(policy.locked_out(cfg, log, "bob"), (False, 0))               # per user
        self.assertEqual(policy.locked_out(_cfg(lockout_failures=0), log, "eve"), (False, 0))   # disabled
        open(log, "w").write("\n".join(lines[:2]) + "\n")
        self.assertFalse(policy.locked_out(cfg, log, "eve")[0])                       # two is not three
        old = "2000-01-01T00:00:00"
        open(log, "w").write("\n".join(l.replace(now, old) for l in lines) + "\n")
        self.assertFalse(policy.locked_out(cfg, log, "eve")[0])                       # expired


class Identities(unittest.TestCase):
    def test_store_keeps_identity_and_condition(self):
        rng = np.random.default_rng(3)
        me = rng.normal(size=128); me /= np.linalg.norm(me)
        alice = rng.normal(size=128); alice /= np.linalg.norm(alice)
        st = store.Store(user="home", path=store.path_for("home"))
        st.add("C/level", "ir", me, 0.9, None, samples=[me])
        st.add("C/level", "ir", me, 0.9, None, samples=[me], condition="glasses")
        st.add("C/level", "ir", alice, 0.9, None, samples=[alice], identity="Alice")
        st.save(); back = store.load("home")
        self.assertEqual(back.identities(), ["", "Alice"]); self.assertEqual(back.conditions(), ["glasses"])
        d, m = back.nearest(alice, "ir"); self.assertEqual(m.identity, "Alice"); self.assertLess(d, 0.01)
        d, m = back.nearest(me, "ir"); self.assertEqual(m.identity, "")
        # scoped removal never touches the others
        self.assertEqual(back.remove_label("C/level", identity="", condition="glasses"), 1)
        self.assertEqual({(m.identity, m.condition) for m in back.models}, {("", ""), ("Alice", "")})
        self.assertEqual(back.remove_identity("Alice"), 1); self.assertEqual(back.identities(), [""])

    def test_engine_logs_the_matched_identity(self):
        from tests.test_compat import frames_dir, synthetic_face, USER_VEC, OTHER_VEC, run_auth
        st = store.Store(user="fam", path=store.path_for("fam"))
        for sp in ("ir", "rgb"):
            st.add("C/level", sp, USER_VEC, 0.9, (0, 0), samples=[USER_VEC] * 3)
            st.add("C/level", sp, OTHER_VEC, 0.9, (0, 0), samples=[OTHER_VEC] * 3, identity="Alice")
        st.save()
        out = run_auth("fam", frames_dir(), who=OTHER_VEC)
        self.assertTrue(out.accepted, out.logline()); self.assertEqual(out.identity, "Alice"); self.assertIn("who=Alice", out.logline())
        out = run_auth("fam", frames_dir(), who=USER_VEC)
        self.assertTrue(out.accepted); self.assertEqual(out.identity, "")

    def test_engine_respects_policy_off_and_lockout(self):
        from tests.test_compat import frames_dir, run_auth, enrolled_store
        enrolled_store("pol")
        os.environ["PAM_SERVICE"] = "login"
        try:
            out = run_auth("pol", frames_dir(), {"security": {"policy_login": "off"}})
            self.assertEqual(out.reason, "policy")
        finally:
            os.environ.pop("PAM_SERVICE", None)
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        with open(os.environ["WARD_LOG"], "a") as f:
            for _ in range(3):
                f.write(f"{now} user=pol result=spoof:motion ir=0.2 frames=4 t=900ms\n")
        out = run_auth("pol", frames_dir(), {"security": {"lockout_failures": 3}})
        self.assertEqual(out.reason, "lockout")
        out = run_auth("pol", frames_dir(), {"security": {"lockout_failures": 0}})
        self.assertTrue(out.accepted)


class DecisionFunctionsTests(unittest.TestCase):
    """The pure decision functions extracted from Engine._decide (policy.recognised_gate / recognise /
    accept / decide_from_signals) — the single source of truth the engine AND the lab both call."""

    def _knobs(self, **over):
        k = {"certainty": 0.40, "rgb_certainty": 0.38, "whitened": False, "hard_cap": 0.55,
             "require_rgb_match": False, "rgb_when_bright": False, "required_votes": 1,
             "need_strong_voter": False, "require_liveness_when_available": False,
             "accept_strong_when_saturated": False}
        k.update(over)
        return k

    def test_recognised_gate_raw_whitened_and_cap(self):
        from ward.engine.liveness import PASS  # noqa: F401 (import presence check)
        self.assertEqual(policy.recognised_gate(0.30, 0.40, False, 0.55, None, None), (True, (None, None)))
        self.assertEqual(policy.recognised_gate(0.50, 0.40, False, 0.55, None, None), (False, (None, None)))
        self.assertEqual(policy.recognised_gate(None, 0.40, False, 0.55, None, None), (False, (None, None)))
        # whitened path: raw over the gate but within hard_cap, whitened distance under its threshold
        self.assertEqual(policy.recognised_gate(0.48, 0.40, True, 0.55, 0.20, 0.30), (True, (0.20, 0.30)))
        self.assertEqual(policy.recognised_gate(0.48, 0.40, True, 0.55, 0.40, 0.30), (False, (0.40, 0.30)))
        self.assertEqual(policy.recognised_gate(0.60, 0.40, True, 0.55, 0.20, 0.30), (False, (None, None)))  # over cap

    def test_recognise_rgb_must_agree(self):
        d = {"ir": 0.30, "rgb": 0.60}   # IR recognised, RGB not
        # convenience: IR alone carries
        ok, _ = policy.recognise(self._knobs(), "ir", {"ir": 1, "rgb": 1}, d, {}, {}, True)
        self.assertTrue(ok)
        # balanced: rgb_when_bright + rgb sees well + rgb present → RGB must agree → rejected
        ok, _ = policy.recognise(self._knobs(rgb_when_bright=True), "ir", {"ir": 1, "rgb": 1}, d, {}, {}, True)
        self.assertFalse(ok)
        # ...but if RGB does not see well, the second factor is not required
        ok, _ = policy.recognise(self._knobs(rgb_when_bright=True), "ir", {"ir": 1, "rgb": 1}, d, {}, {}, False)
        self.assertTrue(ok)
        # strict: require_rgb_match always demands agreement
        ok, _ = policy.recognise(self._knobs(require_rgb_match=True), "ir", {"ir": 1, "rgb": 1}, d, {}, {}, False)
        self.assertFalse(ok)

    def test_accept_fail_rejects_and_carve_out(self):
        from ward.engine.liveness import ABSTAIN, FAIL, PASS
        d = {"ir": 0.20, "rgb": 0.30}
        # a FAIL always rejects
        ok, carve = policy.accept(self._knobs(), "ir", {"ir": 1}, d, [FAIL("cross", "x")], False)
        self.assertFalse(ok); self.assertFalse(carve)
        # a PASS accepts
        ok, _ = policy.accept(self._knobs(), "ir", {"ir": 1}, d, [PASS("cross", "x")], False)
        self.assertTrue(ok)
        # near-gate privileged accept carried by motion while an anti-spoof voter ran but did NOT pass
        # is blocked (P4); the same votes on a non-privileged service are NOT near-gate, so they pass
        near = {"ir": 0.39}   # within STRONG_MARGIN (0.03) of gate 0.40
        carried = [PASS("motion", "m"), ABSTAIN("cross", "still")]
        ok, _ = policy.accept(self._knobs(), "ir", {"ir": 1}, near, carried, True)
        self.assertFalse(ok)
        ok, _ = policy.accept(self._knobs(), "ir", {"ir": 1}, near, carried, False)
        self.assertTrue(ok)
        # opt-in saturation carve-out: deep match, shadow abstained on a blown face, no PASS/FAIL
        votes = [ABSTAIN("shadow", "face saturated (43% clipped) — shadow signal unreliable")]
        ok, carve = policy.accept(self._knobs(certainty=0.33, accept_strong_when_saturated=True,
                                              require_liveness_when_available=True),
                                  "ir", {"ir": 1}, {"ir": 0.25}, votes, False)
        self.assertTrue(ok); self.assertTrue(carve)
        # without the opt-in, the same blown-face abstain rejects (liveness required, nothing passed)
        ok, carve = policy.accept(self._knobs(certainty=0.33, require_liveness_when_available=True),
                                  "ir", {"ir": 1}, {"ir": 0.25}, votes, False)
        self.assertFalse(ok); self.assertFalse(carve)

    def test_decide_from_signals_end_to_end(self):
        from ward.engine.liveness import PASS
        d = {"ir": 0.30, "rgb": 0.60}
        recog, ok, carve = policy.decide_from_signals(self._knobs(), "ir", {"ir": 1, "rgb": 1}, d, {}, {},
                                                      [PASS("cross", "x")], True, False)
        self.assertTrue(recog); self.assertTrue(ok); self.assertFalse(carve)
        # not recognised → no decision, votes irrelevant
        recog, ok, _ = policy.decide_from_signals(self._knobs(), "ir", {"ir": 1}, {"ir": 0.60}, {}, {},
                                                  [PASS("cross", "x")], False, False)
        self.assertFalse(recog); self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
