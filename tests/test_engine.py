"""Unit tests that need no camera and no face: run with  python3 -m unittest discover tests"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from ward.engine import config, pam, quality, store  # noqa: E402
from ward.engine.detect import Box  # noqa: E402
from ward.engine.liveness import ABSTAIN, FAIL, PASS, Result, cross_spectrum, motion, shadow  # noqa: E402


def textured(h=360, w=640, seed=1):
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, (h, w), dtype=np.uint8)
    return cv2.GaussianBlur(img, (0, 0), 1.2)


class ConfigTests(unittest.TestCase):
    def test_set_key_types_and_validation(self):
        cfg = config.load()
        self.assertEqual(config.set_key(cfg, "recognition.certainty", "0.5"), 0.5)
        self.assertEqual(config.set_key(cfg, "liveness.motion", "false"), False)
        self.assertEqual(config.set_key(cfg, "timing.window_ms", "900"), 900)
        with self.assertRaises(ValueError):
            config.set_key(cfg, "liveness.bogus", "1")
        with self.assertRaises(ValueError):
            config.set_key(cfg, "timing.window_ms", "fast")

    def test_roundtrip(self):
        cfg = config.load()
        cfg["cameras"]["ir"] = "/dev/video9"
        config.save(cfg)
        self.assertEqual(config.load()["cameras"]["ir"], "/dev/video9")


class StoreTests(unittest.TestCase):
    def test_roundtrip_and_distance(self):
        st = store.load("tester")
        e1 = np.ones(128) / np.sqrt(128)
        e2 = -e1
        st.add("straight", "ir", e1, 0.9)
        st.add("straight", "rgb", e2, 0.8)
        st.calib = {"dx": 0.01, "dy": 0.0, "s": 1.05}
        st.save()
        self.assertEqual(oct(os.stat(st.path).st_mode & 0o777), "0o600")
        st2 = store.load("tester")
        self.assertEqual({m.spectrum for m in st2.models}, {"ir", "rgb"})
        d, label = st2.min_distance(e1, "ir")
        self.assertAlmostEqual(d, 0.0, places=5)
        self.assertEqual(label, "straight")
        d2, _ = st2.min_distance(e1, "rgb")
        self.assertAlmostEqual(d2, 2.0, places=5)
        self.assertEqual(st2.calib["s"], 1.05)

    def test_refuses_bad_user(self):
        with self.assertRaises(store.StoreError):
            store.load("../etc")


class QualityTests(unittest.TestCase):
    def test_dark_and_blur(self):
        dark = np.full((360, 640), 10, np.uint8)
        self.assertEqual(quality.measure(dark).reason(25), "dark")
        flat = np.full((360, 640), 120, np.uint8)
        self.assertEqual(quality.measure(flat).reason(25), "blurred")
        self.assertIsNone(quality.measure(textured()).reason(25))


class CrossSpectrumTests(unittest.TestCase):
    calib = {"dx": 0.0, "dy": 0.0, "s": 1.0}
    size = (640, 360)

    def test_screen_replay_fails(self):
        v = cross_spectrum.vote(None, Box(100, 80, 150, 150), False, False, self.calib, self.size, self.size)
        self.assertEqual(v.result, Result.FAIL)

    def test_ir_print_fails(self):
        v = cross_spectrum.vote(Box(100, 80, 150, 150), None, False, False, self.calib, self.size, self.size)
        self.assertEqual(v.result, Result.FAIL)

    def test_night_abstains(self):
        v = cross_spectrum.vote(Box(100, 80, 150, 150), None, False, True, self.calib, self.size, self.size)
        self.assertEqual(v.result, Result.ABSTAIN)

    def test_aligned_passes_and_calibration_applies(self):
        v = cross_spectrum.vote(Box(100, 80, 150, 150), Box(104, 78, 150, 150), False, False, self.calib, self.size, self.size)
        self.assertEqual(v.result, Result.PASS)
        # RGB camera at 1280x720: same normalised place must still pass
        v = cross_spectrum.vote(Box(100, 80, 150, 150), Box(200, 160, 300, 300), False, False, self.calib, self.size, (1280, 720))
        self.assertEqual(v.result, Result.PASS)
        # far apart → fail
        v = cross_spectrum.vote(Box(100, 80, 150, 150), Box(400, 80, 150, 150), False, False, self.calib, self.size, self.size)
        self.assertEqual(v.result, Result.FAIL)


class MotionTests(unittest.TestCase):
    box = Box(200, 80, 220, 220)

    def test_still_abstains(self):
        g = textured()
        self.assertEqual(motion.vote(g, g.copy(), self.box).result, Result.ABSTAIN)

    def test_planar_motion_fails(self):
        g0 = textured()
        H = np.array([[1.01, 0.004, 8.0], [-0.003, 1.008, 6.0], [0.00001, 0.00002, 1.0]])
        g1 = cv2.warpPerspective(g0, H, (g0.shape[1], g0.shape[0]))
        v = motion.vote(g0, g1, self.box)
        self.assertEqual(v.result, Result.FAIL, v.reason)

    def test_small_planar_motion_abstains(self):
        """A live head that shifts 2–3 px also fits a plane (sub-pixel parallax): never a FAIL."""
        g0 = textured()
        H = np.array([[1.0, 0.0, 2.5], [0.0, 1.0, 1.0], [0.0, 0.0, 1.0]])
        g1 = cv2.warpPerspective(g0, H, (g0.shape[1], g0.shape[0]))
        v = motion.vote(g0, g1, self.box)
        self.assertEqual(v.result, Result.ABSTAIN, v.reason); self.assertIn("small motion", v.reason)

    def test_non_rigid_motion_passes(self):
        g0 = textured()
        h, w = g0.shape
        ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
        # a bulge moving differently from its surroundings (nose-vs-ears parallax caricature)
        cx, cy = 310, 190
        r = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2)
        bump = np.exp(-(r / 60.0) ** 2)
        # thresholds are fractions of the face width: a 220 px face (vs the 140 px reference) needs
        # a proportionally larger nose-vs-ears parallax to count as non-rigid
        k = self.box.w / 140.0
        map_x = xs - 4.0 * k * bump - 2.0 * k
        map_y = ys + 3.0 * k * bump - 1.5 * k
        g1 = cv2.remap(g0, map_x, map_y, cv2.INTER_LINEAR)
        v = motion.vote(g0, g1, self.box)
        self.assertEqual(v.result, Result.PASS, v.reason)

    def test_incoherent_tracking_abstains(self):
        """Optical flow scattered on a lost/blown face (residual > displacement) is not motion:
        abstain, don't PASS it as non-rigid (the attempt log showed rms 427px vs 54px moved)."""
        g0 = textured()
        h, w = g0.shape
        ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
        # half the face shifts, the other half stays: no single homography fits both, so the
        # residual exceeds the mean displacement — the signature of a lost/blown face scattering
        # flow, not a coherent head move (the attempt log showed rms 427px vs 54px moved)
        half = (xs < 310).astype(np.float32)
        g1 = cv2.remap(g0, xs - 22.0 * half, ys + 22.0 * half, cv2.INTER_LINEAR)
        v = motion.vote(g0, g1, self.box)
        self.assertEqual(v.result, Result.ABSTAIN, v.reason)
        self.assertIn("incoherent", v.reason)

    def test_dim_low_contrast_nonrigid_still_passes(self):
        """Dim IR frames are contrast-normalised before tracking instead of abstaining with
        'too few trackable points'; the geometric PASS threshold is unchanged."""
        g0 = textured()
        h, w = g0.shape
        ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = 310, 190
        r = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2)
        bump = np.exp(-(r / 60.0) ** 2)
        k = self.box.w / 140.0
        map_x = xs - 4.0 * k * bump - 2.0 * k
        map_y = ys + 3.0 * k * bump - 1.5 * k
        g1 = cv2.remap(g0, map_x, map_y, cv2.INTER_LINEAR)
        dim = lambda g: np.clip(g.astype(np.float32) * 0.12 + 15.0, 0, 255).astype(np.uint8)
        v = motion.vote(dim(g0), dim(g1), self.box)
        self.assertEqual(v.result, Result.PASS, v.reason)

    def test_vote_seq_planar_still_fails(self):
        """The multi-baseline wrapper never hides a coherent planar FAIL."""
        g0 = textured()
        H = np.array([[1.01, 0.004, 8.0], [-0.003, 1.008, 6.0], [0.00001, 0.00002, 1.0]])
        g1 = cv2.warpPerspective(g0, H, (g0.shape[1], g0.shape[0]))
        v = motion.vote_seq([(g0, self.box), (g1, self.box)])
        self.assertEqual(v.result, Result.FAIL, v.reason)

    def test_vote_seq_single_frame_abstains(self):
        self.assertEqual(motion.vote_seq([(textured(), self.box)]).result, Result.ABSTAIN)


