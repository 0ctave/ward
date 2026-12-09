"""The enrol *coach*: a shield-headed guide that demonstrates each pose for the user to copy.

Pure Cairo, no GTK — so it renders to a plain ImageSurface for PNG verification (GNOME 46
blocks D-Bus screenshots) and `appui.CoachView` is only a thin DrawingArea around `draw()`.

Design (see the design mock): the head is the ward shield (brand tie-in); it reads as a real
3-D turn via two depth planes — the **face** (eyes + mouth) shifts more than the **silhouette**
behind it — plus an asymmetric yaw pivot (the near edge is anchored, the far edge recedes) and a
pitch foreshorten. One throbbing arrow points the way, a ring fills while the pose is held, and a
green check confirms. Lean-in/out grow/shrink the head; the light pass shows a sun.

Everything here is DISPLAY space already (rule 5: `gui.to_display` applies the mirror sign exactly
once, upstream). `yaw < 0` = the user's left; `pitch > 0` = up. Colours derive from the libadwaita
accent + light/dark (`accent`, `dark`), so the coach follows the user's theme; green is reserved
for "held / done" status and never tracks the accent.
"""
from __future__ import annotations

import math

MAX_YAW, MAX_PITCH = 28.0, 24.0          # the SETUP_POSES extents; poses are clamped to these
GREEN = (0.18, 0.76, 0.42)               # status only (held / confirmed), never the accent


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
    if cue in ("closer", "away", "light", "centre"):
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


def _coverage_ring(cr, cx, cy, R, ring, accent, pulse, pops=None) -> None:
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
        a0, a1 = ang - 0.30, ang + 0.30
        if k == active:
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
    # segment-complete pop: a thin arc bursts outward as the segment turns green (feels earned)
    for pi, age in (pops or ()):
        if 0 <= pi < len(segs) and 0.0 <= age < 0.5:
            ang = _seg_angle(segs[pi])
            cr.set_source_rgba(*GREEN, 0.55 * (1.0 - age / 0.5)); cr.set_line_width(3.0)
            cr.arc(cx, cy, R + age * 26.0, ang - 0.30, ang + 0.30); cr.stroke()


