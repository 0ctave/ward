"""The continuous enrolment sweep (`ward enroll --style sweep`): turn the head slowly in a circle,
no stops. This module decides where in the circle the head is, which frames may enrol a direction,
and which ticks of the ring are honestly green. No GTK, no camera, no clock of its own; the capture
loop (`gui.guided_setup`) feeds it one pose per frame and tells it what the embedder returned.

RING SPACE. Everything here is DISPLAY space (rule 5; no sign is applied). A pose becomes a point
(x, y) by dividing each axis by the size of its target in `calibration.RING_POSES`: 28 degrees
sideways, 12 up, 20 down. In that space the eight targets sit about 45 degrees apart on the unit
circle, so a head moving round in a circle passes them evenly, and its distance from the middle
says how much of the way to a target it has turned ("reach"). Screen angles are 0 at screen right and
grow clockwise; tick i sits at i / TICKS of the way round.

A LEVEL HEAD IS NOT "UP". A frame counts only from MIN_REACH of the way to its direction's target, on
each axis by itself and for three frames in a row: 7.2 degrees up, 6 for the diagonals, against an
estimator jitter of about 4.

UP HAS NO ANGLE TO HIT. On the one head recorded so far a comfortable look up reads 9 to 15 degrees
with the detector's points (`pose.from_detector`), so passing 12 up is never "too far". Only without
those points (`span0` given: HOG or CNN detector) can the pitch fall back while the head keeps rising
(calibration.UP_SATURATION_RATIO); there, once a real up reading was seen, a reading that falls back
still counts as up while the eye-to-mouth distance stays short (`pose.face_span`).

TWO LAPS. The first lap's frames build the models, the second lap's are held out, so the gate is
measured on frames taken seconds after the model's (review A2). `split_laps` enforces the delay."""
from __future__ import annotations

import math
from collections import defaultdict

from . import calibration as cal

TICKS = 90
YAW_DEG, UP_DEG, DOWN_DEG = 28.0, 12.0, 20.0      # RING_POSES' axis targets
MIN_REACH, MIN_REACH_COARSE = 0.6, 0.7            # the 5-point pose (no dlib) is noisier
YAW_MAX, DOWN_MAX, UP_MAX = 35.0, 32.0, 35.0      # past these the embedding degrades: not enrolled
COARSE_SLACK = 3.0
SLIPPED_FAR = 0.8                                 # landmarks lost this far out to the side or down: come back
STEADY_FRAMES = 3
SPAN_SHRUNK = 0.95                                # eye-mouth distance vs rest that proves "still tipped back"
UP_HOLD_S = 4.0                                   # that proof extends an up reading for at most this long
UP_INVERTED_MIN = -10.0                           # a reading further down than this is a head looking down

NEED_MODEL, NEED_HELD = 3, 2                      # samples per direction in lap 1 / lap 2 (see docs/DESIGN.md 8.1.3)
NEED_SINGLE = 4                                   # one-lap sweep (glasses): nothing is held out
EXTRA = 5                                         # a slow first lap may give a model this many
HELD_GAP_S = 2.0                                  # a held-out frame is at least this much younger than the model's
TICK_REACH = math.radians(8.0)                    # an enrolled frame covers this much ring to either side
SPREAD, SPREAD_S = math.radians(6.0), 1.0         # samples of one direction: this far apart, or this long
DEGREES_PER_SAMPLE = 22.5                         # faster than this per embedding = fewer than 2 per direction
MIN_FAST, MAX_FAST = 30.0, 150.0                  # degrees of ring per second: never / always too fast
STILL_S = 2.5                                     # nothing new for this long: point at what is missing

_DIRS = {p[1]: p[3] for p in cal.RING_POSES if p[1] in cal.DIRECTIONAL_CUES and any(p[3])}
UP_CUES = tuple(c for c, t in _DIRS.items() if t[1] > 0)
NAMES = {"centre": "straight ahead", "up": "up", "down": "down", "left": "left", "right": "right",
         "upleft": "up and to the left", "upright": "up and to the right", "downleft": "down and to the left",
         "downright": "down and to the right", "closer": "leaning in", "away": "leaning back"}


def place(pose) -> tuple[float, float]:
    """Display (yaw, pitch) in ring space: x right, y up, length 1 = at the targets."""
    return pose[0] / YAW_DEG, pose[1] / (UP_DEG if pose[1] >= 0 else DOWN_DEG)


def screen_angle(x: float, y: float) -> float:
    return math.atan2(-y, x) % (2 * math.pi)