class ShadowTests(unittest.TestCase):
    box = Box(200, 80, 200, 200)

    def test_uniform_change_fails_and_gradient_passes(self):
        off = np.full((360, 640), 60, np.uint8)
        on_uniform = np.full((360, 640), 100, np.uint8)
        self.assertEqual(shadow.vote(off, on_uniform, self.box).result, Result.FAIL)
        ys = np.mgrid[0:360, 0:640][0]
        on_grad = np.clip(60 + (ys - 80) * 0.6, 0, 255).astype(np.uint8)   # strong top→bottom falloff
        self.assertEqual(shadow.vote(off, on_grad, self.box).result, Result.PASS)
        self.assertEqual(shadow.vote(off, off, self.box).result, Result.ABSTAIN)

    def test_saturated_face_abstains_not_spoof(self):
        """A blown (clipped) IR face has no headroom for self-shadowing: its uniform delta must
        ABSTAIN, not FAIL as a flat-surface spoof (the false spoof:shadow rejections in the log).
        A non-clipped uniform delta still FAILs (test_uniform_change_fails_and_gradient_passes)."""
        b = self.box
        off = np.full((360, 640), 60, np.uint8); off[b.y:b.y + b.h, b.x:b.x + b.w] = 240   # bright, not clipped
        on = np.full((360, 640), 60, np.uint8); on[b.y:b.y + b.h, b.x:b.x + b.w] = 255      # clipped: +15 uniform delta → would FAIL as uniform
        v = shadow.vote(off, on, b)
        self.assertEqual(v.result, Result.ABSTAIN, v.reason); self.assertIn("saturated", v.reason)


