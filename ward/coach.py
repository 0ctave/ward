"""The enrol *coach*: a shield-headed guide that demonstrates each pose for the user to copy.

Pure Cairo, no GTK — so it renders to a plain ImageSurface for PNG verification (GNOME 46
blocks D-Bus screenshots) and `appui.CoachView` is only a thin DrawingArea around `draw()`.

Design (see the design mock): the head is the ward shield (brand tie-in); it reads as a real
3-D turn via two depth planes — the **face** (eyes + mouth) shifts more than the **silhouette**
behind it — plus an asymmetric yaw pivot (the near edge is anchored, the far edge recedes) and a
pitch foreshorten. One throbbing arrow points the way, a ring fills while the pose is held, and a
green check confirms. Lean-in/out grow/shrink the head.

Everything here is DISPLAY space already (rule 5: `gui.to_display` applies the mirror sign exactly
once, upstream). `yaw < 0` = the user's left; `pitch > 0` = up. Colours derive from the libadwaita
accent + light/dark (`accent`, `dark`), so the coach follows the user's theme; green is reserved
for "held / done" status and never tracks the accent.
"""
from __future__ import annotations

import math

MAX_YAW, MAX_PITCH = 28.0, 24.0          # the SETUP_POSES extents; poses are clamped to these
GREEN = (0.18, 0.76, 0.42)               # status only (held / confirmed), never the accent
AMBER = (0.96, 0.66, 0.22)               # status only (too far: come back)
# ring mode: the head is small enough to travel, and docks against the inside of its segment
RING_R, RING_HEAD = 0.33, 0.118          # ring radius / head half-width, as a share of min(W, H)
PORTRAIT = 0.19                          # head half-width share when it fills the stage (intro, guided, done)
BEYOND = 0.16                            # most extra travel past the segment, as a share of the way there


def _mix(a, b, t: float):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def palette(accent, dark: bool):
    """Shield fill / edge / glow from the theme accent. Dark: near-black fill, lightened edge.
    Light: near-white fill, darkened edge. Glow is the accent itself (dimmed in light mode)."""
    if dark:
        return _mix(accent, (0, 0, 0), 0.88), _mix(accent, (1, 1, 1), 0.42), accent
    return _mix(accent, (1, 1, 1), 0.86), _mix(accent, (0, 0, 0), 0.28), accent


def _shield(cr, P):
    """Append the shield outline (mock half-width 56) through the point-mapper P."""
    cr.move_to(*P(-56, -58)); cr.line_to(*P(56, -58)); cr.line_to(*P(56, -16))
    cr.curve_to(*P(56, 30), *P(32, 58), *P(0, 72))
    cr.curve_to(*P(-32, 58), *P(-56, 30), *P(-56, -16))
    cr.close_path()


def arrow_flags(yaw: float, pitch: float, cue: str, dead: float = 6.0):
    """Which directional arrows to show for a demonstrated pose (None for the special cues)."""
    if cue in ("closer", "away", "centre"):
        return ()
    out = []
    if pitch > dead: out.append("up")
    if pitch < -dead: out.append("down")
    if yaw < -dead: out.append("left")
    if yaw > dead: out.append("right")
    return tuple(out)


def _seg_angle(seg) -> float:
    """Screen angle of a (yaw, pitch) coverage direction: +yaw → right, +pitch → up (−y)."""
    yaw, pitch = seg
    return math.atan2(-pitch, yaw)


def seg_half(segs, k: int) -> float:
    """Half-width (radians) of segment k's arc: neighbours never overlap (the diagonals sit at their
    true angle, which is close to the horizontal ones)."""
    a = _seg_angle(segs[k])
    gaps = [abs((_seg_angle(s) - a + math.pi) % (2 * math.pi) - math.pi) for i, s in enumerate(segs) if i != k]
    return min([0.30] + [g * 0.42 for g in gaps if g > 1e-3])