def draw(cr, W: int, H: int, *, yaw: float = 0.0, pitch: float = 0.0, cue: str = "centre",
         progress: float = 0.0, ok: bool = False, accent=(0.21, 0.52, 0.89),
         dark: bool = True, t: float = 0.0, ring=None, lean_scale: float | None = None,
         done_all: bool = False, pops=None, check_age: float | None = None,
         blink: float = 0.0, bob: float = 0.0, glance=(0.0, 0.0)) -> None:
    """Render one coach frame into `cr` (sized W×H). All geometry is placed in device space via the
    two mappers below, so line widths stay crisp regardless of the pose scaling.

    When `ring` is given (the merged Face-ID scan), `yaw`/`pitch` are the user's LIVE head estimate
    (the shield mirrors their head) and the ring shows coverage: the user roams to fill it, with one
    arrow pointing at the next uncovered direction. Without `ring`, `yaw`/`pitch` are a demonstrated
    target and the classic hold-ring + cue arrows are drawn."""
    panel, edge, glow = palette(accent, dark)
    pulse = 0.5 + 0.5 * math.sin(t * 3.0)
    throb = 1.0 + 0.12 * (0.5 + 0.5 * math.sin(t * 3.9))

    # Lean (closer/away) = DEPTH: the head mirrors the user's real distance. lean_scale is the live
    # face-width ratio (1.0 = baseline), so leaning in grows the shield and leaning back shrinks it — the
    # user nears a dashed target size. Falls back to a gentle fixed resize when no live scale is given.
    if cue in ("closer", "away") and lean_scale is not None:
        lean = max(0.7, min(1.45, lean_scale))
    else:
        lean = 1.1 if cue == "closer" else (0.9 if cue == "away" else 1.0)
    # breathing idle: the head gently scales while waiting at the hub, so it feels alive (not frozen)
    breathe = 1.0 + 0.015 * math.sin(t * 2.2) if (cue == "centre" and ring is not None and not ok) else 1.0
    hw = min(W, H) * 0.19 * breathe            # head half-width in device px
    k = hw / 56.0 * lean                       # mock-units → device scale
    cx, cy = W * 0.5, H * 0.52                  # a touch low: leaves the top band for the word label

    ny = max(-1.0, min(1.0, yaw / MAX_YAW))
    npi = max(-1.0, min(1.0, pitch / MAX_PITCH))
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

    def U(mx, my):                             # ui layer around the head (arrows/ring), no pose
        return cx + hw / 56.0 * mx, cy + hw / 56.0 * my

    # soft accent glow behind the head
    gr = cairo.RadialGradient(cx, cy, 0, cx, cy, hw * 1.9)
    gr.add_color_stop_rgba(0.0, *glow, 0.18 * (0.6 + 0.4 * pulse))
    gr.add_color_stop_rgba(1.0, *glow, 0.0)
    cr.set_source(gr); cr.arc(cx, cy, hw * 1.9, 0, 2 * math.pi); cr.fill()

    Rring = hw * 1.62                              # the coverage ring is a FIXED frame — it no longer zooms with lean (that read as jarring); only the head grows/shrinks a little
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    # Merged scan: the shield SLIDES to where the head points (its position IS the guidance), so a
    # diagonal becomes "slide the shield onto the glowing segment" — direct 2-D navigation instead of
    # juggling yaw and pitch against a single arrow. The ring/arrow stay fixed; only the head moves.
    sx_off = ny * Rring * 0.52 if ring is not None else 0.0
    sy_off = -npi * Rring * 0.52 if ring is not None else 0.0
    if ring is not None:
        # merged Face-ID scan: the segmented coverage ring replaces the single hold-ring; the active
        # segment also carries a thin progress fill as the user holds that direction.
        _coverage_ring(cr, cx, cy, Rring, ring, accent, pulse, pops)
        active = ring.get("active")
        segs = ring.get("segs") or []
        if progress > 0 and active is not None and 0 <= active < len(segs):
            ang = _seg_angle(segs[active])
            cr.set_source_rgba(*GREEN, 0.95); cr.set_line_width(max(3.5, hw * 0.06))
            cr.arc(cx, cy, Rring, ang - 0.30, ang - 0.30 + 0.60 * min(1.0, progress)); cr.stroke()
        elif progress > 0:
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

    cr.save(); cr.translate(sx_off, sy_off + bob)   # the head slides to where it looks (ring mode) + a happy bob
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
    cr.restore()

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
        cr.set_source_rgba(*accent, 0.92); cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_width(max(2.0, hw * 0.05)); cr.fill_preserve(); cr.stroke()

    if not ok and ring is not None:
        # an arrow guiding the head to the next uncovered segment: OUTWARD ("look this way") while the
        # head is short of it, and reversed INWARD in amber ("ease back") when the head has overshot —
        # the missing come-back signal that let the user swing way past the target.
        active = ring.get("active"); segs = ring.get("segs") or []
        if active is not None and 0 <= active < len(segs):
            seg = segs[active]; ang = _seg_angle(seg)
            seg_r = math.hypot(seg[0], seg[1])
            proj = (yaw * seg[0] + pitch * seg[1]) / seg_r if seg_r > 1 else 0.0
            overshoot = seg_r > 1 and proj > seg_r + 8.0
            r0 = Rring + hw * 0.18          # OUTSIDE the ring, in the clear margin — no longer buried under the head
            reach = max(10.0, hw * 0.3) * throb
            inner = (cx + math.cos(ang) * r0, cy + math.sin(ang) * r0)
            outer = (cx + math.cos(ang) * (r0 + reach), cy + math.sin(ang) * (r0 + reach))
            (bx, by), (tx, ty) = (outer, inner) if overshoot else (inner, outer)
            col = (0.96, 0.66, 0.22) if overshoot else accent          # amber come-back vs accent go
            hdir = math.atan2(ty - by, tx - bx)
            cr.set_source_rgba(*col, 0.96); cr.set_line_width(max(3.0, hw * 0.08))
            cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.move_to(bx, by); cr.line_to(tx, ty); cr.stroke()
            hd = hw * 0.22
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
        elif cue == "light":                   # light tail: a small sun above the head
            lx, ly = U(0, -118); lr = hw * 0.26
            cr.set_source_rgba(*accent, 0.9); cr.set_line_width(max(3.0, hw * 0.08))
            cr.arc(lx, ly, lr, 0, 2 * math.pi); cr.stroke()
            for j in range(8):
                a = j * math.pi / 4 + t * 0.6
                cr.move_to(lx + math.cos(a) * lr * 1.5, ly + math.sin(a) * lr * 1.5)
                cr.line_to(lx + math.cos(a) * lr * 2.1, ly + math.sin(a) * lr * 2.1)
            cr.set_line_width(max(2.0, hw * 0.06)); cr.stroke()
    elif not ok:
        for d in arrow_flags(yaw, pitch, cue):
            _tri({"up": 0, "down": 0, "left": -106, "right": 106}[d],
                 {"up": -106, "down": 106, "left": 4, "right": 4}[d], d)
        if cue in ("closer", "away"):          # lean: chevrons converging (in) or diverging (out)
            inward = cue == "closer"
            for sign in (-1, 1):
                bx = sign * (74 if inward else 96)
                tipx = bx + sign * (-16 if inward else 16)
                cr.set_source_rgba(*accent, 0.9); cr.set_line_width(max(3.0, hw * 0.09))
                cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
                cr.move_to(*U(bx, -14 + sign * 0)); cr.line_to(*U(tipx, 0)); cr.line_to(*U(bx, 14))
                cr.stroke()
        elif cue == "light":                   # a small sun above the head
            lx, ly = U(0, -118); lr = hw * 0.26
            cr.set_source_rgba(*accent, 0.9); cr.set_line_width(max(3.0, hw * 0.08))
            cr.arc(lx, ly, lr, 0, 2 * math.pi); cr.stroke()
            for j in range(8):
                a = j * math.pi / 4 + t * 0.6
                cr.move_to(lx + math.cos(a) * lr * 1.5, ly + math.sin(a) * lr * 1.5)
                cr.line_to(lx + math.cos(a) * lr * 2.1, ly + math.sin(a) * lr * 2.1)
            cr.set_line_width(max(2.0, hw * 0.06)); cr.stroke()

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