class ShadowSkipTests(unittest.TestCase):
    """_shadow_vote skips the ~4-frame LED toggle when the recognition frame is already saturated:
    shadow would ABSTAIN either way, so the toggle latency is pure lag (the over-exposed-IR common
    case on the reference module). A non-saturated frame must still run the toggle."""

    def _fake(self):
        return types.SimpleNamespace(
            _shadow_done=None,
            _emitter=types.SimpleNamespace(available=True, error=""),
            _cap=object(),
            cfg={"liveness": {"shadow_toggle_ms": 67}},
            say=lambda *a, **k: None,
        )

    def _run(self, gray):
        from ward.engine.auth import Engine
        from ward.engine import emitter as emitmod
        box = Box(20, 20, 60, 60)
        li = types.SimpleNamespace(box=box, frame=types.SimpleNamespace(gray=gray, t=0.0))
        calls = []
        orig = emitmod.shadow_pair
        emitmod.shadow_pair = lambda *a, **k: (calls.append(1), (None, None))[1]
        try:
            v = Engine._shadow_vote(self._fake(), li)
        finally:
            emitmod.shadow_pair = orig
        return v, calls

    def test_saturated_frame_skips_the_toggle(self):
        gray = np.full((100, 100), 60, np.uint8); gray[20:80, 20:80] = 255   # blown face region
        v, calls = self._run(gray)
        self.assertEqual(v.result, Result.ABSTAIN, v.reason)
        self.assertIn("saturated", v.reason)
        self.assertEqual(calls, [], "the LED toggle must be skipped on a saturated face")

    def test_unsaturated_frame_still_toggles(self):
        gray = np.full((100, 100), 120, np.uint8)                            # headroom: toggle should run
        _v, calls = self._run(gray)
        self.assertEqual(calls, [1], "a non-saturated face must still run the toggle")


