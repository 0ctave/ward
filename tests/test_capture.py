"""read_set sync / pair_drop (issue #31).

When the IR and RGB cameras share one USB bus the RGB stream runs far slower than IR. Under a
sync=True + pair_drop=True pairing almost every RGB frame is older than the fresh IR frame by more
than SYNC_TOLERANCE_MS and gets dropped, so RGB starves. Two ways to keep RGB:
  - sync=False (opt-in, non-auth callers — emitter probe, enrol sampling): newest of each camera
    independently, no pairing, no dropping.
  - sync=True + pair_drop=False (the AUTH path): IR still paces the loop at full rate, but the
    companion RGB frame is no longer discarded for lagging — RGB reaches recognition and the
    anti-spoof voter. cross_spectrum re-checks the timestamps itself and ABSTAINs on a stale pair.
"""
import os
import sys
import types
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ward.engine import auth as authmod
from ward.engine import capture
from ward.engine.detect import Box
from ward.engine.liveness import Result


def _frame(spectrum: str, mean: int, t: float) -> capture.Frame:
    g = np.full((8, 8), mean, np.uint8)
    return capture.Frame(spectrum, t, g, cv2.cvtColor(g, cv2.COLOR_GRAY2RGB))


class StubReader:
    """A _Reader stand-in with a frame I set by hand (deterministic, no threads/timing)."""

    def __init__(self, spectrum: str):
        self.spectrum = spectrum
        self.frame: capture.Frame | None = None
        self.seq = 0

    def push(self, mean: int, t: float) -> None:
        self.seq += 1
        self.frame = _frame(self.spectrum, mean, t)

    def latest(self, after_seq: int = -1, timeout: float = 0.2):
        return self.frame, self.seq


def _capture(readers: dict) -> capture.Capture:
    cap = capture.Capture.__new__(capture.Capture)
    cap.lost = ""
    cap._late = None
    cap.readers = readers
    cap._seen = {s: -1 for s in readers}
    cap.caps = {}                 # empty → _watch() is a no-op (no RGB to drop against)
    cap._starved = 0
    cap._dropped_rgb = False
    return cap


class ReadSetSync(unittest.TestCase):
    def test_sync_drops_the_stale_frame_but_sync_false_keeps_both(self):
        ir, rgb = StubReader("ir"), StubReader("rgb")
        cap = _capture({"ir": ir, "rgb": rgb})
        # fresh IR, RGB 100 ms older — well past SYNC_TOLERANCE_MS (40 ms): the shared-USB case
        ir.push(90, 1.0)
        rgb.push(80, 0.90)

        synced = cap.read_set()                       # default sync=True: the auth path
        self.assertEqual(set(synced), {"ir"})         # the stale RGB frame is dropped

        cap._seen = {"ir": -1, "rgb": -1}             # reset the per-caller cursor
        kept = cap.read_set(sync=False)               # non-auth callers
        self.assertEqual(set(kept), {"ir", "rgb"})    # no sync-drop: both survive
        self.assertEqual(int(kept["rgb"].gray.mean()), 80)

    def test_sync_keeps_a_simultaneous_pair(self):
        ir, rgb = StubReader("ir"), StubReader("rgb")
        cap = _capture({"ir": ir, "rgb": rgb})
        ir.push(90, 1.0)
        rgb.push(80, 1.01)                            # 10 ms apart, within tolerance
        self.assertEqual(set(cap.read_set()), {"ir", "rgb"})

    def test_auth_path_pair_drop_false_keeps_lagging_rgb(self):
        # the auth loop reads sync=True (IR paces) but pair_drop=False: a shared-USB RGB frame 100 ms
        # behind the fresh IR frame must survive, so RGB recognition + anti-spoof are not starved.
        ir, rgb = StubReader("ir"), StubReader("rgb")
        cap = _capture({"ir": ir, "rgb": rgb})
        ir.push(90, 1.0)
        rgb.push(80, 0.90)                            # 100 ms older — would be dropped under pair_drop=True
        out = cap.read_set(pair_drop=False)
        self.assertEqual(set(out), {"ir", "rgb"})     # both kept despite the lag
        self.assertEqual(int(out["rgb"].gray.mean()), 80)
        # the default (pair_drop=True) still drops it — non-auth callers are unaffected
        cap._seen = {"ir": -1, "rgb": -1}
        self.assertEqual(set(cap.read_set()), {"ir"})

    def test_sync_false_returns_newest_of_each_independently(self):
        ir, rgb = StubReader("ir"), StubReader("rgb")
        cap = _capture({"ir": ir, "rgb": rgb})
        # IR has advanced several frames while RGB produced just one, far older
        for i in range(5):
            ir.push(90 + i, 1.0 + i * 0.03)
        rgb.push(70, 0.5)
        out = cap.read_set(sync=False)
        self.assertEqual(set(out), {"ir", "rgb"})
        self.assertEqual(int(out["ir"].gray.mean()), 94)   # newest IR
        self.assertEqual(int(out["rgb"].gray.mean()), 70)  # the one RGB frame, not discarded


