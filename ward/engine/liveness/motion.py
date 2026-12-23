"""§7.4 Non-rigid motion: a real head moves like a 3D object, a photo/screen moves like a plane.

Between the first and last good frames of the window we track many points inside the
face (Shi-Tomasi corners + Lucas-Kanade optical flow), fit ONE global homography by
least squares, and look at the reprojection error. A plane is explained almost exactly;
a face is not (nose vs ears parallax, mouth/jaw deformation).

Reliability hardening without weakening the geometry test:
  * dim/low-contrast pairs get ONE shared affine contrast stretch (same gain/offset for both
    frames — no per-frame CLAHE that could invent non-rigid texture, and no local spatial
    transform), so dim IR frames stop returning <25 corners;
  * the corner mask comes from the FIRST face box (where points are detected), not the
    last box after the head moved;
  * a generous forward-backward consistency check removes scattered/lost tracks (the
    rms>moved failures). It can only drop bad flow, never add non-rigid residual;
  * if the full first→last baseline is still incoherent, the window is split in half: any
    planar FAIL wins, and a fallback PASS requires BOTH halves to PASS. All geometric
    thresholds (MIN_DISPLACEMENT_F / FAIL_MIN_DISPLACEMENT_F / PASS_RMS_F / FAIL_RMS_F)
    are unchanged and the homography stays plain least squares (no RANSAC).
"""
from __future__ import annotations

import cv2
import numpy as np

from ..detect import Box
from . import ABSTAIN, FAIL, PASS, Result, Vote

NAME = "motion"
# Thresholds are FRACTIONS OF THE FACE WIDTH so they hold at any camera resolution (the
# reference values were tuned on a ~140 px face in a 640×360 IR frame: 1.5 / 6 / 0.8 / 0.3 px).
MIN_DISPLACEMENT_F = 0.011      # below this the user simply didn't move → abstain
FAIL_MIN_DISPLACEMENT_F = 0.043 # a FAIL needs real motion: a small shift of a live head has sub-pixel parallax and fits a plane too (seen 2026-09-07: false spoof at 2.5 px)
PASS_RMS_F = 0.0057             # homography residual ≥ this × face width → non-rigid → PASS
FAIL_RMS_F = 0.0021             # ≤ this → moved like a plane → FAIL
INCOHERENT_RMS_F = 0.05         # a residual this large AND bigger than the displacement is a failed
                                # fit (flow scattered on a lost/blown face), not real motion → abstain.
                                # A genuine small non-rigid move has a few-px residual and still PASSes.
MIN_POINTS = 25
FB_MAX_PX = 2.0                 # generous forward-backward filter: drops lost flow, keeps real deformation
FB_MAX_F = 0.03
# REF_FACE_PX = 140.0             # documentation only: the face width the fractions were tuned on


