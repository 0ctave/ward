"""People doing the continuous sweep, for tests/test_sweep.py. Run it directly for the table:

    python3 tests/sweep_world.py          # every scenario: time, laps, samples per direction, held-out frames
"""
from __future__ import annotations

import math
import os
import sys
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))

import enroll_harness as H  # noqa: E402
from ward.engine import calibration as cal, sweep  # noqa: E402


class Mover(H.World):
    """Presses Start at 4 s, looks at the camera, circles at `lap_s` per turn (negative = the other
    way), points at the gaps the window shows once it does, leans when told to, then presses Finish.

    reach        how far out the head goes, 1 = at the targets, in what the head really does
    jitter       standard deviation of the estimator's error in degrees (±4 is about two of them)
    points       the pose comes from the detector's five points, as on a real machine with YuNet; dlib's
                 landmarks leave the face past 36 degrees sideways. False = the older estimator (HOG, CNN)
    low_camera   the pitch reading stops at about +12 and falls back while the head goes on up (older estimator)
    """
    ENTER_AT = 4.0

    def __init__(self, lap_s=12.0, start=0.0, reach=1.05, jitter=2.0, up=12.0, low_camera=False, job_s=0.35, seed=5, points=None, **k):
        super().__init__(**k)
        self.points = not low_camera if points is None else points
        self.lap_s, self.start, self.out, self.jitter, self.up = lap_s, start, reach, jitter, up
        self.low_camera, self.job_s = low_camera, job_s
        self.noise = np.random.default_rng(seed)
        self._n = (None, 0.0, 0.0)
        self.keys_at = {self.ENTER_AT: ["enter"]}
        self.keys_after_done = {2.0: ["enter"]}
        self.phase = 0.0                        # radians round, by integration
        self.t_prev = None; self.move2_t = None; self.lean_t = None
        self.head = (0.0, 0.0)                  # what the head really does, degrees
        self.log = {}                           # … at every moment, to check enrolled frames against

    # what the user does with what the window shows
    def saw(self, snap, t):
        super().saw(snap, t)
        if snap.get("move") == 2 and self.move2_t is None:
            self.move2_t = t
        cue = snap.get("cue")
        if cue in ("closer", "away") and (self.lean_t is None or self.lean_t[0] != cue):
            self.lean_t = (cue, t)

    def angle(self, t):
        """The screen angle the head points at while circling."""
        dt = 0.0 if self.t_prev is None else t - self.t_prev
        self.t_prev = t
        gaps = self.snap.get("gaps") or []
        speed = 2 * math.pi / self.lap_s
        if gaps:                                # go to the gap shown, no faster than before
            d = (gaps[0] - self.phase - self.start + math.pi) % (2 * math.pi) - math.pi
            self.phase += max(-abs(speed) * dt, min(abs(speed) * dt, d))
        else:
            self.phase += speed * dt
        return self.start + self.phase

    def really(self, t):
        if self.snap.get("move") != 2 or self.move2_t is None:
            self.t_prev = t
            return (0.0, 0.0)
        k = min(1.0, (t - self.move2_t) / 0.8) * self.out
        a = self.angle(t)
        x, y = math.cos(a) * k, -math.sin(a) * k
        return (x * 28.0, y * (self.up if y > 0 else 20.0))

    def pose(self, t):
        if self._n[0] == t:
            return self._n[1:]
        yaw, pitch = self.head = self.log[t] = self.really(t)
        if self.low_camera and pitch > 12.0:
            pitch = 12.0 - 1.4 * (pitch - 12.0)
        self._n = (t, yaw + self.noise.normal(scale=self.jitter), pitch + self.noise.normal(scale=self.jitter))
        return self._n[1:]

    def slipped(self, pose):
        return abs(self.head[0]) > 36

    def span(self, t):
        # a low camera sees a resting head already tipped back by 18 degrees
        rest = 18.0 if self.low_camera else 0.0
        return math.cos(math.radians(rest + self.head[1])) / math.cos(math.radians(rest)) * (1 + self.noise.normal(scale=0.008))

    def width(self, t):
        if self.lean_t is None:
            return self.face_w
        k = min(1.0, (t - self.lean_t[1]) / 0.8)
        return round(self.face_w * (1 + (0.25 if self.lean_t[0] == "closer" else -0.18) * k))


class Still(Mover):
    """A level head that never moves."""
    def really(self, t):
        return (0.0, 0.0)


class Sideways(Mover):
    """Only turns left and right."""
    def really(self, t):
        return (super().really(t)[0], 0.0)


class Wide(Mover):
    """Turns to 48 degrees at the sides; the detector loses the face past 45."""
    def really(self, t):
        yaw, pitch = super().really(t)
        return (yaw * 48 / 28 if self.snap.get("lap") == 1 and self.move2_t is not None and t - self.move2_t < 15 else yaw, pitch)

    def face(self, t):
        self.pose(t)
        return abs(self.head[0]) < 45


