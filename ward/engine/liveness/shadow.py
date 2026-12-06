"""§7.3 Emitter-modulation shadow test (IR).

Toggle the IR LEDs between two frames; a real face near the LEDs shows a large and
UNEVEN brightness change (self-shadowing around nose and brows), a flat print changes
uniformly. Toggling reuses the UVC instruction linux-enable-ir-emitter discovered.

Status: the metric is implemented; the toggle hook is pluggable and OFF until
`ward emitter toggle-bench` proves the camera can switch in < 50 ms (DESIGN.md §15.1).
"""
from __future__ import annotations

import cv2
import numpy as np

from ..detect import Box
from . import ABSTAIN, FAIL, PASS, Vote

NAME = "shadow"
PASS_CV = 0.25
FAIL_CV = 0.10
MIN_DELTA = 12.0      # mean brightness change inside the face; a distant screen barely changes
SAT_LEVEL = 250       # a pixel at/above this is clipped (no headroom)
SAT_FRAC = 0.15       # this fraction of the face clipped → the toggle cannot reveal self-shadowing


def _clipped_frac(gray: np.ndarray, box: Box) -> float:
    y0, y1 = max(0, box.y), min(gray.shape[0], box.y + box.h)
    x0, x1 = max(0, box.x), min(gray.shape[1], box.x + box.w)
    roi = gray[y0:y1, x0:x1]
    return float((roi >= SAT_LEVEL).mean()) if roi.size else 0.0


def metric(off_gray: np.ndarray, on_gray: np.ndarray, box: Box) -> tuple[float, float]:
    """(mean delta, coefficient of variation of delta across a 4x4 grid of face regions)."""
    y0, y1 = max(0, box.y), min(off_gray.shape[0], box.y + box.h)
    x0, x1 = max(0, box.x), min(off_gray.shape[1], box.x + box.w)
    off = off_gray[y0:y1, x0:x1].astype(np.float32)
    on = on_gray[y0:y1, x0:x1].astype(np.float32)
    if off.size == 0 or off.shape != on.shape:
        return 0.0, 0.0
    delta = cv2.GaussianBlur(on - off, (0, 0), 3)
    cells = []
    for i in range(4):
        for j in range(4):
            c = delta[i * delta.shape[0] // 4:(i + 1) * delta.shape[0] // 4,
                      j * delta.shape[1] // 4:(j + 1) * delta.shape[1] // 4]
            cells.append(float(c.mean()))
    cells = np.array(cells)
    mean = float(np.mean(cells))
    cv_ = float(np.std(cells) / abs(mean)) if abs(mean) > 1e-3 else 0.0
    return mean, cv_


def vote(off_gray: np.ndarray | None, on_gray: np.ndarray | None, box: Box | None) -> Vote:
    if off_gray is None or on_gray is None or box is None:
        return ABSTAIN(NAME, "toggle unavailable")
    # A saturated (blown) IR face has no headroom for self-shadowing: clipped pixels read 255 in BOTH
    # toggle frames, so the delta goes uniform and a genuine over-exposed face looks exactly like a
    # flat spoof. We cannot tell real from spoof on a clipped face — ABSTAIN, never FAIL. (This was
    # false-rejecting over-exposed genuine faces as spoof:shadow; the attempt log showed blown IR
    # faces 30–53% clipped. The upstream fix is reducing IR exposure/emitter brightness.)
    # Tradeoff: this also suppresses a FAIL on a clipped FLAT spoof (a very bright screen that clips
    # the face region) — but a saturated real face is the common case and was being false-rejected as
    # a spoof, whereas a clipped flat spoof is still caught by cross-spectrum (IR/RGB mismatch) and the
    # anti-spoof CNN. Not false-rejecting a genuine over-exposed owner wins here.
    sat = max(_clipped_frac(off_gray, box), _clipped_frac(on_gray, box))
    if sat >= SAT_FRAC:
        return ABSTAIN(NAME, f"face saturated ({sat * 100:.0f}% clipped) — shadow signal unreliable")
    mean, cv_ = metric(off_gray, on_gray, box)
    if mean < MIN_DELTA:
        return ABSTAIN(NAME, f"delta too small ({mean:.1f})", cv_)
    if cv_ >= PASS_CV:
        return PASS(NAME, f"self-shadowing cv {cv_:.2f}", cv_)
    if cv_ <= FAIL_CV:
        return FAIL(NAME, f"uniform illumination cv {cv_:.2f}", cv_)
    return ABSTAIN(NAME, f"inconclusive cv {cv_:.2f}", cv_)
