"""Emitter control (roadmap L1): tool-file parsing, OFF-state discovery, toggle bench, shadow pair."""
import itertools
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ward.engine import emitter
from ward.engine.capture import Frame

TOOL_FILE = """- status: start
  unit: 4
  selector: 2
  current:
    - 0
    - 32
  maximum:
    - 255
    - 255
  minimum:
    - 0
    - 0
- status: idle
  unit: 4
  selector: 3
  current:
    - 0
  maximum:
    - 255
  minimum:
    - 0
"""


class FakeXU:
    def __init__(self, cur: dict, default: dict | None = None):
        self.cur = dict(cur); self.default = default or {}; self.log = []

    def get(self, unit, selector, size, code=emitter.UVC_GET_CUR):
        if code == emitter.UVC_GET_CUR:
            return self.cur[(unit, selector)]
        if code == emitter.UVC_GET_DEF and (unit, selector) in self.default:
            return self.default[(unit, selector)]
        raise OSError("unsupported")

    def set(self, unit, selector, value):
        self.cur[(unit, selector)] = bytes(value); self.log.append((unit, selector, bytes(value)))

    def close(self):
        pass


class Parsing(unittest.TestCase):
    def test_parse_and_state(self):
        ins = emitter.parse_tool_file(TOOL_FILE)
        self.assertEqual(len(ins), 2)
        self.assertEqual((ins[0].unit, ins[0].selector, ins[0].on, ins[0].status), (4, 2, b"\x00\x20", "start"))
        self.assertEqual(ins[1].status, "idle")
        d = Path(tempfile.mkdtemp())
        self.assertEqual(emitter.tool_state(d), "absent")
        (d / "dev").write_text(TOOL_FILE.replace("status: start", "status: idle", 1))
        self.assertEqual(emitter.tool_state(d), "none")               # this machine's situation
        self.assertEqual(emitter.load_instructions(d), [])
        (d / "dev").write_text(TOOL_FILE)
        self.assertEqual(emitter.tool_state(d), "working")
        self.assertEqual(len(emitter.load_instructions(d)), 1)


class Switching(unittest.TestCase):
    def test_off_state_is_what_was_there_before(self):
        ins = [emitter.Instruction(4, 2, b"\x00\x20")]
        xu = FakeXU({(4, 2): b"\x00\x00"})
        em = emitter.Emitter("/dev/videoX", ins, xu=xu)
        self.assertTrue(em.available)
        self.assertTrue(em.on()); self.assertEqual(xu.cur[(4, 2)], b"\x00\x20")
        self.assertTrue(em.off()); self.assertEqual(xu.cur[(4, 2)], b"\x00\x00")

    def test_off_state_falls_back_to_default_then_minimum(self):
        ins = [emitter.Instruction(4, 2, b"\x00\x20", minimum=b"\x00\x00")]
        xu = FakeXU({(4, 2): b"\x00\x20"}, default={(4, 2): b"\x00\x05"})   # already on at boot
        em = emitter.Emitter("/dev/videoX", ins, xu=xu)
        self.assertTrue(em.available); em.off(); self.assertEqual(xu.cur[(4, 2)], b"\x00\x05")
        xu = FakeXU({(4, 2): b"\x00\x20"})
        em = emitter.Emitter("/dev/videoX", ins, xu=xu)
        self.assertTrue(em.available); em.off(); self.assertEqual(xu.cur[(4, 2)], b"\x00\x00")
        # no way to tell OFF: unavailable, never raises
        em = emitter.Emitter("/dev/videoX", [emitter.Instruction(4, 2, b"\x00\x20")], xu=FakeXU({(4, 2): b"\x00\x20"}))
        self.assertFalse(em.available); self.assertIn("OFF", em.error)

    def test_no_instruction_means_unavailable(self):
        em = emitter.Emitter("/dev/videoX", [], xu=FakeXU({}))
        self.assertFalse(em.available); self.assertIn("no working", em.error)


