"""Ring-coach concepts for tools/ring_lab.py. Experimental: nothing in ward/ imports this.

Every variant draws the same `look` (CoachView.look(): pose, ring, state, progress, theme) so one head
movement can be judged through each of them. `mem` is the variant's own memory between frames.
Pure Cairo, display space, no sign applied.
"""
from __future__ import annotations

import math

import cairo

from ward import coach
from ward.coach import AMBER, GREEN

FAR = ("far", "lost_far")
LOST = ("lost_far", "lost", "searching")
TICKS = 90


def _place(look):
    ring = look.get("ring") or {}
    return coach.ring_position(look["yaw"], look["pitch"], ring.get("segs") or [], look.get("gain", 1.0))


def _head(cr, look, x, y, hw, place, dim=0.45):
    lost = look.get("state") in LOST
    if lost:
        cr.push_group()
    coach.draw_head(cr, x, y, hw, *place, coach.palette(look["accent"], look["dark"]),
                    blink=0.0 if look["reduce_motion"] else look["blink"], glance=look["glance"])
    if lost:
        cr.pop_group_to_source(); cr.paint_with_alpha(dim)


def _arrow(cr, x, y, ang, length, col, width):
    """An arrow centred on (x, y) pointing along `ang`."""
    c, s = math.cos(ang), math.sin(ang)
    tx, ty = x + c * length / 2, y + s * length / 2
    cr.set_source_rgba(*col, 0.96); cr.set_line_width(width)
    cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.move_to(x - c * length / 2, y - s * length / 2); cr.line_to(tx, ty); cr.stroke()
    for side in (-0.6, 0.6):
        cr.move_to(tx, ty)
        cr.line_to(tx - math.cos(ang + side) * length * 0.5, ty - math.sin(ang + side) * length * 0.5)
    cr.stroke()


def _check(cr, x, y, r):
    cr.arc(x, y, r, 0, 2 * math.pi); cr.set_source_rgba(*GREEN, 1.0); cr.fill()
    cr.set_source_rgba(1, 1, 1, 1); cr.set_line_width(r * 0.24)
    cr.set_line_cap(cairo.LINE_CAP_ROUND); cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.move_to(x - r * 0.42, y); cr.line_to(x - r * 0.08, y + r * 0.38); cr.line_to(x + r * 0.5, y - r * 0.42)
    cr.stroke()


def slide(cr, W, H, look, mem) -> None:
    """The shipped coach."""
    coach.draw(cr, W, H, **look)


def _slice(cr, cx, cy, r0, r1, ang, half):
    cr.new_path()
    cr.arc(cx, cy, r1, ang - half, ang + half)
    cr.arc_negative(cx, cy, r0, ang + half, ang - half)
    cr.close_path()


def fill(cr, W, H, look, mem) -> None:
    """The shield stays put and turns; each direction is a gauge that fills outward with the turn."""
    cx, cy, R, _ = coach.ring_geometry(W, H)
    ring, state = look.get("ring") or {}, look.get("state")
    segs, done, active = ring.get("segs") or [], ring.get("done") or [], ring.get("active")
    r0, r1 = R * 0.70, R * 1.08
    place = _place(look)
    for k, seg in enumerate(segs):
        ang, half = coach._seg_angle(seg), coach.seg_half(segs, k)
        earned = k < len(done) and done[k]
        _slice(cr, cx, cy, r0, r1, ang, half)
        cr.set_source_rgba(*(GREEN if earned else look["accent"]), 0.85 if earned else (0.20 if k == active else 0.10))
        cr.fill()
        if k != active:
            continue
        along = max(0.0, place[0] * math.cos(ang) - place[1] * math.sin(ang))
        level = 1.0 if state == "arrived" else min(1.0, along)
        col = GREEN if state == "arrived" else AMBER if state in FAR else look["accent"]
        if level > 0.02:
            _slice(cr, cx, cy, r0, r0 + (r1 - r0) * level, ang, half)
            cr.set_source_rgba(*col, 0.4 if state in LOST else 0.95); cr.fill()
        _slice(cr, cx, cy, r0, r1, ang, half)
        cr.set_source_rgba(*col, 0.95); cr.set_line_width(2.0); cr.stroke()
        if state == "arrived":                      # the hold itself: a line running along the outer edge
            cr.set_source_rgba(*GREEN, 0.95); cr.set_line_width(5.0); cr.set_line_cap(cairo.LINE_CAP_ROUND)
            if look["progress"] > 0:
                cr.arc(cx, cy, r1 + 9, ang - half, ang - half + 2 * half * min(1.0, look["progress"])); cr.stroke()
        elif state in FAR:
            _arrow(cr, cx + math.cos(ang) * (r1 + 20), cy + math.sin(ang) * (r1 + 20), ang + math.pi, 20, AMBER, 5)
    if active is None and look["progress"] > 0:
        cr.set_source_rgba(*GREEN, 0.95); cr.set_line_width(5.0)
        cr.arc(cx, cy, r1 + 9, -math.pi / 2, -math.pi / 2 + 2 * math.pi * min(1.0, look["progress"])); cr.stroke()
    _head(cr, look, cx, cy, R * 0.42, place)
    if state == "arrived":
        _check(cr, cx + R * 0.42, cy - R * 0.42, max(9.0, R * 0.11))