class AcceptVotesTests(unittest.TestCase):
    """The liveness vote decision (Engine._accept_votes), the security-critical core of _decide.
    STRONG_VOTERS = (shadow, cnn); cross is a spoof voter but NOT a strong one."""

    def test_table(self):
        # (name, votes, required_votes, need_strong, require_when_available, expected)
        cases = [
            ("single cross PASS accepts", [PASS("cross")], 2, False, True, True),
            ("strict: only a non-strong PASS rejects", [PASS("cross")], 2, True, True, False),
            ("strict: a strong PASS accepts", [PASS("shadow")], 2, True, True, True),
            ("any FAIL rejects even with passes", [PASS("shadow"), FAIL("cross")], 2, False, True, False),
            ("all-ABSTAIN rejects when liveness required", [ABSTAIN("motion"), ABSTAIN("cross")], 2, False, True, False),
            ("all-ABSTAIN accepts when not required", [ABSTAIN("motion"), ABSTAIN("cross")], 2, False, False, True),
            ("nothing enabled accepts", [], 2, False, True, True),
            ("n_pass >= required accepts", [PASS("shadow"), PASS("cross")], 2, False, True, True),
            ("one PASS carries when the rest abstain", [PASS("cross"), ABSTAIN("motion")], 2, False, True, True),
        ]
        from ward.engine.auth import Engine
        for name, votes, req, strong, require, expected in cases:
            with self.subTest(name):
                self.assertEqual(Engine._accept_votes(votes, req, strong, require), expected)


class LowConfidenceTests(unittest.TestCase):
    """P4: Engine._low_confidence (near-gate / RGB-flip) and Engine._spoof_backed (a low-confidence
    accept needs a cross/shadow/cnn PASS, not motion alone). GATE=0.45, STRONG_MARGIN 0.03 → near_gate = dist>0.42.
    cross IS a SPOOF_VOTER (the primary night-unlock liveness) but is NOT a STRONG voter — the earlier
    _need_strong form wrongly rejected cross-carried night unlocks; these pin that it no longer does."""

    def test_low_confidence(self):
        from ward.engine.auth import Engine
        G = 0.45
        cases = [
            # (name, primary, devices, deciding, privileged, expected)
            ("confident IR match",                      "ir",  {"ir": 1, "rgb": 1}, 0.30, True,  False),
            ("near-gate IR, privileged (sudo/polkit)",  "ir",  {"ir": 1},           0.44, True,  True),
            ("near-gate IR, convenience (unlock)",      "ir",  {"ir": 1},           0.44, False, False),  # not regressed off privileged
            ("flip to RGB, privileged",                 "rgb", {"ir": 1, "rgb": 1}, 0.20, True,  True),
            ("flip to RGB, convenience (still counts)", "rgb", {"ir": 1, "rgb": 1}, 0.20, False, True),   # flip always counts
            ("plain RGB-only is no flip",               "rgb", {"rgb": 1},          0.20, True,  False),
            ("no distance yet",                         "ir",  {"ir": 1},           None, True,  False),
        ]
        for name, primary, devices, deciding, priv, expected in cases:
            with self.subTest(name):
                self.assertEqual(Engine._low_confidence(primary, devices, deciding, G, priv), expected)

    def test_spoof_backed(self):
        from ward.engine.auth import Engine
        cases = [
            # (name, votes, low_confidence, expected_ok)
            ("not low-confidence: motion alone is fine",        [PASS("motion")], False, True),
            ("low-conf, cross PASS carries the night unlock",   [PASS("cross"), ABSTAIN("shadow"), ABSTAIN("cnn")], True, True),
            ("low-conf, shadow PASS carries",                   [PASS("shadow"), ABSTAIN("motion")], True, True),
            ("low-conf, MOTION-ONLY is blocked",                [PASS("motion"), ABSTAIN("cross"), ABSTAIN("shadow")], True, False),
            ("low-conf, no anti-spoof voter wired -> allowed",  [PASS("motion")], True, True),
            ("low-conf, anti-spoof present but none passed",    [ABSTAIN("cross"), ABSTAIN("motion")], True, False),
        ]
        for name, votes, low, expected in cases:
            with self.subTest(name):
                self.assertEqual(Engine._spoof_backed(votes, low), expected)


class SaturationCarveoutTests(unittest.TestCase):
    """Opt-in carve-out (Engine._saturated_strong_match): accept a match WELL inside the gate when IR
    saturation forced the shadow voter to abstain. GATE=0.33, SAT_STRONG_MARGIN 0.05 → strong = dist<=0.28."""

    def test_table(self):
        from ward.engine.auth import Engine
        G = 0.33
        sat = ABSTAIN(shadow.NAME, "face saturated (55% clipped) — shadow signal unreliable")
        cases = [
            # (name, votes, deciding, expected)
            ("deep match + saturation abstain accepts",     [sat, ABSTAIN("motion")], 0.26, True),
            ("near-gate match does NOT qualify",            [sat, ABSTAIN("motion")], 0.30, False),
            ("exactly at the strong edge accepts",          [sat, ABSTAIN("motion")], 0.28, True),
            ("a FAIL always blocks it",                     [sat, FAIL("cnn")],       0.26, False),
            ("a PASS means it wasn't needed",               [sat, PASS("cross")],     0.26, False),
            ("shadow abstained for another reason",         [ABSTAIN(shadow.NAME, "toggle unavailable")], 0.26, False),
            ("no shadow vote at all",                       [ABSTAIN("motion"), ABSTAIN("cross")], 0.26, False),
            ("no distance yet",                             [sat], None, False),
        ]
        for name, votes, deciding, expected in cases:
            with self.subTest(name):
                self.assertEqual(Engine._saturated_strong_match(votes, deciding, G), expected)


