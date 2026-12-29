#!/usr/bin/env python3
"""The shield treatments that were compared for the tick circle, as one picture (nothing in ward/ imports this).

    python3 tools/coach_shields.py /tmp/shields.png [OLD_COACH.py]

Columns: the shield as it was (when OLD_COACH.py is given), A "Line" (what ships), B "Solid", C "Double".
Rows: at rest, turned, finished; dark theme on the left, light on the right. Pure Cairo, no display.
"""
from __future__ import annotations

import importlib.util
import math
import os
import sys

import cairo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ward import coach  # noqa: E402

ACCENT = (0.21, 0.52, 0.89)
CELL = 250


def _face(cr, P, col, w, eyes="dot"):
    F = lambda x, y: P(x, y, coach.FACE_Z)[:2]   # noqa: E731
    cr.set_source_rgba(*col, 1); cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for ex in (-20, 20):
        if eyes == "dot":
            cr.new_path(); cr.arc(*F(ex, -16), w * 1.9, 0, 2 * math.pi); cr.fill()
        else:
            cr.move_to(*F(ex - 7, -12)); cr.curve_to(*F(ex - 3, -19), *F(ex + 3, -19), *F(ex + 7, -12)); cr.set_line_width(w * 1.3); cr.stroke()
    cr.move_to(*F(-15, 14)); cr.curve_to(*F(-6, 25), *F(6, 25), *F(15, 14)); cr.set_line_width(w * 1.5); cr.stroke()


def solid(cr, x, y, hw, ny, npi, colours, **_k):
    """B: a filled badge with the face cut out."""
    panel, edge, _glow = colours
    P, _a, _b = coach.projector(x, y, hw / 56, ny, npi)
    cr.new_path(); coach._shield(cr, lambda a, b: P(a, b)[:2]); cr.set_source_rgba(*edge, 1); cr.fill()
    _face(cr, P, panel, hw * coach.WEIGHT)


def double(cr, x, y, hw, ny, npi, colours, **_k):
    """C: a crest with a second, finer line inside and closed smiling eyes."""
    panel, edge, _glow = colours
    P, _a, _b = coach.projector(x, y, hw / 56, ny, npi)
    cr.new_path(); coach._shield(cr, lambda a, b: P(a, b)[:2])
    cr.set_source_rgba(*panel, 1); cr.fill_preserve(); cr.set_source_rgba(*edge, 1); cr.set_line_width(hw * coach.WEIGHT); cr.stroke()
    cr.new_path(); coach._shield(cr, lambda a, b: P(a * 0.84, b * 0.84)[:2])
    cr.set_source_rgba(*edge, 0.45); cr.set_line_width(hw * coach.WEIGHT * 0.5); cr.stroke()
    _face(cr, P, edge, hw * coach.WEIGHT, "arch")


def cell(cr, head, dark, row, old=None):
    if old is not None:
        kw = dict(accent=ACCENT, dark=dark, reduce_motion=True)
        segs = [[28, 0], [-28, 0], [0, 12], [0, -20], [20, 8], [-20, 8], [-20, -14], [20, -14]]
        if row == 1:
            kw.update(yaw=20, pitch=6, ring={"segs": segs, "done": [False, True, True, False, True, True, False, False], "active": 0}, state="short")
        elif row == 2:
            kw.update(ok=True, progress=1.0, done_all=True)
        old.draw(cr, CELL, CELL, **kw)
        return
    ring = coach.TickRing()
    lit = [0.0] * 90 if row == 0 else [1.0] * 90 if row == 2 else [1.0 if 45 <= i < 82 else 0.0 for i in range(90)]
    ring.step(1.0, lit, still=True)
    keep, coach.draw_head = coach.draw_head, head or coach.draw_head
    try:
        coach.draw_sweep(cr, CELL, CELL, ring=ring, accent=ACCENT, dark=dark, reduce_motion=True, cue="sweep" if row == 1 else "centre",
                         nose=(0.88, 0.45) if row == 1 else (0, 0), badge="ok" if row == 2 else "", mood="happy" if row == 2 else "calm", room=False)
    finally:
        coach.draw_head = keep


def main(out, old_path=""):
    old = None
    if old_path:
        spec = importlib.util.spec_from_file_location("old_coach", old_path)
        old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)
    cols = ([("Before", None, old)] if old else []) + [("A  Line", None, None), ("B  Solid", solid, None), ("C  Double", double, None)]
    n = len(cols)
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, 2 * n * CELL, 3 * CELL + 30)
    cr = cairo.Context(surf)
    for side, dark in enumerate((True, False)):
        bg, fg = ((0.133, 0.133, 0.149), (1, 1, 1)) if dark else ((0.98, 0.98, 0.984), (0, 0, 0))
        cr.set_source_rgb(*bg); cr.rectangle(side * n * CELL, 0, n * CELL, 3 * CELL + 30); cr.fill()
        for c, (name, head, o) in enumerate(cols):
            x = (side * n + c) * CELL
            cr.set_source_rgb(*fg); cr.set_font_size(15); cr.move_to(x + 12, 22); cr.show_text(name)
            for row in range(3):
                cr.save(); cr.translate(x, 30 + row * CELL); cell(cr, head, dark, row, o); cr.restore()
    surf.write_to_png(out)


if __name__ == "__main__":
    main(*sys.argv[1:])
