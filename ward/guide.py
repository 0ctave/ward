"""What the enrolment window tells the user about their pose: one state, one word, one place to
put the shield — also while the face is out of sight.

`calibration.reach()` classifies a visible pose with the capture band itself. `PoseGuide` adds
time: a turn that goes past what the detector can follow loses the face, and that is the moment
the user most needs to hear "come back", so the last pose is held and judged instead of dropped.
No GTK, no Cairo. Everything is DISPLAY space (rule 5); no sign is applied here.
"""
from __future__ import annotations

import math

from .engine import calibration as cal

HOLD, TOO_FAR = "Good — hold…", "Too far — come back"
FAST = "A little slower"
LOST, SEARCHING = "Can’t see your face", "Looking for you"
FAR_STATES = ("far", "lost_far")
LOST_STATES = ("lost_far", "lost", "searching")


def word(state: str, instruction: str) -> str:
    """The one line of guidance for a state; `instruction` is the pose's own text ("Turn left")."""
    return {"arrived": HOLD, "far": TOO_FAR, "lost_far": TOO_FAR, "fast": FAST, "lost": LOST,
            "searching": SEARCHING}.get(state, instruction)


def _smooth(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


class PoseGuide:
    """Feed one snapshot per frame; `pose` is where to draw the shield, `state` what to say:

    short | arrived | far | aside   the face is seen (calibration.reach)
    lost_far                        lost while turning past the target: come back
    lost                            lost for any other reason
    fast                            the sweep only (engine/sweep.py, passed in as `reach`): slow down
    searching                       still gone after GIVE_UP_S: neutral, the shield eases home"""

    GRACE_S = 0.25          # a detector blink shorter than this changes nothing on screen
    GIVE_UP_S = 2.0
    HOME_S = 0.9            # the ease back to centre once given up
    RECOVER_S = 0.4         # the ease from the held pose to the live one when the face returns
    LEAVE_S = 0.2           # "hold" survives this long outside the band (jitter at its edge)

    def __init__(self, still: bool = False):
        self.still = still                       # reduce motion: hold in place, never drift
        self.reset()

    def reset(self) -> None:
        self.pose = (0.0, 0.0)
        self.state = "searching"
        self._key = None
        self._ever = False                       # has a pose been seen since the reset?
        self._hist: list[tuple[float, float, float]] = []
        self._seen_t = None                      # time of the last pose
        self._gap_t = None                       # no pose since
        self._lost_t = None                      # no face since
        self._back_t = self._arrived_t = None
        self._held = self._from = (0.0, 0.0)
        self._far = False

    def _heading_out(self, target) -> bool:
        """Was the head past the target, or still clearly turning towards it, when last seen?
        Resting short of it and then vanishing is just leaving."""
        r = math.hypot(*target)
        if r < 1.0 or not self._hist:
            return False
        along = [(t, (y * target[0] + p * target[1]) / (r * r)) for t, y, p in self._hist]
        (t0, a0), (t1, a1) = along[0], along[-1]
        speed = (a1 - a0) * r / (t1 - t0) if t1 - t0 > 0.05 else 0.0
        return (a1 >= 1.0 and speed > -20.0) or (a1 >= 0.25 and speed > 15.0)

    def update(self, now: float, key, pose, target, ok=None, reach: str | None = None,
               directional: bool = True, blocked: bool = False) -> str:
        """`key` identifies the pass (its index); `ok`/`reach` come from the capture loop when it
        sent them. `blocked` = a face is in view but unusable (too dark, too small)."""
        target = tuple(target) if target else (0.0, 0.0)
        if key != self._key:
            self._key, self._arrived_t, self._far = key, None, False
            if self._lost_t is not None and self.state != "searching":
                self._lost_t, self._held = now, self.pose   # a new pose is asked for: judge afresh
            if self.state not in LOST_STATES:
                self.state = "short"                    # a blink right now must not carry "hold" over
        if pose is not None:
            return self._seen(now, (float(pose[0]), float(pose[1])), target, ok, reach, directional)
        if self._gap_t is None:
            self._gap_t = now
            self._far = directional and self._heading_out(target)
        if not directional and ok:               # a lean pass counts on face width alone
            self.state, self._lost_t = "arrived", None
            return self.state
        if blocked and not self._far:            # the window has its own words for dark / small
            self.state, self._lost_t = "short", None
            return self.state
        if self._lost_t is None:
            self._lost_t, self._held = now, self.pose
        gone = now - self._lost_t
        if gone < self.GRACE_S and self.state not in LOST_STATES:
            return self.state
        if gone < self.GIVE_UP_S and self._ever and self.state != "searching":
            self.state = "lost_far" if self._far else "lost"
            return self.state
        self.state, self._far = "searching", False
        if not self.still:
            k = 1.0 - _smooth((gone - self.GIVE_UP_S) / self.HOME_S)
            self.pose = (self._held[0] * k, self._held[1] * k)
        return self.state

    def _seen(self, now, pose, target, ok, reach, directional) -> str:
        self._ever = True
        if self._seen_t is not None and now - self._seen_t >= self.GRACE_S:
            self._from, self._back_t, self._hist = self.pose, now, []
        self._seen_t, self._gap_t, self._lost_t = now, None, None
        self._hist = [h for h in self._hist if now - h[0] <= 0.3] + [(now, *pose)]
        shown = pose
        if self._back_t is not None and not self.still:
            k = _smooth((now - self._back_t) / self.RECOVER_S)
            shown = tuple(a + (b - a) * k for a, b in zip(self._from, pose))
            if k >= 1.0:
                self._back_t = None
        self.pose = shown
        if directional:
            state = reach or ("arrived" if ok else cal.reach(pose, target))
        else:
            state = "arrived" if ok else "short"
        if state == "arrived":
            self._arrived_t = now
        elif self._arrived_t is not None and now - self._arrived_t < self.LEAVE_S:
            state = "arrived"
        self.state = state
        return state