def ring_geometry(W: float, H: float):
    """(cx, cy, ring radius, head half-width) of the ring scan in a W×H area."""
    m = min(W, H)
    return W * 0.5, H * 0.56, m * RING_R, m * RING_HEAD


def _target_radius(ang: float, segs) -> float:
    """Degrees of turn that reach the ring in direction `ang`: each segment's own target size at
    its angle, interpolated between neighbours."""
    known = sorted((_seg_angle(s) % (2 * math.pi), math.hypot(*s)) for s in segs if math.hypot(*s) > 1)
    if not known:
        c, s = math.cos(ang) / MAX_YAW, math.sin(ang) / MAX_PITCH
        return 1.0 / math.hypot(c, s)
    ang %= 2 * math.pi
    ring = [(known[-1][0] - 2 * math.pi, known[-1][1])] + known + [(known[0][0] + 2 * math.pi, known[0][1])]
    for (a0, r0), (a1, r1) in zip(ring, ring[1:]):
        if a0 <= ang <= a1:
            return r0 if a1 - a0 < 1e-6 else r0 + (r1 - r0) * (ang - a0) / (a1 - a0)
    return known[0][1]


def ring_position(yaw: float, pitch: float, segs, gain: float = 1.0) -> tuple[float, float]:
    """Head pose → place in the ring, (x right, y up): (0, 0) for a level head, length 1 = docked at
    the segment. Every segment is reached at ITS target, 28° sideways and 12° up alike, so a
    comfortable turn covers the whole way; past it a little compressed travel remains. The scale
    varies smoothly with direction and never with which segment is active, so nothing can jump when
    the next one lights up."""
    deg = math.hypot(yaw, pitch)
    if deg < 1e-6:
        return 0.0, 0.0
    f = gain * deg / _target_radius(_seg_angle((yaw, pitch)), segs)
    # slightly front-loaded: the first degrees answer clearly, and the arrival is soft
    m = f * (1.35 - 0.35 * f) if f <= 1.0 else 1.0 + BEYOND * (1.0 - math.exp(-(f - 1.0) * 0.65 / BEYOND))
    return m * yaw / deg, m * pitch / deg


_OUTLINE = ((-56, -58), (0, -58), (56, -58), (56, -16), (50, 14), (32, 48), (0, 72), (-32, 48), (-50, 14), (-56, -16))


def dock_distance(ux: float, uy: float, R: float, head: float) -> float:
    """How far the shield slides along screen direction (ux, uy) until its edge meets the ring."""
    k, best = head / 56.0, R
    for mx, my in _OUTLINE:
        px, py = mx * k, my * k
        d = px * ux + py * uy
        best = min(best, -d + math.sqrt(max(0.0, d * d - px * px - py * py + R * R)))
    return best


def ring_offset(place, R: float, head: float) -> tuple[float, float]:
    """`ring_position` → pixels from the ring's centre (y down)."""
    m = math.hypot(*place)
    if m < 1e-6:
        return 0.0, 0.0
    ux, uy = place[0] / m, -place[1] / m
    d = dock_distance(ux, uy, R, head) * m
    return ux * d, uy * d


