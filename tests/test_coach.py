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
        cx, cy, R, _head = coach.ring_geometry(W, H)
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

    def _segs(self):
        from ward.engine import calibration as cal
        return [list(p[3]) for p in cal.RING_POSES if p[1] in cal.DIRECTIONAL_CUES and p[1] != "centre"]

    def test_shield_reaches_every_segment_at_its_target(self):
        import math
        segs = self._segs()
        W, H = 700, 393
        _cx, _cy, R, head = coach.ring_geometry(W, H)
        self.assertEqual(coach.ring_position(0.0, 0.0, segs), (0.0, 0.0))        # level head: centred
        for y, p in segs:
            place = coach.ring_position(y, p, segs)
            self.assertAlmostEqual(math.hypot(*place), 1.0, places=6, msg=str((y, p)))
            ox, oy = coach.ring_offset(place, R, head)
            self.assertAlmostEqual(math.atan2(oy, ox), coach._seg_angle((y, p)), places=6)
            k = head / 56.0
            edge = max(math.hypot(ox + mx * k, oy + my * k) for mx, my in coach._OUTLINE)
            self.assertAlmostEqual(edge, R, places=4)                            # its edge meets the ring
            beyond = [math.hypot(*coach.ring_position(y * f, p * f, segs)) for f in (0.5, 1.0, 1.5, 3.0)]
            self.assertEqual(beyond, sorted(beyond))
            self.assertLessEqual(beyond[-1], 1.0 + coach.BEYOND)
            self.assertGreater(beyond[2], 1.05)

    def test_shield_moves_without_jumps(self):
        # over the whole pose plane half a degree never moves the shield far, and which segment is
        # active is not an input at all, so lighting the next one cannot move it
        import math
        segs = self._segs()
        _cx, _cy, R, head = coach.ring_geometry(700, 393)

        def at(y, p):
            return coach.ring_offset(coach.ring_position(y, p, segs), R, head)
        worst = 0.0
        for y2 in range(-90, 91, 1):
            for p2 in range(-60, 61, 3):
                a, b = at(y2 / 2, p2 / 2), at(y2 / 2 + 0.5, p2 / 2)
                worst = max(worst, math.hypot(a[0] - b[0], a[1] - b[1]))
        self.assertLess(worst, 8.0)

        def pixels(active):
            ring = {"segs": segs, "done": [False] * 8, "active": active}
            buf = bytes(_render(yaw=8, pitch=3, ring=ring, reduce_motion=True, state="aside").get_data())
            cx, cy = 120, 156                                                     # the head's area only
            return [buf[(yy * 240 + cx - 25) * 4:(yy * 240 + cx + 45) * 4] for yy in range(cy - 25, cy + 25)]
        self.assertEqual(pixels(0), pixels(4))

    def test_segments_never_overlap(self):
        import math
        segs = self._segs()
        arcs = sorted((coach._seg_angle(s) % (2 * math.pi), coach.seg_half(segs, i)) for i, s in enumerate(segs))
        for (a, ha), (b, hb) in zip(arcs, arcs[1:]):
            self.assertLess(a + ha, b - hb)

    def test_too_far_turns_the_arrow_amber(self):
        def amber(state):
            buf = _render(yaw=45, ring={"segs": [[28, 0], [-28, 0]], "done": [], "active": 0}, state=state).get_data()
            return sum(1 for i in range(0, len(buf), 4) if buf[i + 2] > 200 and 130 < buf[i + 1] < 200 and buf[i] < 90)
        self.assertGreater(amber("far"), 50)
        self.assertGreater(amber("lost_far"), 50)
        self.assertEqual(amber("short"), 0)

    # -- the sweep: 90 ticks round the shield
    def _sweep(self, dark=True, t=1.0, reduce_motion=True, ticks=None, before=None, **kw):
        ring = coach.TickRing(); ring.step(0.0, ticks or [1.0] * 30 + [0.0] * 60, before, still=True)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 300, 300)
        args = dict(nose=(0.7, -0.7), off=(), gaps=(), state="short", cue="sweep", progress=0.0, lean=None)
        coach.draw_sweep(cairo.Context(surf), 300, 300, ring=ring, accent=(0.21, 0.52, 0.89), dark=dark, t=t, reduce_motion=reduce_motion,
                         **{**args, **kw})
        surf.flush()
        return bytes(surf.get_data())

    def test_sweep_states_differ_without_colour_and_without_motion(self):
        def grey(buf):                                            # opacity alone: hue and brightness removed
            return bytes(255 if a > 60 else 0 for a in buf[3::4])
        seen = {k: grey(self._sweep(**kw)) for k, kw in {
            "short": {}, "far": {"state": "far"}, "fast": {"state": "fast"}, "lost": {"state": "lost"}, "gaps": {"gaps": [2.0]},
            "again": {"before": [1.0] * 90}, "off": {"off": range(60, 75)}}.items()}
        names = list(seen)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                self.assertGreater(sum(x != y for x, y in zip(seen[a], seen[b])), 60, f"{a} and {b} look the same")

    def test_sweep_is_still_with_reduced_motion(self):
        for kw in ({}, {"state": "far"}, {"state": "fast"}, {"gaps": [1.0]}, {"badge": "ok", "badge_age": 9.0}, {"busy": True}):
            self.assertEqual(self._sweep(t=1.0, **kw), self._sweep(t=3.3, **kw), str(kw))

    def test_sweep_follows_the_theme(self):
        self.assertNotEqual(self._sweep(dark=True), self._sweep(dark=False))

    def test_ring_keeps_the_first_lap_when_the_second_starts(self):
        r = coach.TickRing()
        for _ in range(200):
            r.step(0.05, [1.0] * 90)
        self.assertGreater(min(r.lit), 0.95)
        for _ in range(200):
            moving = r.step(0.05, [0.0] * 90, [1.0] * 90)
        self.assertFalse(moving)                                  # it comes to rest, so the timer can stop
        self.assertGreater(min(r.kept), 0.95); self.assertLess(max(r.lit), 0.05)
        r.reset(); r.step(0.0, [0.0] * 90, None, still=True); self.assertLess(max(r.lit), 0.05)


if __name__ == "__main__":
    unittest.main()