class PrimaryOpenFallback(unittest.TestCase):
    """If the preferred IR camera can't open (busy, transient driver error) but RGB is configured and
    openable, the capture must fall back to RGB as primary rather than aborting the whole attempt —
    otherwise a profile-A machine drops straight to the password when another process holds IR."""

    def test_ir_open_failure_falls_back_to_rgb(self):
        def fake_open(spectrum, path, *a, **k):
            if spectrum == "ir":
                raise capture.CaptureError("ir busy")
            return f"cap:{spectrum}"
        with mock.patch.object(capture, "_open_one", side_effect=fake_open):
            res = capture._open_all({"ir": "/dev/video2", "rgb": "/dev/video0"})
        self.assertEqual(set(res), {"rgb"})            # IR failed, RGB carries the capture
        self.assertEqual(res["rgb"], "cap:rgb")

    def test_rgb_secondary_failure_is_not_fatal(self):
        def fake_open(spectrum, path, *a, **k):
            if spectrum == "rgb":
                raise capture.CaptureError("rgb busy")
            return f"cap:{spectrum}"
        with mock.patch.object(capture, "_open_one", side_effect=fake_open):
            res = capture._open_all({"ir": "/dev/video2", "rgb": "/dev/video0"})
        self.assertEqual(set(res), {"ir"})             # IR primary, RGB absent (fail soft), no raise

    def test_all_fail_raises(self):
        with mock.patch.object(capture, "_open_one", side_effect=capture.CaptureError("busy")):
            with self.assertRaises(capture.CaptureError):
                capture._open_all({"ir": "/dev/video2", "rgb": "/dev/video0"})


class BusyRetry(unittest.TestCase):
    """Roadmap R3: a busy V4L2 node is retried briefly before giving up — the common cause of a failed
    open is the previous attempt (or a preview) still releasing the device. Guards the retry count and
    spacing so a refactor can't silently drop them back to a single try (every miss → the password)."""

    def _patches(self, opens_after, sleeps):
        from unittest.mock import patch
        calls = {"n": 0}

        def make_vcap(idx, backend):
            calls["n"] += 1
            c = mock.Mock()
            c.isOpened.return_value = calls["n"] > opens_after   # "opens" only after `opens_after` tries
            return c

        return calls, [
            patch.object(capture.cv2, "VideoCapture", side_effect=make_vcap),
            patch("ward.engine.libcamera_capture.is_libcamera_device", return_value=False),
            patch.object(capture.os.path, "exists", return_value=True),
            patch.object(capture, "is_physical", return_value=True),
            patch.object(capture.time, "sleep", side_effect=lambda s: sleeps.append(s)),
        ]

    def test_busy_then_opens_on_retry(self):
        sleeps = []
        calls, ps = self._patches(opens_after=2, sleeps=sleeps)   # fails twice, opens on the 3rd try
        for p in ps:
            p.start()
        try:
            cap = capture._open_one("ir", "/dev/video2", retries=2, retry_ms=150)
        finally:
            for p in ps:
                p.stop()
        self.assertIsNotNone(cap)
        self.assertEqual(calls["n"], 3)                 # two retries after the first miss
        self.assertEqual(sleeps, [0.15, 0.15])          # 150 ms apart, exactly as configured

    def test_still_busy_raises_after_the_retries(self):
        sleeps = []
        calls, ps = self._patches(opens_after=99, sleeps=sleeps)  # never opens
        for p in ps:
            p.start()
        try:
            with self.assertRaises(capture.CaptureError):
                capture._open_one("ir", "/dev/video2", retries=2, retry_ms=150)
        finally:
            for p in ps:
                p.stop()
        self.assertEqual(calls["n"], 3)                 # 1 + 2 retries, then it gives up
        self.assertEqual(len(sleeps), 2)                # slept between attempts, not after the last


class CrossSpectrumSimultaneity(unittest.TestCase):
    """Because the auth loop now reads unpaired (pair_drop=False), the IR and RGB 'latest' frames can
    be far apart in time on a shared-USB module. cross_spectrum compares the two face boxes
    geometrically, so it must ABSTAIN on a stale pair rather than invent a liveness signal."""

    def _obs(self, spectrum, t, box):
        g = np.full((360, 640), 120, np.uint8)
        fr = capture.Frame(spectrum, t, g, cv2.cvtColor(g, cv2.COLOR_GRAY2RGB))
        return authmod.Obs(fr, None, box, None, False)

    def _cross_vote(self, ir_t, rgb_t):
        eng = authmod.Engine.__new__(authmod.Engine)       # bare: _liveness needs no instance state here
        box = Box(100, 100, 120, 120)                       # identical boxes → IoU 1.0 when it does vote
        obs = {"ir": [self._obs("ir", ir_t, box)], "rgb": [self._obs("rgb", rgb_t, box)]}
        live = {"cross_spectrum": True, "antispoof_cnn": False, "motion": False,
                "shadow_test": "off", "active_ir": False}
        st = types.SimpleNamespace(calib={"s": 1.0, "dx": 0.0, "dy": 0.0})
        votes = eng._liveness(st, obs, {"ir", "rgb"}, live)
        return next(v for v in votes if v.voter == "cross")

    def test_stale_pair_abstains(self):
        v = self._cross_vote(1.0, 0.80)                     # 200 ms apart — far past SYNC_TOLERANCE_MS
        self.assertEqual(v.result, Result.ABSTAIN)
        self.assertIn("simultaneous", v.reason)

    def test_simultaneous_pair_still_votes(self):
        v = self._cross_vote(1.0, 1.01)                     # 10 ms apart — within tolerance → real vote
        self.assertEqual(v.result, Result.PASS)
        self.assertNotIn("simultaneous", v.reason)


if __name__ == "__main__":
    unittest.main()