def _coverage_ring(cr, cx, cy, R, ring, accent, pulse, pops=None, state=None) -> None:
    """Face-ID-style segmented ring: a tick per direction, green once covered, the active one
    pulsing in the accent, the rest faint. Clean: no black halos (they smeared into the next
    segment's green) — covered/active segments get a soft same-colour glow instead. Covered
    directions are linked by a faint constellation so progress reads as a growing shape, and a
    thin arc pops outward the instant a segment is earned."""
    segs = ring.get("segs") or []
    done = ring.get("done") or []
    active = ring.get("active")
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    # constellation: faint green chords between covered directions (behind the head, very subtle)
    pts = [(cx + math.cos(_seg_angle(s)) * R * 0.8, cy + math.sin(_seg_angle(s)) * R * 0.8)
           for i, s in enumerate(segs) if i < len(done) and done[i]]
    if len(pts) >= 2:
        cr.set_source_rgba(*GREEN, 0.11); cr.set_line_width(1.6)
        cr.move_to(*pts[0])
        for p in pts[1:]:
            cr.line_to(*p)
        cr.close_path(); cr.stroke()
    for k, seg in enumerate(segs):
        ang = _seg_angle(seg)
        half = seg_half(segs, k)
        a0, a1 = ang - half, ang + half
        if k == active and state in ("arrived", "far", "lost_far"):
            # accepted: the track turns green at once and the hold fills it; too far: amber, with the arrow
            col, alpha, lw = (GREEN, 0.45, R * 0.055) if state == "arrived" else (AMBER, 0.95, R * 0.055)
        elif k == active:
            col, alpha, lw = accent, 0.55 + 0.45 * pulse, R * 0.055
        elif k < len(done) and done[k]:
            col, alpha, lw = GREEN, 0.95, R * 0.05
        else:
            col, alpha, lw = accent, 0.22, R * 0.04
        if k == active or (k < len(done) and done[k]):      # soft same-colour glow (no muddy black halo)
            cr.set_source_rgba(*col, 0.16); cr.set_line_width(lw + 5)
            cr.arc(cx, cy, R, a0 - 0.02, a1 + 0.02); cr.stroke()
        cr.set_source_rgba(*col, alpha); cr.set_line_width(lw)
        cr.arc(cx, cy, R, a0, a1); cr.stroke()
        if k < len(done) and done[k] and k != active:
            # non-colour cue: a solid node marks a COVERED direction, so "done vs to-do" reads as a
            # SHAPE difference (filled disc vs thin arc), not green-vs-accent alone — legible to a
            # colour-blind user and in greyscale.
            mx, my = cx + math.cos(ang) * R, cy + math.sin(ang) * R
            cr.set_source_rgba(*GREEN, 0.98)
            cr.arc(mx, my, max(2.4, lw * 0.95), 0, 2 * math.pi); cr.fill()
    # segment-complete pop: a thin arc bursts outward as the segment turns green (feels earned)
    for pi, age in (pops or ()):
        if 0 <= pi < len(segs) and 0.0 <= age < 0.5:
            ang = _seg_angle(segs[pi])
            cr.set_source_rgba(*GREEN, 0.55 * (1.0 - age / 0.5)); cr.set_line_width(3.0)
            cr.arc(cx, cy, R + age * 26.0, ang - seg_half(segs, pi), ang + seg_half(segs, pi)); cr.stroke()