def sweep_mark(mem, look, dt: float) -> float:
    """Light the ticks the nose is passing; returns the share of the circle covered. Counts between
    'far enough' and 'too far', like a pose does, but with no stop at any angle."""
    lit = mem.setdefault("lit", [0.0] * TICKS)
    real = (look.get("ring") or {}).get("ticks")
    if real:                                # the enrolment's own ticks (engine/sweep.py): only fade towards them
        for i in range(TICKS):
            step = dt / 0.18
            lit[i] += max(-step, min(step, (real[i] >= 1.0) - lit[i]))
        return sum(1 for v in real if v >= 1.0) / TICKS
    place = _place(look)
    m = math.hypot(*place)
    if m >= 0.6 and look.get("state") not in FAR + LOST:
        here = math.atan2(-place[1], place[0]) % (2 * math.pi) / (2 * math.pi) * TICKS
        for i in range(TICKS):
            d = abs(i - here); d = min(d, TICKS - d)
            if d <= 3.0:
                lit[i] = min(1.0, lit[i] + dt / 0.18)
    return sum(1 for v in lit if v >= 1.0) / TICKS


def sweep(cr, W, H, look, mem) -> None:
    """One continuous circle: fine ticks light as the nose passes. No stops, no target."""
    cx, cy, R, _ = coach.ring_geometry(W, H)
    state, lit = look.get("state"), mem.get("lit") or [0.0] * TICKS
    place = _place(look)
    m = math.hypot(*place)
    nose = math.atan2(-place[1], place[0]) if m > 0.05 else None
    if (look.get("ring") or {}).get("nose") is not None:
        nose = look["ring"]["nose"]
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for i, v in enumerate(lit):
        ang = 2 * math.pi * i / TICKS
        near = 0.0
        if nose is not None and state not in LOST:
            d = abs((ang - nose + math.pi) % (2 * math.pi) - math.pi)
            near = max(0.0, 1.0 - d / 0.42) * min(1.0, m)
        r1 = R * (1.0 + 0.10 * v + 0.13 * near)
        base = look["accent"]
        col = AMBER if near > 0.05 and state in FAR else coach._mix(base, GREEN, v)
        cr.set_source_rgba(*col, 0.25 + 0.7 * max(v, near)); cr.set_line_width(3.0)
        cr.move_to(cx + math.cos(ang) * R * 0.9, cy + math.sin(ang) * R * 0.9)
        cr.line_to(cx + math.cos(ang) * r1, cy + math.sin(ang) * r1); cr.stroke()
    _head(cr, look, cx, cy, R * 0.44, place)
    if state in FAR and nose is not None:
        _arrow(cr, cx + math.cos(nose) * (R * 1.36), cy + math.sin(nose) * (R * 1.36), nose + math.pi, 20, AMBER, 5)
    if mem.get("complete"):
        _check(cr, cx + R * 0.44, cy - R * 0.44, max(9.0, R * 0.12))