def _apart(a: float, b: float) -> float:
    return abs((a - b + math.pi) % (2 * math.pi) - math.pi)


CUE_ANGLE = {c: screen_angle(*place(t)) for c, t in _DIRS.items()}


def direction(angle: float) -> str:
    """The ring direction a screen angle belongs to."""
    return min(CUE_ANGLE, key=lambda c: _apart(CUE_ANGLE[c], angle))


_TICK_ANGLE = [2 * math.pi * i / TICKS for i in range(TICKS)]
_TICK_CUE = [direction(a) for a in _TICK_ANGLE]


def nose(pose) -> dict:
    """{"angle", "reach"} for a pose, for drawing. No angle for a head that is about level."""
    if pose is None:
        return {"angle": None, "reach": 0.0}
    x, y = place(pose)
    r = math.hypot(x, y)
    return {"angle": screen_angle(x, y) if r >= 0.15 else None, "reach": round(r, 3)}


class Sweep:
    """`poses` is the enrolment's pose list; its off-centre directions are what this sweep must
    capture. `skip` = pose indices this camera cannot measure (up_saturated). `span0` = resting
    `pose.face_span`, None when unknown (then an up reading is simply taken at its word)."""

    def __init__(self, poses, laps: int = 2, skip=(), coarse: bool = False, span0: float | None = None,
                 timeout: float = cal.PASS_TIMEOUT_S):
        self.index = {p[1]: i for i, p in enumerate(poses) if p[1] in _DIRS and i not in set(skip)}
        self.laps, self.lap = laps, 1
        self.min_reach = MIN_REACH_COARSE if coarse else MIN_REACH
        self.slack = COARSE_SLACK if coarse else 0.0
        self.span0, self.timeout = span0, timeout
        self.done = not self.index
        self.ticks_off = [i for i, c in enumerate(_TICK_CUE) if c not in self.index]
        self.first = defaultdict(int)             # cue → usable first-lap samples (best camera)
        self.last_model_t: dict[str, float] = {}  # cue → when its newest first-lap frame was taken
        self.jobs = defaultdict(int)              # camera → samples it could have delivered / did deliver
        self.hits = defaultdict(int)
        self.before: list[float] | None = None    # the ticks as the previous lap left them, for drawing
        self.sample_dt = 0.35                     # measured seconds per embedding job
        self._heading = None                      # last screen angle seen, kept while the face is lost
        self._start_lap()
        self.lost()

    # ------------------------------------------------------------- one frame ----
    def _start_lap(self) -> None:
        self.got = defaultdict(lambda: defaultdict(int))     # cue → camera → usable samples this lap
        self.pending = defaultdict(int)                      # cue → jobs in the worker
        self.taken = defaultdict(list)                       # cue → [(angle, t)] submitted this lap
        self.lit, self.waiting = [], []                      # screen angles of enrolled / in-flight frames
        self.active = self.stalled = self.wall = 0.0
        self._swept = [0.0, 0.0, 0.0]                        # unwrapped travel: now, min, max

    def lost(self) -> None:
        """No usable face in this frame."""
        self.reach, self.cue, self.nose = None, None, {"angle": None, "reach": 0.0}
        self.up_held = False                      # this frame counts as up although its reading fell back
        self._up_t = self._up_y = None
        self._out = 0                             # consecutive frames far enough out
        self._trail: list[tuple[float, float]] = []          # (t, angle) while out, for the speed
        self._fast_since = None

    def feed(self, now: float, pose, span: float | None = None, blurred: bool = False,
             slipped: bool = False) -> str | None:
        """Judge one display pose. Sets `nose`, `cue` (the direction this frame may enrol, or None)
        and `reach`: "short" (turning, or not far enough yet) | "far" (come back) | "fast". `slipped` =
        dlib's landmarks have left the face (pose.points_agree): never enrolled, and on a head turned
        well to the side or down that is the reason to come back."""
        if pose is None:
            self.lost()
            return None
        yaw, pitch = float(pose[0]), float(pose[1])
        x, y = place((yaw, pitch))
        self.up_held = False
        if y >= self.min_reach:
            self._up_t, self._up_y = now, max(min(y, 1.0), self._up_y or 0.0)
        elif self._up_t is not None:
            shrunk = span is not None and self.span0 and span <= SPAN_SHRUNK * self.span0
            if shrunk and pitch > UP_INVERTED_MIN and now - self._up_t <= UP_HOLD_S:
                y, self.up_held = self._up_y, True
            else:
                self._up_t = self._up_y = None
        r = math.hypot(x, y)
        ang = screen_angle(x, y)
        self.nose = {"angle": ang if r >= 0.15 else None, "reach": round(r, 3)}
        self._heading = self.nose["angle"]
        s = self.slack
        far = abs(yaw) > YAW_MAX + s or pitch > UP_MAX + s or \
            (pitch < 0 and (yaw / (YAW_MAX + s)) ** 2 + (pitch / (DOWN_MAX + s)) ** 2 > 1.0)
        far = far or (slipped and (abs(yaw) >= SLIPPED_FAR * YAW_DEG or pitch <= -SLIPPED_FAR * DOWN_DEG))
        self._out = self._out + 1 if r >= self.min_reach and not far else 0
        self._track(now, ang if r >= self.min_reach else None)
        fast = self._too_fast(now) or (blurred and bool(self._trail))
        self.cue = None
        if self._out >= STEADY_FRAMES and not blurred and not slipped:
            c = direction(ang)
            # each axis on its own: a wide turn to the side must not make a level head "up and left"
            tx, ty = place(_DIRS[c])
            if c in self.index and x * tx >= self.min_reach * tx * tx and y * ty >= self.min_reach * ty * ty:
                self.cue = c
        self.reach = "far" if far else "fast" if fast else "short"
        return self.reach

    def _track(self, now: float, ang: float | None) -> None:
        if ang is None:
            self._trail, self._fast_since = [], None
            return
        if self._trail:
            d = (ang - self._trail[-1][1] + math.pi) % (2 * math.pi) - math.pi
            s = self._swept
            s[0] += d; s[1] = min(s[1], s[0]); s[2] = max(s[2], s[0])
        self._trail = [p for p in self._trail if now - p[0] <= 0.5] + [(now, ang)]

    @property
    def speed(self) -> float:
        """Degrees of ring per second over the last half second."""
        if len(self._trail) < 2 or self._trail[-1][0] - self._trail[0][0] < 0.3:
            return 0.0
        turned = sum((b[1] - a[1] + math.pi) % (2 * math.pi) - math.pi for a, b in zip(self._trail, self._trail[1:]))
        return abs(math.degrees(turned)) / (self._trail[-1][0] - self._trail[0][0])

    def _too_fast(self, now: float) -> bool:
        limit = max(MIN_FAST, min(MAX_FAST, DEGREES_PER_SAMPLE / max(self.sample_dt, 0.05)))
        if self.speed <= limit:
            self._fast_since = None
            return False
        self._fast_since = now if self._fast_since is None else self._fast_since
        return now - self._fast_since >= 0.3           # one jittery reading is not a fast head

    # --------------------------------------------------------------- samples ----
    def need(self, cue: str) -> int:
        if self.laps == 1:
            return NEED_SINGLE
        # a direction the first lap missed still needs its model before anything can be held out
        return NEED_MODEL if self.lap == 1 else NEED_HELD + max(0, NEED_MODEL - self.first[cue])

    def _best(self, cue: str) -> int:
        return max(self.got[cue].values(), default=0)

    def complete(self, cue: str) -> bool:
        """Enough usable samples, from every camera that is really delivering; a camera that lags
        (a dark IR face in daylight) can delay a direction by two samples, never block it."""
        best, need = self._best(cue), self.need(cue)
        if best < need or best >= need + 2:
            return best >= need
        live = [sp for sp, n in self.jobs.items() if n >= 4 and self.hits[sp] >= 0.6 * n]
        return all(self.got[cue][sp] >= need for sp in live)

    def wants(self, now: float, in_flight: int) -> str | None:
        """The direction the current frame should be embedded for, or None: not usable, enough
        already, too close to the previous sample, or too soon after the frames of its model."""
        c = self.cue
        if c is None or self.done:
            return None
        if self.lap > 1 and now - self.last_model_t.get(c, -math.inf) < HELD_GAP_S:
            return None
        if self.taken[c]:
            near = min(_apart(self.nose["angle"], a) for a, _t in self.taken[c])
            if near < SPREAD and now - self.taken[c][-1][1] < SPREAD_S:
                return None
        have = self._best(c) + self.pending[c]
        if not self.complete(c) and (have < self.need(c) or self.pending[c] == 0):
            return c if in_flight < 2 else None
        return c if self.lap == 1 and have < EXTRA and in_flight == 0 else None      # never at a missing one's expense

    def submitted(self, cue: str, now: float) -> tuple:
        """The frame went to the embedder. The returned ticket travels with the job."""
        ang = self.nose["angle"]
        self.pending[cue] += 1
        self.taken[cue].append((ang, now)); self.waiting.append(ang)
        if self.lap == 1:
            self.last_model_t[cue] = now
        return cue, self.lap, now, ang

    def embedded(self, ticket, cameras, usable) -> None:
        """The embedder answered: `usable` of the submitted `cameras` returned a face that was lit."""
        cue, lap, _t, ang = ticket
        for sp in cameras:
            self.jobs[sp] += 1; self.hits[sp] += sp in usable
        if lap == 1:
            self.first[cue] += bool(usable)
        if lap != self.lap:
            return
        self.pending[cue] = max(0, self.pending[cue] - 1)
        if ang in self.waiting:
            self.waiting.remove(ang)
        if usable:
            if not self.complete(cue):
                self.stalled = 0.0
            for sp in usable:
                self.got[cue][sp] += 1
            self.lit.append(ang)

    def worker_lost(self) -> None:
        """The embedder was restarted: what it was working on never comes back."""
        self.pending.clear()
        self.waiting = []

    # -------------------------------------------------------------- progress ----
    @property
    def missing(self) -> list[str]:
        return [c for c in self.index if not self.complete(c)]

    def tick(self, dt: float, face: bool) -> str | None:
        """Advance the clocks; "lap" when the next lap begins, "done" when the sweep is over. The
        limits run on time with a usable face (review A5), with a wall-clock cap at three times."""
        if self.done:
            return "done"
        self.wall += dt
        if face:
            self.active += dt; self.stalled += dt
        limit = self.timeout * (2.0 if self.lap == 1 else 4 / 3)
        missing = self.missing
        unreachable = len(missing) * 2 <= len(self.index) and self.stalled >= self.timeout * 2 / 3
        if missing and not unreachable and self.active < limit and self.wall < 3 * limit:
            return None
        return self.next_lap()

    def next_lap(self) -> str:
        if self.lap >= self.laps or len(self.missing) * 2 > len(self.index):    # nothing to measure a gate against
            self.done = True
            return "done"
        self.before = self.ticks
        self.lap += 1
        self._start_lap()
        return "lap"

    @property
    def progress(self) -> float:
        """Share of this lap's samples that are in."""
        if not self.index:
            return 1.0
        return sum(1.0 if self.complete(c) else min(0.99, self._best(c) / self.need(c)) for c in self.index) / len(self.index)

    @property
    def ticks(self) -> list[float]:
        """0 = nothing yet, 0.5 = a frame from here is being processed, 1 = enrolled. A tick is 1 only
        within TICK_REACH of an enrolled frame, or once its whole direction has every sample it needs."""
        complete = {c for c in self.index if self.complete(c)}
        out = []
        for a, c in zip(_TICK_ANGLE, _TICK_CUE):
            if c not in self.index:
                out.append(0.0)
            elif c in complete or any(_apart(a, x) <= TICK_REACH for x in self.lit):
                out.append(1.0)
            else:
                out.append(0.5 if any(_apart(a, x) <= TICK_REACH for x in self.waiting) else 0.0)
        return out

    @property
    def gaps(self) -> list[float]:
        """Screen angles of the directions still missing, nearest to the nose first; empty until
        pointing helps, that is after a full turn, or when nothing new has arrived for a while."""
        round_once = self._swept[2] - self._swept[1] >= math.radians(330)
        if not (round_once or (self.stalled >= STILL_S and self.lit)):
            return []
        here = self.nose["angle"]
        return sorted((CUE_ANGLE[c] for c in self.missing), key=lambda a: 0.0 if here is None else _apart(a, here))

    def rim(self) -> tuple[float, float]:
        """The pose at the ring in the direction the nose points, or last pointed: what `guide.PoseGuide` judges a
        vanished face against (was it on its way out?)."""
        a = self._heading
        if a is None:
            return 0.0, 0.0
        x, y = math.cos(a), -math.sin(a)
        return x * YAW_DEG, y * (UP_DEG if y >= 0 else DOWN_DEG)


