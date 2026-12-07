"""read_set sync vs sync=False (issue #31).

When the IR and RGB cameras share one USB bus the RGB stream runs far slower than IR. Under the
default sync=True pairing almost every RGB frame is older than the fresh IR frame by more than
SYNC_TOLERANCE_MS and gets dropped, so RGB effectively starves. sync=False (opt-in, non-auth
callers only) returns the newest frame of each camera independently with no such dropping. The
auth path keeps calling the synced form, so its behaviour must be byte-for-byte unchanged.
"""
import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ward.engine import capture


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


if __name__ == "__main__":
    unittest.main()