def magnet_step(mem, look, dt: float, size=(700, 393)) -> None:
    """Spring the shield: loosely after the head on the way, hard into the segment once accepted."""
    _, _, R, head = coach.ring_geometry(*size)
    ring, state = look.get("ring") or {}, look.get("state")
    segs, active = ring.get("segs") or [], ring.get("active")
    px, py = _place(look)
    goal, stiff, damp = (px * 0.62, py * 0.62), 90.0, 19.0
    if active is not None and 0 <= active < len(segs):
        ang = coach._seg_angle(segs[active])
        if state == "arrived":
            goal, stiff, damp = (math.cos(ang), -math.sin(ang)), 260.0, 17.0       # pulled in, a small settle
        elif state in FAR:
            goal = (math.cos(ang) * 1.22, -math.sin(ang) * 1.22)                   # torn off the far side
    if state == "lost":
        goal = mem.get("pos", goal)
    x, y = mem.get("pos", (0.0, 0.0)); vx, vy = mem.get("vel", (0.0, 0.0))
    if look["reduce_motion"]:
        mem["pos"], mem["vel"] = goal, (0.0, 0.0)
        return
    for _ in range(4):
        h = min(dt, 0.05) / 4
        vx += (stiff * (goal[0] - x) - damp * vx) * h; vy += (stiff * (goal[1] - y) - damp * vy) * h
        x += vx * h; y += vy * h
    mem["pos"], mem["vel"] = (x, y), (vx, vy)


def magnet(cr, W, H, look, mem) -> None:
    """The segment is a dock: it opens as the shield nears, pulls it in and clasps it."""
    cx, cy, R, head = coach.ring_geometry(W, H)
    ring, state = look.get("ring") or {}, look.get("state")
    segs, done, active = ring.get("segs") or [], ring.get("done") or [], ring.get("active")
    pos = mem.get("pos", (0.0, 0.0))
    ox, oy = coach.ring_offset(pos, R, head)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for k, seg in enumerate(segs):
        ang = coach._seg_angle(seg)
        x, y = cx + math.cos(ang) * R, cy + math.sin(ang) * R
        if k != active:
            earned = k < len(done) and done[k]
            cr.set_source_rgba(*(GREEN if earned else look["accent"]), 0.95 if earned else 0.28)
            cr.arc(x, y, 6.0 if earned else 4.0, 0, 2 * math.pi); cr.fill()
            continue
        locked, far = state == "arrived", state in FAR
        col = GREEN if locked else AMBER if far else look["accent"]
        near = max(0.0, min(1.0, pos[0] * math.cos(ang) - pos[1] * math.sin(ang)))
        if not locked and not far and state not in LOST:                          # the pull: field lines to the dock
            for j in range(1, 5):
                f = j / 5
                cr.set_source_rgba(*col, (0.15 + 0.6 * near) * f)
                cr.arc(cx + ox + (x - cx - ox) * f, cy + oy + (y - cy - oy) * f, 2.4, 0, 2 * math.pi); cr.fill()
        half = coach.seg_half(segs, k) + (0.22 if locked else 0.0)                                    # clasped: the arms reach round
        cr.set_source_rgba(*col, 0.18); cr.set_line_width(18.0 if locked else 12.0)
        cr.arc(cx, cy, R, ang - half, ang + half); cr.stroke()
        cr.set_source_rgba(*col, 0.95); cr.set_line_width(8.0 if locked else 6.0)
        cr.arc(cx, cy, R, ang - half, ang + half); cr.stroke()
        if locked and look["progress"] > 0:
            cr.set_line_width(4.0)
            cr.arc(cx, cy, R + 12, ang - half, ang - half + 2 * half * min(1.0, look["progress"])); cr.stroke()
        if far:
            _arrow(cr, cx + math.cos(ang) * (R + 34), cy + math.sin(ang) * (R + 34), ang + math.pi, 20, AMBER, 5)
    if active is None and look["progress"] > 0:
        cr.set_source_rgba(*GREEN, 0.95); cr.set_line_width(5.0)
        cr.arc(cx, cy, R, -math.pi / 2, -math.pi / 2 + 2 * math.pi * min(1.0, look["progress"])); cr.stroke()
    _head(cr, look, cx + ox, cy + oy, head, _place(look))
    if state == "arrived":
        _check(cr, cx + ox + head, cy + oy - head, max(9.0, head * 0.28))


VARIANTS = [("Slide", slide), ("Fill", fill), ("Sweep", sweep), ("Magnet", magnet)]