class Bench(unittest.TestCase):
    def _sim(self, delay_frames: int, on_level: float = 120.0, off_level: float = 30.0):
        """A camera whose brightness follows the LED state after `delay_frames` frames."""
        ins = [emitter.Instruction(4, 2, b"\x01")]
        xu = FakeXU({(4, 2): b"\x00"})
        em = emitter.Emitter("/dev/videoX", ins, xu=xu)
        history = []
        def read():
            history.append(xu.cur[(4, 2)] == b"\x01")
            state = history[-1 - delay_frames] if len(history) > delay_frames else history[0]
            return np.full((4, 4), on_level if state else off_level, np.uint8)
        return em, read, xu

    def test_fast_toggle_is_usable(self):
        em, read, xu = self._sim(delay_frames=1)
        r = emitter.toggle_bench(em, read, cycles=2, frames_per_state=6, fps=30)
        self.assertTrue(r.usable, r.reason); self.assertEqual(r.latency_ms, 33)
        self.assertAlmostEqual(r.delta, 90, delta=1)
        self.assertEqual(xu.cur[(4, 2)], b"\x01")                   # left ON

    def test_slow_toggle_is_rejected(self):
        em, read, _ = self._sim(delay_frames=5)
        r = emitter.toggle_bench(em, read, cycles=2, frames_per_state=8, fps=30)
        self.assertFalse(r.usable); self.assertGreater(r.latency_ms, emitter.SHADOW_MAX_LATENCY_MS)

    def test_a_slow_light_is_remembered(self):
        """Saved as measured: the light check stays off, and the app stops offering to set it up."""
        import copy
        from types import SimpleNamespace
        from unittest import mock
        from ward import reasons
        from ward.cli import setup
        from ward.engine import capture, config
        cfg = copy.deepcopy(config.DEFAULTS); cfg["cameras"]["ir"] = "a"; cfg["emitter"].update(unit=4, selector=2, on="1", off="0")
        cam = SimpleNamespace(path="/dev/videoX", is_ir=True, describe=lambda: "x")
        slow = emitter.BenchResult(on_mean=90, off_mean=10, latency_ms=200)
        saved = []
        with mock.patch.object(config, "load", lambda *a: cfg), mock.patch.object(config, "save", saved.append), \
             mock.patch.object(config, "camera_paths", lambda c: ({"ir": "/dev/videoX"}, [])), mock.patch.object(setup.cameras, "list_cameras", lambda: [cam]), \
             mock.patch.object(setup.cameras, "pick_pair", lambda c: (cam, None)), mock.patch.object(capture, "Capture", mock.MagicMock()), \
             mock.patch.object(emitter, "Emitter", mock.MagicMock()), mock.patch.object(emitter, "toggle_bench", lambda *a: slow), \
             mock.patch.object(setup.probe, "is_root", lambda: True):
            self.assertEqual(setup.cmd_emitter(SimpleNamespace(action="toggle-bench")), 1)
        self.assertEqual(saved[0]["liveness"]["shadow_toggle_ms"], 200)
        self.assertEqual(reasons.fixes("liveness", saved[0]), []); self.assertFalse(reasons.strong_check(saved[0]))

    def test_no_brightness_change_is_reported(self):
        em, read, _ = self._sim(delay_frames=1, on_level=40, off_level=35)
        r = emitter.toggle_bench(em, read, cycles=2, frames_per_state=6)
        self.assertFalse(r.usable); self.assertIn("only", r.reason)

    def test_shadow_pair_leaves_emitter_on(self):
        em, read, xu = self._sim(delay_frames=0)
        off, on = emitter.shadow_pair(em, read, settle_frames=1)
        self.assertEqual((int(off.mean()), int(on.mean())), (30, 120)); self.assertEqual(xu.cur[(4, 2)], b"\x01")
        em2 = emitter.Emitter("/dev/videoX", [], xu=FakeXU({}))
        self.assertEqual(emitter.shadow_pair(em2, read), (None, None))


class Levels(unittest.TestCase):
    def test_level_values_scalar_only(self):
        v = emitter.level_values(b"\x00", b"\x19", 6)               # off=0, on=25
        self.assertEqual((v[0], v[-1], len(v)), (0, 25, 7))
        self.assertEqual(v, sorted(set(v)))
        self.assertEqual(emitter.level_values(b"\x19", b"\x19", 6), [25])   # on == off
        self.assertEqual(emitter.level_values(b"\x00\x00", b"\x00\x20", 6), [])  # multi-byte: not dimmable

    def test_levels_sweep_maps_value_to_face_brightness_and_restores(self):
        ins = emitter.Instruction(5, 2, b"\x19"); ins.off = b"\x00"   # on=25, off=0
        xu = FakeXU({(5, 2): b"\x00"})
        em = emitter.Emitter("/dev/videoX", [ins], xu=xu)
        self.assertTrue(em.available)

        def read_face():
            v = xu.cur[(5, 2)][0]
            return np.full((20, 20), min(255, v * 11), np.uint8)     # brighter LED → brighter face (clips high)
        rows = emitter.levels_sweep(em, read_face, ins, steps=5, frames_per_state=2)
        self.assertTrue(rows)
        vals = [r[0] for r in rows]; means = [r[1] for r in rows]
        self.assertEqual(vals, sorted(vals))
        self.assertLess(means[0], means[-1])                         # low values are dimmer
        self.assertEqual(xu.cur[(5, 2)], b"\x19")                    # left at full ON


def _frame(spectrum: str, mean: int) -> Frame:
    g = np.full((40, 40), mean, np.uint8)
    return Frame(spectrum, time.monotonic(), g, cv2.cvtColor(g, cv2.COLOR_GRAY2RGB))


class _SeqCap:
    """A Capture stand-in cycling a fixed IR-brightness sequence beside a steady RGB frame."""

    def __init__(self, ir_means, rgb_mean):
        self._it = itertools.cycle(ir_means)
        self.rgb_mean = rgb_mean
        self.sync_seen = []

    def read_set(self, sync=True):
        self.sync_seen.append(sync)
        return {"ir": _frame("ir", next(self._it)), "rgb": _frame("rgb", self.rgb_mean)}


class _NoFace:
    """detect() never finds a face: the verdict must rest on the brightest IR frame alone."""

    def detect(self, gray):
        return None


class EmitterWindow(unittest.TestCase):
    """Issue #31: the firmware lights the IR LED on alternate frames (~3 then ~95). A single-frame
    verdict flips between 'works' and 'not firing'; judge by the brightest of the last N frames."""

    def _run(self, ir_means, rgb_mean):
        from ward import gui
        cap = _SeqCap(ir_means, rgb_mean)
        state, msg = gui.emitter_check(cap, _NoFace(), gui=False, seconds=0.05)
        return state, msg, cap

    def test_alternating_bright_dark_reads_lit(self):
        state, msg, cap = self._run([3, 95], rgb_mean=20)   # dark room, LED lit every other frame
        self.assertEqual(state, "ok", msg)
        self.assertTrue(cap.sync_seen and not any(cap.sync_seen))   # emitter_check must use sync=False

    def test_steady_dark_reads_not_firing(self):
        state, msg, _ = self._run([3, 4], rgb_mean=20)      # dark room, IR never lights
        self.assertEqual(state, "dead", msg)


if __name__ == "__main__":
    unittest.main()