class PamTests(unittest.TestCase):
    SAMPLE = ("# comment\nauth\t[success=3 default=ignore]\tpam_howdy.so\n"
              "auth\t[success=2 default=ignore]\tpam_unix.so nullok try_first_pass\n"
              "auth\trequisite\tpam_deny.so\n")

    def test_insert_before_first_real_module_and_remove(self):
        out = pam.render_enabled(self.SAMPLE, native=False)    # pam_exec flavour, whatever this machine has installed
        lines = out.splitlines()
        self.assertIn("ward-auth", lines[1])
        self.assertTrue(lines[2].endswith("pam_howdy.so"))
        self.assertEqual(pam.render_enabled(out, native=False), out)         # idempotent
        self.assertIn("seteuid", lines[1])                         # runs as root, not as the sudo caller
        self.assertEqual(pam.render_disabled(out), self.SAMPLE)
        old = self.SAMPLE.replace("auth\t[success=3", "auth\tsufficient\t\t\tpam_exec.so quiet /usr/local/bin/ward-auth\t# ward\nauth\t[success=3", 1)
        upgraded = pam.render_enabled(old, native=False)
        self.assertEqual(upgraded.count("ward-auth"), 1)
        self.assertIn("seteuid", upgraded)
        self.assertIn("stdout", upgraded)                          # PAM_TEXT_INFO feedback for the greeters
        # a line with seteuid but without stdout (pre-feedback install) is upgraded too
        older = out.replace("quiet stdout seteuid", "quiet seteuid")
        self.assertEqual(pam.render_enabled(older, native=False), out)

    def test_refuses_to_jump_past_a_second_factor(self):
        # a 2FA module placed AFTER pam_unix would be skipped by ward's success jump: detect + refuse
        after = ("auth\t[success=2 default=ignore]\tpam_unix.so nullok try_first_pass\n"
                 "auth\trequired\t\t\tpam_google_authenticator.so\n"
                 "auth\trequisite\t\t\tpam_deny.so\n")
        self.assertEqual(pam.bypassed_second_factor(after), "pam_google_authenticator")
        # placed BEFORE pam_unix it runs ahead of ward, so it is NOT bypassed
        before = ("auth\trequired\t\t\tpam_u2f.so\n"
                  "auth\t[success=1 default=ignore]\tpam_unix.so\n"
                  "auth\trequisite\t\t\tpam_deny.so\n")
        self.assertIsNone(pam.bypassed_second_factor(before))
        # a plain stack (and Fedora-style faillock authfail, which is not a second factor) is fine
        self.assertIsNone(pam.bypassed_second_factor(self.SAMPLE))
        fedora = ("auth\trequired\t\t\tpam_faillock.so preauth\n"
                  "auth\tsufficient\t\t\tpam_unix.so\n"
                  "auth\t[default=die]\t\tpam_faillock.so authfail\n"
                  "auth\trequired\t\t\tpam_deny.so\n")
        self.assertIsNone(pam.bypassed_second_factor(fedora))

    def test_native_module_line_jumps_to_pam_permit(self):
        """pam_ward.so uses [success=N default=ignore] like pam_unix, so the caller's
        pam_gnome_keyring line after @include still runs and receives the token."""
        ubuntu = ("auth\t[success=2 default=ignore]\tpam_unix.so nullok try_first_pass\n"
                  "auth\t[success=1 default=ignore]\tpam_sss.so use_first_pass\n"
                  "auth\trequisite\t\t\tpam_deny.so\n"
                  "auth\trequired\t\t\tpam_permit.so\n"
                  "auth\toptional\t\t\tpam_cap.so\n")
        out = pam.render_enabled(ubuntu, native=True)
        first = out.splitlines()[0]
        self.assertIn("[success=3 default=ignore]", first); self.assertIn("pam_ward.so", first)   # unix, sss, deny → permit
        self.assertEqual(pam.render_enabled(out, native=True), out)                                # idempotent
        # switching pam_exec ↔ native rewrites the line in place, disable removes either
        exec_line = pam.render_enabled(ubuntu, native=False)
        self.assertEqual(pam.render_enabled(exec_line, native=True), out)
        self.assertEqual(pam.render_enabled(out, native=False), exec_line)
        self.assertEqual(pam.render_disabled(out), ubuntu)
        self.assertEqual(pam.render_enabled(self.SAMPLE, native=True).count("pam_ward.so"), 1)

    def test_native_line_carries_resolved_helper_path(self):
        """The native line must pin helper=<resolved ward-auth>: the module defaults to
        /usr/local/bin/ward-auth, so a /usr package install would otherwise find no helper and
        fall through to the password (issue #30). ENGINE follows the install prefix."""
        out = pam.render_enabled(self.SAMPLE, native=True)
        native = next(ln for ln in out.splitlines() if "pam_ward.so" in ln)
        self.assertIn(f"helper={pam.ENGINE}", native)
        self.assertTrue(pam.ENGINE.endswith("/bin/ward-auth"))
        # simulate the PPA bug on disk: a native line with no helper= is upgraded in place
        broken = ("auth\t[success=3 default=ignore]\tpam_ward.so\t# ward\n"
                  "auth\t[success=2 default=ignore]\tpam_unix.so\n"
                  "auth\trequisite\t\t\tpam_deny.so\n")
        fixed = pam.render_enabled(broken, native=True)
        self.assertEqual(fixed.count("pam_ward.so"), 1)
        self.assertIn(f"helper={pam.ENGINE}", fixed.splitlines()[0])
        self.assertEqual(pam.render_enabled(fixed, native=True), fixed)        # idempotent

    def test_status_ignores_commented_howdy(self):
        import shutil
        d = tempfile.mkdtemp(prefix="ward-pam-")
        f = pam.Path(d) / "common-auth"          # a shared-stack name: the per-service scan skips it
        f.write_text("#auth\t[success=3 default=ignore]\tpam_howdy.so\nauth\trequired\tpam_unix.so\n")
        old = pam.COMMON_AUTH; pam.COMMON_AUTH = f
        try:
            self.assertFalse(pam.status()["howdy"]); self.assertFalse(pam.status()["enabled"])
        finally:
            pam.COMMON_AUTH = old; shutil.rmtree(d, ignore_errors=True)