def draw_head(cr, cx, cy, hw, ny, npi, colours, *, lean: float = 1.0, blink: float = 0.0, glance=(0.0, 0.0)) -> None:
    """The shield-headed coach at (cx, cy), half-width `hw`, turned by (ny, npi): 1 = the full pose."""
    panel, edge, glow = colours
    k = hw / 56.0 * lean                       # mock-units → device scale
    # A real 3-D rotation, not a squish: rotate each point about the vertical (yaw) and horizontal
    # (pitch) axes, then project with weak perspective. The head is two depth planes — the face
    # (eyes+mouth) sits in FRONT of the silhouette — so turning swings the near cheek toward the
    # camera (magnified) while the far side recedes, and the face/nose slides into the turn
    # (parallax). cos(a) gives the foreshorten and the perspective divide gives the keystone, both
    # for free, so nothing is applied twice.
    a = ny * 0.58                              # yaw angle, ~33° at the extent
    b = -npi * 0.44                            # pitch angle (pitch>0 = look up → head tips back)
    ca, sa = math.cos(a), math.sin(a)
    cb, sb = math.cos(b), math.sin(b)
    DEPTH = 205.0                              # weak-perspective camera distance (mock units)
    ZSIL, ZFACE = 0.0, 22.0                    # plane depths; face in front → parallax + lead

    def _proj(mx, my, z0):
        x1 = mx * ca + z0 * sa                 # rotate about Y (yaw)
        z1 = -mx * sa + z0 * ca
        y2 = my * cb + z1 * sb                 # rotate about X (pitch)
        z2 = -my * sb + z1 * cb
        f = (DEPTH - z0) / (DEPTH - z2)        # perspective divide, normalised so rest = 1
        return cx + k * x1 * f, cy + k * y2 * f, f

    def S(mx, my):                             # silhouette plane
        sxp, syp, _ = _proj(mx, my, ZSIL)
        return sxp, syp

    def F(mx, my):                             # face plane (in front → swings/leads more)
        sxp, syp, _ = _proj(mx, my, ZFACE)
        return sxp, syp

    # soft CONCENTRIC glow hugging the shield (depth) — replaces the fat offset stroke, which separated
    # from the fill once the head slid and read as a ghost/double outline.
    sg = cairo.RadialGradient(cx, cy, hw * 0.55, cx, cy, hw * 1.45)
    sg.add_color_stop_rgba(0.0, *glow, 0.16)
    sg.add_color_stop_rgba(1.0, *glow, 0.0)
    cr.set_source(sg); cr.arc(cx, cy, hw * 1.45, 0, 2 * math.pi); cr.fill()
    _shield(cr, S); cr.set_source_rgba(*panel, 1.0); cr.fill_preserve()
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_source_rgba(*edge, 1.0); cr.set_line_width(max(1.6, hw * 0.046)); cr.stroke()

    # face plane: eyes + mouth (no brows/nose — kept minimal, both on one plane). Each eye squashes
    # to an ellipse under the same projection as the face, so the far eye reads smaller as it turns.
    er = max(2.0, hw * 0.09)
    gx, gy = glance                            # the eyes glance toward the next target (friendly "look here")
    cr.set_source_rgba(*edge, 1.0)
    for ex in (-20.0, 20.0):
        ecx, ecy, f = _proj(ex + gx, -18.0 + gy, ZFACE)
        cr.save(); cr.translate(ecx, ecy)
        cr.scale(max(0.2, ca * f), max(0.05, cb * f) * (1.0 - 0.85 * blink))   # blink squashes the eye vertically
        cr.arc(0.0, 0.0, er, 0, 2 * math.pi); cr.fill(); cr.restore()
    cr.set_source_rgba(*edge, 1.0); cr.set_line_width(max(2.0, hw * 0.06)); cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.move_to(*F(-14.0, 14.0)); cr.curve_to(*F(-5.0, 20.0), *F(5.0, 20.0), *F(14.0, 14.0)); cr.stroke()


