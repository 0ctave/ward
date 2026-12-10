"""The enrol coach renderer (ward/coach.py) is pure Cairo — no camera, no GTK — so the whole pose
vocabulary can be rendered and checked here. Guards the geometry math (pivot, parallax, cues) and
theme adaptation against regressions; the GTK wrapper (appui.CoachView) is a thin shell around it."""
import unittest

try:                                  # pycairo is absent on the distro-python CI runner; skip there
    import cairo
    from ward import coach
    _CAIRO_ERR = None
except Exception as e:                # pragma: no cover - import-time only
    cairo = coach = None
    _CAIRO_ERR = e


def _render(**kw):
    W, H = 240, 300
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(surf)
    coach.draw(cr, W, H, **kw)
    surf.flush()
    return surf


def _ink(surf) -> int:
    """Count non-transparent pixels — a cheap 'it actually drew something' probe."""
    buf = surf.get_data()
    return sum(1 for i in range(3, len(buf), 4) if buf[i])


@unittest.skipUnless(cairo is not None, f"cairo unavailable: {_CAIRO_ERR}")
class Coach(unittest.TestCase):
    CUES = ["centre", "up", "down", "left", "right", "upleft", "upright",
            "downleft", "downright", "closer", "away", "light"]

    def test_every_cue_draws(self):
        for cue in self.CUES:
            surf = _render(cue=cue, yaw=-28 if "left" in cue else (28 if "right" in cue else 0),
                           pitch=18 if "up" in cue else (-24 if "down" in cue else 0), t=0.3)
            self.assertGreater(_ink(surf), 500, f"{cue} drew nothing")

    def test_progress_and_ok_states(self):
        for kw in ({"progress": 0.0}, {"progress": 0.6}, {"ok": True}):
            self.assertGreater(_ink(_render(cue="left", yaw=-28, **kw)), 500)

    def test_arrow_flags_directions(self):
        self.assertEqual(coach.arrow_flags(0, 0, "centre"), ())
        self.assertEqual(coach.arrow_flags(0, 18, "up"), ("up",))
        self.assertEqual(coach.arrow_flags(0, -24, "down"), ("down",))
        self.assertEqual(coach.arrow_flags(-28, 0, "left"), ("left",))
        self.assertEqual(coach.arrow_flags(28, 0, "right"), ("right",))
        self.assertEqual(set(coach.arrow_flags(-19.8, 12.7, "upleft")), {"up", "left"})
        self.assertEqual(set(coach.arrow_flags(19.8, -17.0, "downright")), {"down", "right"})

    def test_special_cues_have_no_direction_arrows(self):
        for cue in ("closer", "away", "light", "centre"):
            self.assertEqual(coach.arrow_flags(0, 0, cue), ())

    def test_pose_clamped_to_extents(self):
        # way past the extents must not blow up or shift beyond the clamped pose
        self.assertGreater(_ink(_render(cue="left", yaw=-999, pitch=999)), 500)

    def test_palette_adapts_to_theme(self):
        acc = (0.21, 0.52, 0.89)
        pd, ed, gd = coach.palette(acc, True)
        pl, el, gl = coach.palette(acc, False)
        self.assertEqual(gd, acc)                 # glow is the accent itself
        self.assertEqual(gl, acc)
        self.assertLess(sum(pd), sum(pl))         # dark fill is darker than light fill
        self.assertNotEqual(pd, pl)

    def test_green_is_status_not_accent(self):
        # the confirm colour is fixed green regardless of the accent
        self.assertEqual(coach.GREEN, (0.18, 0.76, 0.42))

    def test_reduce_motion_freezes_time(self):
        # with reduce_motion the frame must not depend on t (no pulse/throb/breathe); without it, it does
        a = _render(cue="centre", t=0.0, reduce_motion=True)
        b = _render(cue="centre", t=5.0, reduce_motion=True)
        self.assertEqual(bytes(a.get_data()), bytes(b.get_data()))
        c = _render(cue="centre", t=0.0)
        d = _render(cue="centre", t=5.0)
        self.assertNotEqual(bytes(c.get_data()), bytes(d.get_data()))

    def test_covered_segment_marked_by_a_node(self):
        # a covered direction gets a solid node (a SHAPE cue), not green alone — so a done segment's
        # node point is strongly green+opaque, far more than the faint to-do arc at the same spot
        import math
        W, H = 240, 300
        segs = [(0, 24), (28, 0), (0, -24), (-28, 0)]
        hw = min(W, H) * 0.19
        cx, cy, R = W * 0.5, H * 0.52, hw * 1.62
        ang = math.atan2(-segs[0][1], segs[0][0])          # the first segment's screen angle
        nx, ny = int(cx + math.cos(ang) * R), int(cy + math.sin(ang) * R)

        def green_at(ring):                                # sum of green·alpha in an 11×11 box at the node
            buf = _render(ring=ring).get_data()
            tot = 0
            for yy in range(ny - 5, ny + 6):
                for xx in range(nx - 5, nx + 6):
                    o = (yy * W + xx) * 4
                    tot += buf[o + 1] * buf[o + 3]         # ARGB32 is BGRA little-endian: G=byte1, A=byte3
            return tot

        done = green_at({"segs": segs, "done": [True, False, False, False], "active": None})
        todo = green_at({"segs": segs, "done": [False] * 4, "active": None})
        self.assertGreater(done, todo * 2 + 1000)


if __name__ == "__main__":
    unittest.main()