class PamDeclarativeTests(unittest.TestCase):
    """Per-service / declarative wiring (NixOS security.pam.services): ward is in /etc/pam.d/sudo,
    login, … via the OS config, with NO common-auth/system-auth. status() must see that and report
    enabled, instead of the old false-negative that told the user to run `ward pam enable` (which
    can't edit a read-only /nix/store PAM file)."""

    def test_detects_native_wiring_in_service_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "sudo").write_text("auth\t[success=ok default=2]\t/nix/store/x/lib/security/pam_ward.so "
                                    "helper=/nix/store/x/bin/ward-auth\nauth\tsufficient\tpam_unix.so\n")
            (d / "login").write_text("auth\t[success=ok default=2]\t/nix/store/x/lib/security/pam_ward.so\n")
            (d / "other").write_text("auth\tsufficient\tpam_unix.so\n")   # unrelated service: ignored
            svc = pam._service_wiring(d)
            self.assertEqual(sorted(s for s, _ in svc), ["login", "sudo"])
            self.assertTrue(all("pam_ward.so" in ln for _s, ln in svc))

    def test_ignores_shared_stack_commented_and_backups(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "system-auth").write_text("auth\tsufficient\tpam_ward.so\n")      # the shared stack, not per-service
            (d / "sudo.ward-bak").write_text("auth\tsufficient\tpam_ward.so\n")    # our own backup
            (d / "sudo").write_text("# auth sufficient pam_ward.so (disabled)\nauth\tsufficient\tpam_unix.so\n")
            self.assertEqual(pam._service_wiring(d), [])

    def test_missing_pamd_is_safe(self):
        self.assertEqual(pam._service_wiring(Path("/nonexistent/pam.d")), [])

    def test_has_shared_stack_returns_bool(self):
        self.assertIsInstance(pam.has_shared_stack(), bool)


