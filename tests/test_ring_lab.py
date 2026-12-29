"""tools/ring_lab.py without a camera: the scripted head, the live path on fake frames, every drawing."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from tools import ring_lab  # noqa: E402
from ward import guide  # noqa: E402


class DemoRun(unittest.TestCase):
    def test_script_goes_too_far_loses_the_face_and_still_finishes(self):
        s = ring_lab.Session(); d = ring_lab.Demo(s); g = guide.PoseGuide()
        states, t = [], 0.0
        while not s.finished and t < 60:
            t += 1 / 30
            snap = s.step(t, d.pose_at(t))
            states.append(g.update(t, snap["index"], snap["pose"], snap["target"], reach=snap["reach"]))
        self.assertTrue(s.finished)
        for wanted in ("short", "arrived", "far", "lost_far", "lost", "searching"):
            self.assertIn(wanted, set(states))


class LivePath(unittest.TestCase):
    def test_camera_tracks_in_display_space(self):
        from enroll_harness import Clock, FakeCap, FakeModels, World
        from ward.engine import capture, config, detect, emitter, pose
        world, clock = World(), Clock(); world.t0 = clock()
        yaw = [6.0]                                       # camera convention, resting 6° off
        cap = FakeCap(world, clock, ("ir",)); cap.close = lambda: None
        with mock.patch.object(config, "camera_paths", lambda c: ({"ir": "/dev/null"}, [])), \
                mock.patch.object(capture, "Capture", lambda d: cap), mock.patch.object(emitter, "instructions_for", lambda c: []), \
                mock.patch.object(detect, "Models", lambda *a, **k: FakeModels(world, clock)), \
                mock.patch.object(pose, "estimate", lambda *a, **k: pose.Pose(yaw[0], 2.0, 0.0)), \
                mock.patch.object(ring_lab.time, "monotonic", clock):
            cam = ring_lab.Camera(ring_lab.Session())
            for _ in range(60):
                clock.advance(1 / 30); out = cam.step()
            self.assertAlmostEqual(out["pose"][0], 0.0, places=3)
            yaw[0] = 26.0
            for _ in range(60):
                clock.advance(1 / 30); out = cam.step()
            self.assertAlmostEqual(out["pose"][0], -20.0, delta=1.0)      # mirrored once
            cam.close()


class Drawings(unittest.TestCase):
    def test_every_variant_draws_every_state(self):
        try:
            import cairo
            from tools import coach_variants as cv
        except ImportError as e:
            raise unittest.SkipTest(str(e))
        look = dict(cue="right", progress=0.4, ok=False, accent=(0.2, 0.5, 0.9), dark=True, t=1.0, blink=0.0, bob=0.0,
                    glance=(0, 0), reduce_motion=False, gain=1.0, ring={"segs": ring_lab.SEGS, "done": [True], "active": 1})
        for name, fn in cv.VARIANTS:
            frames = set()
            for state, yaw in (("short", 5), ("arrived", 20), ("far", 45), ("lost_far", 40), ("lost", 10), ("searching", 0)):
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 300, 240); mem = {}
                frame = dict(look, state=state, yaw=yaw, pitch=yaw / 2)
                for _ in range(90):
                    cv.magnet_step(mem, frame, 1 / 60, (300, 240)); cv.sweep_mark(mem, frame, 1 / 60)
                fn(cairo.Context(surf), 300, 240, frame, mem)
                surf.flush(); frames.add(bytes(surf.get_data()))
            self.assertEqual(len(frames), 6, name)

    def test_window_switches_live(self):
        try:
            lab = ring_lab.make_window(ring_lab.Session(), mock.Mock())
        except Exception as e:                                     # no GTK / no display
            raise unittest.SkipTest(f"GTK unavailable: {e}")
        self.assertIn("1 Slide", lab.line.get_label())
        for ch, name in (("2", "Fill"), ("3", "Sweep"), ("4", "Magnet"), ("1", "Slide")):
            self.assertTrue(lab._on_key(None, ord(ch), 0, 0))
            self.assertIn(name, lab.line.get_label())
            lab._apply({"pose": (10.0, 2.0), "seen": True})
        lab.travel.set_value(120)
        self.assertIn("travel 120%", lab.line.get_label())
        self.assertAlmostEqual(lab.coach.gain, 1.2)
        lab.coach.stop()


if __name__ == "__main__":
    unittest.main()
