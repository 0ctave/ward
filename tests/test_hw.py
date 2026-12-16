"""Hardware setup (ward/hw.py) — specifically roadmap R2: nothing expensive runs on the auth path.

`hw.profile()` spawns `powerprofilesctl` and probes OpenCL; it must never be called while authenticating
(it added ~80 ms per attempt). The engine calls `hw.apply()` (thread count only) and, for models, only
`hw.dnn_target(accel)`, which must stay subprocess-free on the default CPU accelerator. These guards fail
if a refactor reintroduces a probe on the hot path."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ward import hw  # noqa: E402


class NoProbesOnTheAuthPath(unittest.TestCase):
    def test_apply_sets_threads_without_a_subprocess(self):
        # apply() is called at Engine.__init__ on every process; it must not shell out.
        with mock.patch.object(hw.subprocess, "run", side_effect=AssertionError("subprocess on apply()")) as run:
            n = hw.apply()
        self.assertGreaterEqual(n, 1)                 # it still returns a sane thread count
        run.assert_not_called()

    def test_dnn_target_cpu_does_not_profile(self):
        # the default accelerator is "cpu"; resolving the DNN target must not call profile()
        with mock.patch.object(hw, "profile", side_effect=AssertionError("profile() on the auth path")):
            backend, target = hw.dnn_target("cpu")
        self.assertEqual(target, cv2.dnn.DNN_TARGET_CPU)

    def test_dnn_target_opencl_is_the_only_path_that_profiles(self):
        # opencl is opt-in (never the auth default); it legitimately consults profile() once at model init
        with mock.patch.object(hw, "profile", return_value=mock.Mock(opencl=False)) as prof:
            hw.dnn_target("opencl")
        prof.assert_called_once()


if __name__ == "__main__":
    unittest.main()