# --------------------------------------------------------------- after the laps ----
def split_laps(rows: list, samples_per_cell: int, hold_out: bool = True) -> tuple[list, list] | None:
    """`calibration.select_rows` for one direction of a sweep: (model rows, held-out rows) or None.
    Rows end in (…, pose, lap, t) and were judged by `Sweep.feed` when they were taken, so no angle
    is checked again here. The first lap builds the model; a direction it missed borrows its first
    frames from the second. Only frames at least HELD_GAP_S younger than the whole model are held out."""
    rows = sorted((r for r in rows if r[3] != "dark"), key=lambda r: r[6])
    if len(rows) < NEED_MODEL:
        return None
    if not hold_out:
        return cal.pick_model(rows, samples_per_cell), []
    n = max(NEED_MODEL, sum(r[5] == 1 for r in rows))
    cand, rest = rows[:n], rows[n:]
    newest = max(r[6] for r in cand)
    return cal.pick_model(cand, samples_per_cell), [r for r in rest if r[6] - newest >= HELD_GAP_S]


# ------------------------------------------------------------------ resting pose ----
class Rest:
    """The user's resting head, in the estimator's own raw angles. Everything else is measured from
    it, so a wrong one shifts every direction of the enrolment.

    The hazard is the Start button: people look down at the keyboard or touchpad to press it, and a
    neutral taken then would make a level head read as "up". Three defences:
    1. `at_start`: of the last seconds before Start, the resting pose is the UPPER cluster of what
       was seen, so looking down for most of that time does not move it.
    2. `correct`: move 1 is a second look. If the head settles clearly above the resting pose, that
       pose was a look down and is replaced; settling elsewhere has to last much longer.
    3. `settle`: small errors remain (reading the screen instead of looking at the camera is 4 to 7
       degrees, the size of a real "up"), so the end of move 1 has the last word."""

    WINDOW_S, SETTLE_S, STUBBORN_S = 4.0, 0.8, 2.5
    BAND, SPREAD, ABOVE, ELSEWHERE = 6.0, 5.0, 7.0, 10.0

    def __init__(self):
        self.rows: list[tuple] = []               # (t, yaw, pitch, pitch ratio, face sharpness)
        self.value = None                         # {"yaw", "pitch", "ratio", "sharp"} once measured
        self.corrections = 0

    def add(self, *row) -> None:
        self.rows.append(row)
        self.rows = [r for r in self.rows if row[0] - r[0] <= self.WINDOW_S]

    @staticmethod
    def _summary(rows) -> dict:
        def med(k):
            v = sorted(r[k] for r in rows if r[k] is not None)
            return float(v[len(v) // 2]) if v else None
        return dict(zip(("yaw", "pitch", "ratio", "sharp"), (med(k) for k in range(1, 5))))

    def at_start(self) -> dict | None:
        if not self.rows:
            return None
        p = sorted(r[2] for r in self.rows)
        level = p[int(0.8 * (len(p) - 1))]
        self.value = self._summary([r for r in self.rows if abs(r[2] - level) <= self.BAND])
        self.rows = []
        return self.value

    def _still(self, long: float) -> list:
        """The rows of the last `long` seconds if the head was steady that long, else []."""
        now = self.rows[-1][0]
        rows = [r for r in self.rows if now - r[0] <= long]
        if now - self.rows[0][0] < long or len(rows) < 6:
            return []
        cut = len(rows) // 10
        spread = (v[-1 - cut] - v[cut] for v in (sorted(r[k] for r in rows) for k in (1, 2)))
        return rows if max(spread) <= self.SPREAD else []

    def settle(self) -> bool:
        """Move 1 is over: the pose the head holds now is the resting pose. False = nothing adopted."""
        rows = self._still(self.SETTLE_S) if self.rows and self.value is not None else []
        if not rows:
            return False
        new = self._summary(rows)
        if max(abs(new[k] - self.value[k]) for k in ("yaw", "pitch")) >= self.ELSEWHERE:
            return False                          # a glance away at the last moment
        self.value = dict(self.value, **new)
        return True

    def correct(self) -> float | None:
        """During move 1: adopt the pose the head has settled in, if it proves the measured one
        wrong. Returns the time it settled (frames before that were judged against the wrong
        neutral), or None."""
        if not self.rows or self.value is None or self.corrections >= 2:
            return None
        for long, floor in ((self.SETTLE_S, self.ABOVE), (self.STUBBORN_S, None)):
            rows = self._still(long)
            if not rows:
                continue
            new = self._summary(rows)
            dy, dp = new["yaw"] - self.value["yaw"], new["pitch"] - self.value["pitch"]
            if (dp >= floor and abs(dy) <= self.ELSEWHERE) if floor else max(abs(dy), abs(dp)) >= self.ELSEWHERE:
                self.value = new
                self.corrections += 1
                return rows[0][0]
        return None