def draw(cr, W: int, H: int, *, yaw: float = 0.0, pitch: float = 0.0, cue: str = "centre",
         progress: float = 0.0, ok: bool = False, accent=(0.21, 0.52, 0.89),
         dark: bool = True, t: float = 0.0, ring=None, lean_scale: float | None = None,
         done_all: bool = False, pops=None, check_age: float | None = None,
         blink: float = 0.0, bob: float = 0.0, glance=(0.0, 0.0), reduce_motion: bool = False,
         state: str | None = None, gain: float = 1.0, zoom: float | None = None) -> None:
    """Render one coach frame into `cr` (sized W×H). All geometry is placed in device space via the
    two mappers below, so line widths stay crisp regardless of the pose scaling.

    When `ring` is given (the merged Face-ID scan), `yaw`/`pitch` are the user's LIVE head estimate
    (the shield mirrors their head) and the ring shows coverage: the user roams to fill it, with one
    arrow pointing at the next uncovered direction. Without `ring`, `yaw`/`pitch` are a demonstrated
    target and the classic hold-ring + cue arrows are drawn.

    `state` is the guide's verdict (`guide.PoseGuide`): "far"/"lost_far" turn the arrow round in
    amber, "aside" drops it, and the lost states dim the shield. `gain` scales the ring travel (lab).
    `zoom` is the head's size between the ring scan's (0) and the portrait's (1), for the transition."""
    far = state in ("far", "lost_far")
    lost = ring is not None and state in ("lost_far", "lost", "searching")   # a demonstrated pose stays bright
    panel, edge, glow = palette(accent, dark)
    if reduce_motion:                       # honour "reduce animations": freeze every time-driven motion
        blink = bob = 0.0
        pops = None
        check_age = None
    pulse = 0.5 if reduce_motion else 0.5 + 0.5 * math.sin(t * 3.0)
    throb = 1.0 if reduce_motion else 1.0 + 0.12 * (0.5 + 0.5 * math.sin(t * 3.9))

    # Lean (closer/away) = DEPTH: the head mirrors the user's real distance. lean_scale is the live
    # face-width ratio (1.0 = baseline), so leaning in grows the shield and leaning back shrinks it — the
    # user nears a dashed target size. Falls back to a gentle fixed resize when no live scale is given.
    if cue in ("closer", "away") and lean_scale is not None:
        lean = max(0.7, min(1.45, lean_scale))
    else:
        lean = 1.1 if cue == "closer" else (0.9 if cue == "away" else 1.0)
    # breathing idle: the head gently scales while waiting at the hub, so it feels alive (not frozen)
    breathe = 1.0 + 0.015 * math.sin(t * 2.2) if (not reduce_motion and cue == "centre" and ring is not None and not ok) else 1.0
    cx, cy, Rring, head = ring_geometry(W, H)   # low: the word label sits above, and the up arrow must clear it
    portrait = min(W, H) * PORTRAIT
    if ring is None:
        Rring = portrait * 1.62
    head += (portrait - head) * (float(ring is None) if zoom is None else zoom)
    hw = head * breathe                        # head half-width in device px

    if ring is not None:                       # slide and rotation share one mapping, so they agree
        ny, npi = ring_position(yaw, pitch, ring.get("segs") or [], gain)
        sx_off, sy_off = ring_offset((ny, npi), Rring, head)
    else:
        ny = max(-1.0, min(1.0, yaw / MAX_YAW))
        npi = max(-1.0, min(1.0, pitch / MAX_PITCH))
        sx_off = sy_off = 0.0
    def U(mx, my):                             # ui layer around the head (arrows/ring), no pose
        return cx + hw / 56.0 * mx, cy + hw / 56.0 * my

    # soft accent glow behind the head
    gr = cairo.RadialGradient(cx, cy, 0, cx, cy, hw * 1.9)
    gr.add_color_stop_rgba(0.0, *glow, 0.18 * (0.6 + 0.4 * pulse))
    gr.add_color_stop_rgba(1.0, *glow, 0.0)
    cr.set_source(gr); cr.arc(cx, cy, hw * 1.9, 0, 2 * math.pi); cr.fill()

    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    # Merged scan: the shield SLIDES to where the head points (its position IS the guidance), so a
    # diagonal becomes "slide the shield onto the glowing segment" — direct 2-D navigation instead of
    # juggling yaw and pitch against a single arrow. The ring/arrow stay fixed; only the head moves.
    if ring is not None:
        # merged Face-ID scan: the segmented coverage ring replaces the single hold-ring; the active
        # segment also carries a thin progress fill as the user holds that direction.
        _coverage_ring(cr, cx, cy, Rring, ring, accent, pulse, pops, state)
        active = ring.get("active")
        segs = ring.get("segs") or []
        if progress > 0 and not far and active is not None and 0 <= active < len(segs):
            ang, half = _seg_angle(segs[active]), seg_half(segs, active)
            cr.set_source_rgba(*GREEN, 0.95); cr.set_line_width(max(3.5, hw * 0.06))
            cr.arc(cx, cy, Rring, ang - half, ang - half + 2 * half * min(1.0, progress)); cr.stroke()
        elif progress > 0 and active is None:
            # the hub/centre and lean passes have no segment — fill the whole ring as the hold banks, so
            # the user sees it's working and holds still instead of wandering off looking for a cue.
            cr.set_source_rgba(*GREEN, 0.92); cr.set_line_width(max(3.5, hw * 0.06))
            cr.arc(cx, cy, Rring, -math.pi / 2, -math.pi / 2 + 2 * math.pi * min(1.0, progress)); cr.stroke()
        if ok and done_all:
            # the FULL green-ring flash is reserved for the genuine finish (so one pose done ≠ all done);
            # a single segment arriving is confirmed lightly by its own green + the pop above.
            cr.set_source_rgba(*GREEN, 0.98); cr.set_line_width(max(3.5, hw * 0.07))
            cr.arc(cx, cy, Rring, 0, 2 * math.pi); cr.stroke()
            cr.set_source_rgba(*GREEN, 0.14 + 0.18 * pulse); cr.set_line_width(max(6.0, hw * 0.13))
            cr.arc(cx, cy, Rring, 0, 2 * math.pi); cr.stroke()
    else:
        # classic demonstrated-pose hold ring (track + fill), grows/shrinks with lean to frame the head
        cr.set_source_rgba(*edge, 0.14); cr.set_line_width(max(3.0, hw * 0.06))
        cr.arc(cx, cy, Rring, 0, 2 * math.pi); cr.stroke()
        if ok:
            cr.set_source_rgba(*GREEN, 0.98); cr.set_line_width(max(3.5, hw * 0.07))
            cr.arc(cx, cy, Rring, 0, 2 * math.pi); cr.stroke()
            cr.set_source_rgba(*GREEN, 0.14 + 0.16 * pulse); cr.set_line_width(max(6.0, hw * 0.13))
            cr.arc(cx, cy, Rring, 0, 2 * math.pi); cr.stroke()
        elif progress > 0:
            cr.set_source_rgba(*glow, 0.95); cr.set_line_width(max(3.5, hw * 0.07))
            cr.arc(cx, cy, Rring, -math.pi / 2, -math.pi / 2 + 2 * math.pi * min(1.0, progress)); cr.stroke()

    if lost:
        cr.push_group()
    cr.save(); cr.translate(sx_off, sy_off + bob)   # the head slides to where it looks (ring mode) + a happy bob
    draw_head(cr, cx, cy, hw, ny, npi, (panel, edge, glow), lean=lean, blink=blink, glance=glance)
    cr.restore()
    if lost:                                   # where it was last seen, not a live reading
        cr.pop_group_to_source(); cr.paint_with_alpha(0.45)

    # directional arrows (filled triangles that throb), one per active component
    def _tri(mx, my, dirn):
        ax, ay = U(mx, my)
        s = max(7.0, hw * 0.21) * throb
        shp = {"up": [(0, -1), (1, 0.7), (-1, 0.7)], "down": [(0, 1), (1, -0.7), (-1, -0.7)],
               "left": [(-1, 0), (0.7, 1), (0.7, -1)], "right": [(1, 0), (-0.7, 1), (-0.7, -1)]}[dirn]
        cr.move_to(ax + shp[0][0] * s, ay + shp[0][1] * s)
        for px, py in shp[1:]:
            cr.line_to(ax + px * s, ay + py * s)
        cr.close_path()
        cr.set_source_rgba(*(AMBER if far else accent), 0.92); cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_width(max(2.0, hw * 0.05)); cr.fill_preserve(); cr.stroke()

    if not ok and ring is not None:
        # an arrow guiding the head to the next uncovered segment: OUTWARD ("look this way") while the
        # head is short of it, and reversed INWARD in amber ("ease back") when the head has overshot —
        # the missing come-back signal that let the user swing way past the target.
        active = ring.get("active"); segs = ring.get("segs") or []
        if active is not None and 0 <= active < len(segs) and state not in ("aside", "lost", "searching"):
            ang = _seg_angle(segs[active])
            r0 = Rring + hw * (0.42 if far else 0.2)   # OUTSIDE the ring, in the clear margin — no longer buried under the head
            reach = max(12.0, hw * 0.42) * throb
            inner = (cx + math.cos(ang) * r0, cy + math.sin(ang) * r0)
            outer = (cx + math.cos(ang) * (r0 + reach), cy + math.sin(ang) * (r0 + reach))
            (bx, by), (tx, ty) = (outer, inner) if far else (inner, outer)
            col = AMBER if far else accent          # amber come-back vs accent go
            hdir = math.atan2(ty - by, tx - bx)
            cr.set_source_rgba(*col, 0.96); cr.set_line_width(max(3.5, hw * 0.1))
            cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.move_to(bx, by); cr.line_to(tx, ty); cr.stroke()
            hd = hw * 0.3
            for side in (-1, 1):
                cr.move_to(tx, ty); cr.line_to(tx - math.cos(hdir + side * 0.5) * hd, ty - math.sin(hdir + side * 0.5) * hd)
            cr.stroke()
        elif cue in ("closer", "away"):        # lean tail (no segment): a dashed OVAL the head grows/shrinks to fill
            inward = cue == "closer"
            # a clean concentric dashed oval at the size to reach — the live head (sized to the real face)
            # grows to FILL it (lean in) or shrinks INTO it (lean back). An oval, not a shield outline, so
            # there's no flat top edge reading as a stray box. Size + the word carry the direction; it fades
            # as the head nears the target.
            goal = 1.22 if inward else 0.76
            rx, ry = hw * goal * 1.02, hw * goal * 1.2
            gap = min(1.0, abs(lean - goal) / 0.3) if lean_scale is not None else 1.0
            cr.set_dash([9, 8]); cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_source_rgba(*accent, 0.3 + 0.45 * gap); cr.set_line_width(max(2.0, hw * 0.035))
            cr.save(); cr.translate(cx, cy); cr.scale(rx, ry); cr.arc(0, 0, 1, 0, 2 * math.pi); cr.restore()
            cr.stroke(); cr.set_dash([])
    elif not ok:
        back = {"up": "down", "down": "up", "left": "right", "right": "left"}
        for d in arrow_flags(yaw, pitch, cue):
            _tri({"up": 0, "down": 0, "left": -106, "right": 106}[d],
                 {"up": -106, "down": 106, "left": 4, "right": 4}[d], back[d] if far else d)
        if cue in ("closer", "away"):          # lean: chevrons converging (in) or diverging (out)
            inward = cue == "closer"
            for sign in (-1, 1):
                bx = sign * (74 if inward else 96)
                tipx = bx + sign * (-16 if inward else 16)
                cr.set_source_rgba(*accent, 0.9); cr.set_line_width(max(3.0, hw * 0.09))
                cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
                cr.move_to(*U(bx, -14 + sign * 0)); cr.line_to(*U(tipx, 0)); cr.line_to(*U(bx, 14))
                cr.stroke()

    # confirm check, nudged into the ring's clear margin off the shoulder (rides with the slid head + bob)
    if ok:
        cr.save(); cr.translate(sx_off, sy_off + bob)
        bx, by = U(58, -58); br = max(10.0, hw * 0.30)
        cr.arc(bx, by, br, 0, 2 * math.pi); cr.set_source_rgba(*GREEN, 1.0); cr.fill()
        cr.set_source_rgba(1, 1, 1, 1.0); cr.set_line_width(max(2.4, br * 0.22))
        cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
        # draw-on: the tick strokes itself over ~0.25 s on the final done (check_age), static otherwise
        prog = min(1.0, max(0.0, check_age / 0.25)) if check_age is not None else 1.0
        p0 = (bx - br * 0.42, by); p1 = (bx - br * 0.08, by + br * 0.38); p2 = (bx + br * 0.5, by - br * 0.42)
        cr.move_to(*p0)
        if prog <= 0.5:
            f = prog / 0.5
            cr.line_to(p0[0] + (p1[0] - p0[0]) * f, p0[1] + (p1[1] - p0[1]) * f)
        else:
            cr.line_to(*p1); f = (prog - 0.5) / 0.5
            cr.line_to(p1[0] + (p2[0] - p1[0]) * f, p1[1] + (p2[1] - p1[1]) * f)
        cr.stroke()
        cr.restore()


import cairo  # noqa: E402  (kept at the foot so the module docstring leads; cairo is the only dep)