def _stretch_pair(g0: np.ndarray, g1: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """One shared affine contrast stretch for a dim/low-contrast pair.

    The SAME gain/offset is applied to both frames, so planar geometry and relative
    brightness are preserved exactly (LK brightness constancy); nothing local is
    enhanced that could look like non-rigid deformation.
    """
    if g0.size == 0 or g1.size == 0:
        return g0, g1
    lo = min(float(np.percentile(g0, 1)), float(np.percentile(g1, 1)))
    hi = max(float(np.percentile(g0, 99)), float(np.percentile(g1, 99)))
    contrast = hi - lo
    mean_hi = max(float(g0.mean()), float(g1.mean()))
    if (mean_hi >= 60.0 and contrast >= 80.0) or contrast < 1.0:
        return g0, g1
    scale = 255.0 / contrast
    def stretch(g: np.ndarray) -> np.ndarray:
        return np.clip((g.astype(np.float32) - lo) * scale, 0, 255).astype(np.uint8)
    return stretch(g0), stretch(g1)


def _track(g0: np.ndarray, g1: np.ndarray, box: Box):
    mask = np.zeros_like(g0)
    # inner face region: skip the box border where background leaks in
    mx, my = int(box.w * 0.12), int(box.h * 0.12)
    mask[max(0, box.y + my):box.y + box.h - my, max(0, box.x + mx):box.x + box.w - mx] = 255
    p0 = cv2.goodFeaturesToTrack(g0, maxCorners=200, qualityLevel=0.01, minDistance=4, mask=mask)
    if p0 is None or len(p0) < MIN_POINTS:
        return None, None
    p1, st, _ = cv2.calcOpticalFlowPyrLK(g0, g1, p0, None, winSize=(15, 15), maxLevel=3)
    if p1 is None or st is None:
        return None, None
    p0b, stb, _ = cv2.calcOpticalFlowPyrLK(g1, g0, p1, None, winSize=(15, 15), maxLevel=3)
    if p0b is None or stb is None:
        return None, None
    ok = (st.reshape(-1) == 1) & (stb.reshape(-1) == 1)
    if not ok.any():
        return None, None
    p0f = p0.reshape(-1, 2)
    p1f = p1.reshape(-1, 2)
    p0b = p0b.reshape(-1, 2)
    idx = np.flatnonzero(ok)
    fb = np.linalg.norm(p0f[idx] - p0b[idx], axis=1)
    idx = idx[fb <= max(FB_MAX_PX, FB_MAX_F * float(max(box.w, 1)))]
    if len(idx) < MIN_POINTS:
        return None, None
    return p0f[idx], p1f[idx]


def vote(first_gray: np.ndarray, last_gray: np.ndarray, box: Box,
         first_box: Box | None = None) -> Vote:
    fw = float(max(box.w, 1))
    g0, g1 = _stretch_pair(first_gray, last_gray)
    p0, p1 = _track(g0, g1, first_box or box)
    if p0 is None or len(p0) < MIN_POINTS:
        return ABSTAIN(NAME, "too few trackable points")
    min_disp, fail_min, pass_rms, fail_rms = (MIN_DISPLACEMENT_F * fw, FAIL_MIN_DISPLACEMENT_F * fw,
                                             PASS_RMS_F * fw, FAIL_RMS_F * fw)
    disp = float(np.mean(np.linalg.norm(p1 - p0, axis=1)))
    if disp < min_disp:
        return ABSTAIN(NAME, f"still ({disp:.1f}px)", disp)
    H, _ = cv2.findHomography(p0, p1, method=0)   # plain least squares on purpose (no RANSAC)
    if H is None:
        return ABSTAIN(NAME, "no homography")
    proj = cv2.perspectiveTransform(p0.reshape(-1, 1, 2), H).reshape(-1, 2)
    rms = float(np.sqrt(np.mean(np.sum((proj - p1) ** 2, axis=1))))
    if rms >= pass_rms:
        # A real head's non-rigid residual is always SMALLER than its total displacement: the
        # homography explains the bulk motion, the residual is the parallax/deformation remainder.
        # When the residual EXCEEDS the displacement AND is large in absolute terms the fit has
        # failed — optical flow scattered on a lost/blown face (the log showed rms 427px vs moved
        # 54px). The absolute floor keeps a genuine small non-rigid move (a few-px residual that can
        # sit just above a few-px displacement) a PASS rather than a false abstain.
        if rms > disp and rms > INCOHERENT_RMS_F * fw:
            return ABSTAIN(NAME, f"incoherent tracking (rms {rms:.0f}px > moved {disp:.0f}px) — not motion", rms)
        return PASS(NAME, f"non-rigid (rms {rms:.2f}px, moved {disp:.1f}px)", rms)
    if disp < fail_min:
        return ABSTAIN(NAME, f"small motion ({disp:.1f}px): cannot tell a plane from a head", rms)
    if rms <= fail_rms:
        return FAIL(NAME, f"planar motion (rms {rms:.2f}px, moved {disp:.1f}px)", rms)
    return ABSTAIN(NAME, f"inconclusive (rms {rms:.2f}px)", rms)


def _tracking_failure(v: Vote) -> bool:
    r = v.reason.lower()
    return v.result == Result.ABSTAIN and ("trackable points" in r or "incoherent" in r)


def vote_seq(samples: list[tuple[np.ndarray, Box]]) -> Vote:
    """Pick a reliable baseline from the window's face frames.

    The full first→last comparison is tried first. Only when it ABSTAINs for a tracking
    failure (not after a PASS or a planar FAIL) are the two halves tried. A FAIL from any
    tried pair wins; a fallback PASS requires BOTH halves to PASS; thresholds are unchanged.
    """
    n = len(samples)
    if n < 2:
        return ABSTAIN(NAME, "single frame")

    def one(i: int, j: int) -> Vote:
        g0, b0 = samples[i]
        g1, b1 = samples[j]
        return vote(g0, g1, b1, first_box=b0)

    full = one(0, n - 1)
    if not _tracking_failure(full):
        return full
    mid = n // 2
    if mid <= 0 or mid >= n - 1:
        return full
    halves = [one(0, mid), one(mid, n - 1)]
    for h in halves:
        if h.result == Result.FAIL:
            return h
    if all(h.result == Result.PASS for h in halves):
        return max(halves, key=lambda h: h.metric or 0.0)
    return full
