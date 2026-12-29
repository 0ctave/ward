import unittest

from ward import feedback, reasons


class Reasons(unittest.TestCase):
    def test_label_and_tip(self):
        self.assertEqual(reasons.label("no-match"), "face not recognised")
        self.assertEqual(reasons.label("totally-unknown"), "totally-unknown")   # fallback = the code
        self.assertTrue(reasons.tip("no-match"))
        self.assertEqual(reasons.tip("policy"), "")                             # nothing actionable
        self.assertEqual(reasons.tip("totally-unknown"), "")

    def test_covers_every_attempt_reason(self):
        """Drift guard: every during-attempt result (minus 'accept') has a Reliability-page label,
        so the app and `ward log --summary` can't disagree about a reason the engine can emit."""
        for r in feedback.RESULT:
            if r == "accept":
                continue
            self.assertIn(r, reasons.LABEL, f"reason {r!r} in feedback.RESULT has no reasons.LABEL")

    def test_movement_is_only_advised_where_policy_accepts_it(self):
        """The map must agree with the real decision: a motion PASS alone, at every level."""
        from ward.engine import policy
        from ward.engine.liveness import ABSTAIN, PASS
        votes = [PASS("motion"), ABSTAIN("cnn"), ABSTAIN("cross")]
        for lvl in ("convenience", "balanced", "strict"):
            p = policy.PRESETS[lvl]
            counts = policy.accept_votes(votes, p["required_votes"], p["need_strong_voter"], True)
            self.assertEqual(reasons.movement_counts(lvl), counts, lvl)
            self.assertEqual("move your head" in reasons.tip("liveness", lvl).lower(), counts, lvl)
        self.assertNotIn("head", reasons.tip("liveness"))                       # level unknown: say what is always true

    def test_mixed_places_name_the_one_where_moving_helps(self):
        S = reasons.Seen
        text = reasons.advice("liveness", [S("for sudo", "strict"), S("at the lock screen", "balanced"), S("at the lock screen", "balanced")])
        self.assertEqual(text, "Look straight at the camera, with good light on your face. At the lock screen, moving your head slightly helps too.")

    def test_no_match_in_the_dark_at_the_strict_level(self):
        S = reasons.Seen
        self.assertEqual(reasons.advice("no-match", [S("for sudo", "strict", True)]), "For sudo, Ward also needs the colour camera, so turn on a light.")
        self.assertEqual(reasons.advice("no-match", [S("for sudo", "balanced", True)]), reasons.TIP["no-match"])

    def test_strict_without_a_colour_camera_never_matches(self):
        S = reasons.Seen
        text = reasons.advice("no-match", [S("for sudo", "strict", colour=False)])
        self.assertTrue(text.startswith("For sudo, the strict level needs a colour camera")); self.assertNotIn("Register", text)
        self.assertEqual(reasons.advice("no-match", [S("at the lock screen", "balanced", colour=False)]), reasons.TIP["no-match"])

    def test_nothing_useless_is_advised(self):
        """Every reason at every level: advice and fixes must be able to change the outcome there."""
        S = reasons.Seen
        off, no_strong = [S("for sudo", "off")], S("for sudo", "strict", strong=False)
        for r in reasons.LABEL:
            self.assertEqual(reasons.advice(r, off), "For sudo, face unlock is off now, so only your password works.")
            self.assertEqual(reasons.fixes(r, {}, off), [])
        text = reasons.advice("liveness", [no_strong])                              # good light proves nothing with every strong check off
        self.assertTrue(text.startswith("For sudo, the strict level needs the photo check")); self.assertNotIn("light on your face", text)
        both = reasons.advice("liveness", [no_strong, S("at the lock screen", "balanced")])
        self.assertTrue(both.startswith("At the lock screen, move your head")); self.assertNotIn("Look straight", both)
        self.assertNotIn("head", reasons.advice("liveness", [S("", "balanced", moves=False)]))   # the movement check is off
        # a place switched off since is not part of the advice for the others
        self.assertEqual(reasons.advice("liveness", off + [S("at the lock screen", "balanced")]), "Move your head slightly while Ward looks at you.")
        # registering again does not bring a missing colour picture back
        for s in (S("for sudo", "strict", True), S("for sudo", "strict", colour=False), S("", "balanced", True, agree=True)):
            self.assertEqual(reasons.fixes("no-match", {}, [s]), [], s)
        self.assertTrue(reasons.fixes("no-match", {}, [S("for sudo", "strict", True), S("for sudo", "strict")]))

    def test_strong_check(self):
        ok = lambda ir, rgb, **live: reasons.strong_check({"cameras": {"ir": ir, "rgb": rgb}, "liveness": live})   # noqa: E731
        self.assertTrue(ok("a", "b")); self.assertFalse(ok("a", "b", antispoof_cnn=False))
        self.assertTrue(ok("a", "", shadow_toggle_ms=60)); self.assertFalse(ok("a", "", shadow_toggle_ms=400)); self.assertFalse(ok("", "", shadow_toggle_ms=60))

    def test_fixes_follow_the_configuration(self):
        def argvs(reason, **over):
            cfg = {"cameras": {"ir": "a", "rgb": "b"}, "liveness": {"shadow_toggle_ms": -1}, "emitter": {"unit": 5}}
            for k, v in over.items():
                cfg[k] = {**cfg[k], **v}
            return [f.argv for f in reasons.fixes(reason, cfg)]
        self.assertEqual(argvs("liveness"), [("emitter", "toggle-bench")])
        self.assertEqual(argvs("liveness", emitter={"unit": 0}), [("emitter", "probe")])
        self.assertEqual(argvs("liveness", liveness={"shadow_toggle_ms": 60}), [])         # done: no longer offered
        self.assertEqual(argvs("liveness", liveness={"shadow_toggle_ms": 400}), [])        # measured, too slow: trying again is no help
        self.assertEqual(argvs("liveness", liveness={"shadow_test": "off"}), [])
        self.assertEqual(argvs("liveness", cameras={"ir": ""}, liveness={"antispoof_cnn": False}), [("antispoof", "on")])
        self.assertEqual(argvs("no-match"), [reasons.REGISTER]); self.assertEqual(argvs("spoof"), [])
        self.assertEqual(reasons.fixes("liveness"), [])                                    # no config at all
        from ward.app import ENROL
        self.assertEqual(list(reasons.REGISTER), ENROL)


if __name__ == "__main__":
    unittest.main()