class PamPortability(unittest.TestCase):
    """Fedora/Arch system-auth stacks, openSUSE symlinked common-auth, authselect-managed files."""
    FEDORA = ("auth        required      pam_env.so\n"
              "auth        required      pam_faildelay.so delay=2000000\n"
              "auth        sufficient    pam_unix.so nullok\n"
              "auth        requisite     pam_succeed_if.so uid >= 1000 quiet_success\n"
              "auth        sufficient    pam_sss.so forward_pass\n"
              "auth        required      pam_deny.so\n")

    def setUp(self):
        import tempfile
        self.dir = pam.Path(tempfile.mkdtemp(prefix="ward-pam-"))
        self.saved = (pam.COMMON_AUTH, pam.BACKUP)

    def tearDown(self):
        pam.COMMON_AUTH, pam.BACKUP = self.saved

    def use(self, path):
        pam.COMMON_AUTH = path; pam.BACKUP = path.with_name(path.name + ".ward-bak")

    def test_fedora_system_auth_native_jump_lands_after_deny(self):
        f = self.dir / "system-auth"; f.write_text(self.FEDORA); self.use(f)
        pam.enable(native=True)
        lines = f.read_text().splitlines()
        i = next(k for k, ln in enumerate(lines) if "pam_ward.so" in ln)
        self.assertIn("pam_unix", lines[i + 1])                                # before the first real module
        self.assertIn("[success=4 default=ignore]", lines[i])                  # unix, succeed_if, sss, deny
        pam.disable()
        self.assertEqual(f.read_text(), self.FEDORA)                           # byte-for-byte restore

    def test_symlinked_stack_stays_a_symlink(self):
        import os
        real = self.dir / "common-auth-pc"; real.write_text("auth\trequired\tpam_unix.so\n")
        link = self.dir / "common-auth"; os.symlink(real, link); self.use(link)
        with unittest.mock.patch.object(pam, "manager", return_value="pam-config"):
            pam.enable(native=False)
        self.assertTrue(link.is_symlink())
        self.assertIn("ward-auth", real.read_text())

    def test_authselect_managed_file_is_refused_untouched(self):
        import os
        (self.dir / "authselect").mkdir()
        real = self.dir / "authselect" / "system-auth"; real.write_text(self.FEDORA)
        link = self.dir / "system-auth"; os.symlink(real, link); self.use(link)
        with self.assertRaises(pam.PamError):
            pam.enable(native=True)
        self.assertEqual(real.read_text(), self.FEDORA)
        self.assertFalse((self.dir / "system-auth.ward-bak").exists())

    def test_missing_stack_is_a_clear_error(self):
        self.use(self.dir / "nope")
        with self.assertRaises(pam.PamError):
            pam.enable()


class DetectorPortability(unittest.TestCase):
    def test_yunet_failure_falls_back_to_hog(self):
        import cv2
        from ward.engine import detect
        if detect.dlib is None:
            self.skipTest("dlib not installed")
        m = detect.Models("yunet", 320)
        with unittest.mock.patch.object(m, "_yunet_detect", side_effect=cv2.error("dnn: unsupported layer")):
            m.detect(np.zeros((240, 320), np.uint8))
        self.assertEqual(m.detector_kind, "hog")
        self.assertIn("HOG", m.fallback_reason)

    def test_dlib_dir_override_is_searched_first(self):
        import tempfile
        from ward.engine import detect
        d = tempfile.mkdtemp(prefix="ward-dlib-")
        open(os.path.join(d, "shape_predictor_5_face_landmarks.dat"), "w").close()
        with unittest.mock.patch.dict(os.environ, {"WARD_DLIB_DIR": d}):
            self.assertEqual(str(detect.model_path("shape_predictor_5_face_landmarks.dat").parent), d)


