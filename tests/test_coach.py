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


if __name__ == "__main__":
    unittest.main()
