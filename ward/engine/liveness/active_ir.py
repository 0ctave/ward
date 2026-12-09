"""§7.4 Active-IR challenge — a RANDOM multi-frame emitter-modulation liveness test.

The single-shot shadow test (shadow.py) toggles the IR LEDs once and looks at the *spatial*
self-shadowing of one on/off pair. The active-IR challenge extends it in time: the emitter is
driven through a RANDOM on/off sequence over several frames and we check that the face's IR
brightness TRACKS the commanded pattern.

Why random: a digital replay (phone/screen/print held to the camera) cannot predict our sequence,
so its brightness cannot correlate with it; a real face lit by the LEDs brightens and dims in step.
This gives a hardware-rooted liveness PASS that a purely digital attack cannot forge — the second
strong voter the roadmap wants, so the 2-PASS rule no longer leans on cross-spectrum alone.

PASS  = brightness follows the pattern (strong positive correlation AND a real on−off gap).
FAIL  = brightness clearly ANTI-tracks the pattern (response, but inverted — adversarial).
ABSTAIN (never counts against the user) = too few/one-sided steps, a saturated face with no
headroom, or no measurable response at all (the common replay case — caught by cross-spectrum
and the anti-spoof CNN, not here). Opt-in and OFF by default; the thresholds are provisional
until measured on real hardware with `ward emitter toggle-bench`.
"""
from __future__ import annotations

import numpy as np

from ..detect import Box
from . import ABSTAIN, FAIL, PASS, Vote
from .shadow import SAT_FRAC, _clipped_frac

NAME = "active_ir"
MIN_STEPS = 4          # fewer frames than this cannot establish a correlation
MIN_PER_STATE = 2      # need ≥2 ON and ≥2 OFF frames for the means/correlation to mean anything
MIN_GAP = 12.0         # mean ON−OFF face brightness; below this the face is not responding (ABSTAIN)
PASS_CORR = 0.6        # Pearson(pattern, brightness) at/above → tracks the LEDs → live
FAIL_CORR = -0.3       # at/below → brightness inverts vs the pattern → adversarial


def face_level(gray: np.ndarray, box: Box) -> float | None:
    """Mean brightness inside the face box, or None if the box falls outside the frame."""
    y0, y1 = max(0, box.y), min(gray.shape[0], box.y + box.h)
    x0, x1 = max(0, box.x), min(gray.shape[1], box.x + box.w)
    roi = gray[y0:y1, x0:x1]
    return float(roi.mean()) if roi.size else None


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean(); b = b - b.mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b / denom) if denom > 1e-9 else 0.0


def verdict(pattern: list[bool], grays: list[np.ndarray | None], box: Box | None) -> Vote:
    """`pattern[i]` = emitter commanded ON for frame `grays[i]`. Correlate the commanded sequence
    with the measured face brightness."""
    if box is None or not grays or len(pattern) != len(grays):
        return ABSTAIN(NAME, "challenge unavailable")
    if len(pattern) < MIN_STEPS:
        return ABSTAIN(NAME, f"too few steps ({len(pattern)})")
    n_on, n_off = sum(bool(p) for p in pattern), sum(not p for p in pattern)
    if n_on < MIN_PER_STATE or n_off < MIN_PER_STATE:
        return ABSTAIN(NAME, "pattern not two-sided")
    levels = [face_level(g, box) if g is not None else None for g in grays]
    if any(v is None for v in levels):
        return ABSTAIN(NAME, "face left the frame mid-challenge")
    sat = max(_clipped_frac(g, box) for g in grays)
    if sat >= SAT_FRAC:
        return ABSTAIN(NAME, f"face saturated ({sat * 100:.0f}% clipped)")
    lv = np.array(levels, dtype=np.float64)
    pat = np.array([1.0 if p else 0.0 for p in pattern], dtype=np.float64)
    gap = float(lv[pat > 0].mean() - lv[pat == 0].mean())
    if abs(gap) < MIN_GAP:                            # no response either way — the common replay case
        return ABSTAIN(NAME, f"no IR response (gap {gap:.1f})", gap)
    corr = _pearson(pat, lv)
    if gap >= MIN_GAP and corr >= PASS_CORR:          # brightens with the LEDs and follows the sequence
        return PASS(NAME, f"tracks the LED pattern (r={corr:.2f}, gap {gap:.0f})", corr)
    if gap <= -MIN_GAP or corr <= FAIL_CORR:          # dims when the LEDs come ON, or inverts — anomalous
        return FAIL(NAME, f"brightness inverts vs the pattern (r={corr:.2f}, gap {gap:.0f})", corr)
    return ABSTAIN(NAME, f"inconclusive (r={corr:.2f})", corr)