class Blinks(Mover):
    """The detector drops one frame in twelve."""
    def face(self, t):
        return int(t * H.FPS) % 12 != 0


class NoUp(Mover):
    """Cannot (or does not) look up; everything else is fine."""
    def really(self, t):
        yaw, pitch = super().really(t)
        return yaw, min(pitch, 3.0)


def truth(world, facts, cue):
    """What the head really did in each frame enrolled as `cue`."""
    return [world.log[r[6] - world.t0] for rows in facts["caps"].get(cue, {}).values() for r in rows]


def run(world, **k):
    """(result, snapshots, store, facts)."""
    rows = {}
    real = cal.build_from_captures

    def spy(st, caps, poses, *a, **kw):
        rows.setdefault("caps", {poses[i][1]: {sp: list(r) for sp, r in by.items()} for i, by in caps.items()})
        out = real(st, caps, poses, *a, **kw)
        rows.setdefault("held", {sp: len(v) for sp, v in out[1].items()})
        return out
    from unittest import mock
    condition = k.pop("condition", "")
    k.setdefault("max_s", 300.0)
    with mock.patch.object(cal, "build_from_captures", spy):
        res, snaps, st = H.run_setup(world, poses=cal.CONDITION_POSES if condition else cal.RING_POSES, style="sweep",
                                     condition=condition, **k)
    seconds = None if world.t_done is None else world.t_done - world.ENTER_AT
    return res, snaps, st, dict(rows, seconds=seconds)


SCENES = {
    "12 s a turn": lambda: Mover(),
    "12 s, anticlockwise from the top": lambda: Mover(lap_s=-12.0, start=-math.pi / 2),
    "8 s a turn": lambda: Mover(lap_s=8.0),
    "6 s a turn": lambda: Mover(lap_s=6.0),
    "3 s a turn (too fast)": lambda: Mover(lap_s=3.0),
    "20 s a turn": lambda: Mover(lap_s=20.0),
    "8 s, slow worker (0.7 s)": lambda: Mover(lap_s=8.0, job_s=0.7),
    "12 s, slow worker (0.7 s)": lambda: Mover(job_s=0.7),
    "12 s, fast worker (0.2 s)": lambda: Mover(job_s=0.2),
    "jitter ±6": lambda: Mover(jitter=3.0),
    "barely turns (0.7 of the way)": lambda: Mover(reach=0.75),
    "low camera, looks 20 up": lambda: Mover(up=20.0, low_camera=True),
    "camera that cannot see up": lambda: _with(Mover(points=False), pitch_ratio=0.27),
    "older estimator, 12 s": lambda: Mover(points=False),
    "turns too wide at first": lambda: Wide(),
    "detector blinks": lambda: Blinks(),
    "never looks up": lambda: NoUp(),
    "only side to side": lambda: Sideways(lap_s=8.0),
    "level, never moves": lambda: Still(),
}


def _with(w, **k):
    for a, v in k.items():
        setattr(w, a, v)
    return w


def main() -> None:
    print(f"{'':36}{'result':>9}{'time':>6}{'models':>7} {'per direction, lap 1 + 2: ' + ' '.join(['e', 'ne', 'n', 'nw', 'w', 'sw', 's', 'se']):58}{'held':>9}  fast  'up' was really, missed")
    for name, make in SCENES.items():
        for spectra in ((("ir",), ("ir", "rgb")) if name == "12 s a turn" else (("ir",),)):
            w = make()
            res, snaps, _st, f = run(w, cap_spectra=spectra)
            done = snaps[-1]
            caps = f.get("caps", {})
            per = " ".join("%d+%d" % (Counter(r[5] for r in caps.get(p[1], {}).get("ir", []))[1], Counter(r[5] for r in caps.get(p[1], {}).get("ir", []))[2])
                           for p in cal.RING_POSES[1:9])
            ups = [p[1] for c in sweep.UP_CUES for p in truth(w, f, c)] if caps else []
            runs = [s for s in snaps if s.get("move") == 2]
            fast = sum(s["state"] == "fast" for s in runs) / max(1, len(runs))
            print(f"{name + (' · two cameras' if len(spectra) > 1 else ''):36}{'saved' if done.get('ok') else 'NOTHING':>9}{f['seconds'] or -1:6.0f}{done.get('models', 0):7} "
                  f"{per:58}{'/'.join(str(v) for v in f.get('held', {}).values()):>9}{100 * fast:5.0f}%  {'%.0f..%.0f' % (min(ups), max(ups)) if ups else '-':>6}  {', '.join(done.get('missed', []))}")


if __name__ == "__main__":
    main()