class FastPath(unittest.TestCase):
    """Roadmap R1/R2/R3/R7/L3: what can be checked without a camera."""

    def test_async_open_reports_missing_device_without_blocking_the_caller(self):
        from ward.engine.capture import Capture, CaptureError
        pending = Capture.open_async({"ir": "/dev/video-nope", "rgb": ""})
        with self.assertRaises(CaptureError):
            pending.result(timeout=5)
        with self.assertRaises(CaptureError):
            Capture.open_async({"ir": "", "rgb": ""}).result(timeout=5)

    def test_cancel_releases_devices_opened_after_it(self):
        # R2/R3: close()/a failed attempt must never leave a late-opening camera held by nobody
        import threading as _th
        import time as _t
        from ward.engine import capture as capmod
        released = []

        class FakeCap:
            def __init__(self, s): self.s = s
            def release(self): released.append(self.s)
        go = _th.Event()

        def slow_open(spectrum, path, *a, **k):
            go.wait(2); return FakeCap(spectrum)
        mock = unittest.mock
        with mock.patch.object(capmod, "_open_one", slow_open), mock.patch.object(capmod, "_light_filter", lambda d, n: None):
            p = capmod.PendingCapture({"ir": "/dev/a", "rgb": "/dev/b"})
            t = _t.monotonic(); p.cancel(); self.assertLess(_t.monotonic() - t, 0.5)   # never blocks
            go.set(); p._thread.join(2)
        self.assertEqual(released, ["ir"])                                       # opened after cancel → released, RGB never opened

    def test_hw_apply_is_cheap_and_needs_no_subprocess(self):
        import time
        from ward import hw
        t = time.monotonic(); n = hw.apply(); dt = time.monotonic() - t
        self.assertGreaterEqual(n, 1); self.assertLess(dt, 0.05)
        self.assertEqual(hw.threads_for(12), 4); self.assertEqual(hw.threads_for(2), 1)

    def test_confident_reject_needs_enough_far_frames(self):
        from ward.engine.auth import Engine, Obs
        rec = {"early_reject": 0.65, "fusion_frames": 4}
        def o(d):
            return Obs(None, None, None, np.ones(128), False, "ok", d)
        far = [o(0.7) for _ in range(6)]
        self.assertTrue(Engine._confident_reject(far, rec))
        self.assertFalse(Engine._confident_reject(far[:5], rec))                       # not enough frames
        self.assertTrue(Engine._confident_reject(far[:5] + [o(0.5)], rec))             # one lucky frame no longer blocks it
        self.assertFalse(Engine._confident_reject(far[:3] + [o(0.4)] * 3, rec))          # half close: keep looking
        self.assertFalse(Engine._confident_reject(far, {"early_reject": 0, "fusion_frames": 4}))   # disabled

    def test_learning_stores_per_frame_samples(self):
        from ward.engine import store
        from ward.engine.auth import Engine, Obs
        from ward.engine.liveness import PASS, ABSTAIN
        rng = np.random.default_rng(1)
        base = rng.normal(size=128); base /= np.linalg.norm(base)
        st = store.Store(user="t")
        st.add("C/level", "ir", base, 0.9, None, samples=[base])
        eng = Engine.__new__(Engine)                      # no models, no hw: only _learn is exercised
        eng.models = None; eng.verbose = False; eng.events = None
        frames = []
        for _ in range(4):
            v = base + rng.normal(scale=0.02, size=128); frames.append(v / np.linalg.norm(v))
        fused = np.mean(frames, axis=0); fused /= np.linalg.norm(fused)
        eng._last_fused = {"ir": fused}; eng._last_samples = {"ir": frames}
        beh = {"learn": True, "learn_max_dist": 0.30, "learn_min_novelty": 0.25, "learn_per_bin": 2}
        d = float(np.linalg.norm(fused - base))
        self.assertLess(d, 0.25); self.assertLess(d, beh["learn_max_dist"])   # a confident accept that is not novel
        # below the novelty bar: nothing learned
        self.assertEqual(eng._learn(st, {"ir": [Obs(None, None, None, fused, False, "ok")]}, {"ir": d}, [PASS("cross")], beh, {}), "")
        beh["learn_min_novelty"] = 0.0
        st.save = lambda: None
        learned = eng._learn(st, {"ir": [Obs(None, None, None, fused, False, "ok")]}, {"ir": d}, [PASS("cross"), ABSTAIN("motion")], beh, {})
        self.assertEqual(learned, "ir:unknown")
        m = [m for m in st.models if m.learned][0]
        self.assertEqual(len(m.samples), 4)                # the frames, not just their mean
        # no PASS at all → never learn
        self.assertEqual(eng._learn(st, {"ir": []}, {"ir": d}, [ABSTAIN("motion")], beh, {}), "")


if __name__ == "__main__":
    unittest.main()
