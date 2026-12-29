"""What the enrolment window says and does, apart from drawing it. No GTK, so all of it is tested.

`intro_view`, `scan_view` and `done_view` turn one snapshot of the capture loop (the contract is in
`gui.guided_setup`) into words, rows and buttons; `appui.CalibrateWindow` only lays them out.

`Session` is the order of things in the manager app, where the capture loop is a separate process
with administrator rights: it owns the camera until it ends, so a test can only start after that, and
the enrolment must survive whatever is pressed, closed or refused on the way."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import attempts, guide
from .engine import sweep

PASSWORD = "Your password always works."
APPROVE = "Approve the administrator prompt if it appears."
GEAR = {"glasses": "your glasses", "sunglasses": "your sunglasses", "headset": "your headset", "hat": "your hat", "beard": "your beard"}


def kind_of(snap: dict) -> str:
    """Which enrolment an intro snapshot belongs to: sweep | copy (ring and guided) | calibrate."""
    return "sweep" if snap.get("style") == "sweep" else "copy" if snap.get("intro_text") or snap.get("style") else "calibrate"


def page_title(argv) -> str:
    """The page's name in the manager app, from the command it runs."""
    who = next((argv[i + 1] for i, a in enumerate(argv) if a == "--identity" and i + 1 < len(argv)), "")
    cond = next((argv[i + 1] for i, a in enumerate(argv) if a == "--add" and i + 1 < len(argv)), "")
    if argv[:1] == ["calibrate"]:
        return "Measure again"
    if cond:
        return f"Add {GEAR.get(cond, cond)}".replace("your ", "") + (f" for {who}" if who else "")
    return f"Register {who}" if who else "Register your face"


# --------------------------------------------------------------------- intro ----
@dataclass
class Intro:
    heading: str
    about: str
    moves: list                               # [(title, subtitle)]
    note: str
    check: tuple                              # (level "ok" | "warn" | "wait", title, what to do)
    can_press: bool = True                    # Start is a live button (it may still answer with a reason)
    starts: str = ""                          # "Starts by itself in 4 seconds", for the styles that do


def camera_check(snap: dict) -> tuple:
    """(level, title, what to do) for the small picture: does the camera see the person well enough?"""
    if snap.get("waiting"):
        return "wait", "Waiting for the camera", APPROVE
    if snap.get("camera_stalled"):
        return "warn", "The camera is not answering", "Close other apps that use it. Ward keeps trying."
    if snap.get("style") == "sweep":
        face, light, close = snap.get("face"), snap.get("light_ok"), snap.get("close_enough")
    else:                                     # the other styles send one verdict and the light
        face = snap.get("box") is not None or bool(snap.get("ready"))
        light, close = snap.get("light") != "dark", True
    if light is False:
        return "warn", "It is too dark" if not face else "Your face is too dark", "Turn on a light in front of you, not behind you."
    if not face:
        return "warn", "The camera does not see you", "Sit in front of it, with your whole face in the picture."
    if close is False:
        return "warn", "You are too far away", "Move closer, until your face fills more of the picture."
    return "ok", "The camera sees you", "Sit as you normally do, in your usual light."


def intro_view(snap: dict, kind: str = "") -> Intro:
    kind = kind or kind_of(snap)
    cond = snap.get("condition") or ""
    check = camera_check(snap)
    if snap.get("start_refused") and check[0] != "ok":
        check = (check[0], "Not yet. " + check[1], check[2])
    note = "Ward keeps measurements of your face, not pictures. " + PASSWORD
    if kind == "calibrate":
        view = Intro("A few short poses, about half a minute", "Ward measures again how closely your face matches.", [
            ("Follow the shield", "It shows each pose. Turn your head the same way"),
            ("Hold still while the circle fills", "Then it moves on to the next pose")],
            "Your registered face stays as it is. " + PASSWORD, check)
    elif kind == "copy":
        gear = snap.get("manual_start") and (cond or "glasses")
        view = Intro("Copy the shield, about half a minute", "Ward shows each pose on screen as you go.", [
            ("Look at the camera", "Ward notes how you normally sit"),
            ("Turn your head as the shield shows", "Hold each pose until its part of the circle is green"),
            ("Lean in, then lean back", "So Ward knows you from near and from far")], note, check)
        if gear:
            view = Intro(f"Now with {GEAR.get(gear, gear)}", "A few poses more. What you registered before stays.", [
                (f"Put on {GEAR.get(gear, gear)}", "Then sit as you normally do"),
                ("Turn your head as the shield shows", "Left, right and down")], note, check)
    elif cond:
        gear = GEAR.get(cond, cond)
        first = ("Come as you are now", "Sit as you normally do") if cond == "beard" else (f"Put on {gear}", "Sit as you normally do, and look at the camera")
        view = Intro(f"Now with {gear}", "One more circle, about 15 seconds. What you registered before stays.", [
            first, ("Turn your head slowly", "Left, down and right, once. No need to stop anywhere")], note, check)
    else:
        view = Intro("Three short moves, about half a minute", "Ward shows each one on screen as you go.", [
            ("Look at the camera", "Ward notes how you normally sit"),
            ("Turn your head slowly in a circle, twice", "Either way round, without stopping. The circle fills as you go"),
            ("Lean in, then lean back", "So Ward knows you from near and from far")], note, check)
    view.can_press = check[0] != "wait" and not snap.get("camera_stalled")
    if snap.get("countdown") is not None and not snap.get("manual_start"):
        n = max(1, round(snap["countdown"]))
        view.starts = f"Starts by itself in {n} second{'' if n == 1 else 's'}"
    return view


class Steady:
    """A verdict that flickers from frame to frame is unreadable: a new one shows once it has lasted."""

    def __init__(self, delay: float = 0.6, good_delay: float = 0.25):
        self.delay, self.good_delay = delay, good_delay
        self.shown = self._next = None
        self._since = 0.0

    def feed(self, now: float, value, good: bool = False, at_once: bool = False):
        if value == self.shown or self.shown is None or at_once:
            self.shown = value; self._next = None
        elif value != self._next:
            self._next, self._since = value, now
        elif now - self._since >= (self.good_delay if good else self.delay):
            self.shown, self._next = value, None
        return self.shown


# ---------------------------------------------------------------------- scan ----
@dataclass
class Scan:
    step: str
    word: str
    hint: str = ""
    level: str = ""                           # "" | "ok" | "warn"


def scan_view(snap: dict, state: str, text: str = "", earned: bool = False) -> Scan:
    """The three lines beside the camera picture. `state` = guide.PoseGuide's word; `earned` = a move
    or lap has just ended."""
    n, i = snap.get("total", 0), snap.get("index", 0)
    if snap.get("style") != "sweep":
        out = Scan(f"Step {i + 1} of {n}" if n else "", guide.word(state, text))
    else:
        n = 2 if snap.get("laps") == 1 else n                # the short sweep for glasses has no leaning
        out = Scan(f"Step {snap.get('move', i + 1)} of {n}", guide.word(state, text))
        if snap.get("lap") and snap.get("laps", 1) > 1:
            out.step += " · second circle" if snap["lap"] > 1 else " · first circle"
        if state == "short" and snap.get("gaps"):
            out.word = "Turn towards the arrow"
            out.hint = "One side is still missing" if len(snap["gaps"]) == 1 else "A few sides are still missing"
        elif snap.get("up_skipped") and snap.get("lap") == 1:
            out.hint = "Looking up is left out with this camera"
        elif snap.get("lap", 0) > 1:
            out.hint = "The first circle is done. This one checks it"
        elif state in ("far", "lost_far"):
            out.hint = "Turn back a little, towards the screen"
        elif state == "fast":
            out.hint = "The camera needs a moment at each angle"
        elif state == "lost":
            out.hint = "Turn back towards the screen"
        elif state == "short":
            out.hint = {"centre": "Sit as you normally do", "closer": "Until the shield fills the dashed outline",
                        "away": "Until the shield fits the dashed outline"}.get(snap.get("cue"), "")
    if earned:
        out.hint, out.level = "First circle done. Keep going" if snap.get("lap", 0) > 1 else "Got it", "ok"
    if state not in guide.LOST_STATES:
        if snap.get("light") == "dark":
            out.hint, out.level = "Too dark. Turn on a light", "warn"
        elif snap.get("small"):
            out.hint, out.level = "Come a little closer", "warn"
    return out


# ---------------------------------------------------------------------- done ----
@dataclass
class Done:
    title: str
    body: str
    badge: str = ""                           # "ok" | "warn" | ""
    mood: str = "calm"
    registered: bool = True                   # the circle is green
    busy: bool = False
    primary: tuple | None = None              # (label, action); actions: test | glasses | retry | finish
    suggested: bool = True
    rows: list = field(default_factory=list)      # [(icon, title, subtitle, (label, action) | None)]
    details: list = field(default_factory=list)   # [(title, subtitle, value)], folded under "Measurements"
    note: str = ""
    footer: tuple | None = ("Finish", "finish")


@dataclass
class Result:
    ok: bool
    title: str
    reason: str
    todo: str = ""


# a failed test straight after registering: (what happened, what to do)
WHY = {
    "no-match": ("Ward saw a face but was not sure it was you.",
                 "Sit as you did a moment ago and test again. If it keeps failing, register again in this light."),
    "liveness": ("Ward recognised you, but could not make sure in time that it was not a picture.",
                 "Test again with light on your face, and move your head a little while Ward looks."),
    "spoof": ("Ward took your face for a photo or a screen.", "Face the camera in even light, with no bright window behind you, and test again."),
    "no-face": ("Ward did not see a face.", "Sit in front of the camera, look at it, and test again."),
    "dark": ("It was too dark to see you.", "Turn on a light and test again."),
    "timeout": ("It took too long.", "Close other apps that use the camera, then test again."),
    "camera": ("The camera could not be used.", "Close other apps that use it, check that it is not covered, and test again."),
    "lockout": ("Face unlock is paused after several checks that looked like a photo.", "It comes back by itself after a few minutes."),
    "policy": ("Face unlock is set to password only.", "You can change that on the Settings page."),
    "login": ("Your settings leave the first login to your password.", "Face unlock works after that."),
    "no-models": ("Ward found no registered face for this login.", "Register again."),
    "store": ("Ward could not read the registered face.", "Register again to replace it."),
}


def test_result(rc: int | None, out: str = "") -> Result:
    """The outcome of `ward auth -v` in plain words. rc None = it never started."""
    if rc in (126, 127):
        return Result(False, "The test did not run", "The administrator prompt was closed.",
                      "Your face is registered all the same. Test it whenever you like.")
    row = next((r for r in (attempts.parse(ln) for ln in reversed((out or "").splitlines())) if r), None)
    if rc == 0:
        who = (row or {}).get("who") or "you"
        ms = (row or {}).get("ms")
        return Result(True, "It worked", f"Ward recognised {who}" + (f" in {ms / 1000:.1f} seconds." if ms else "."))
    if rc is None or row is None:             # no answer from the engine: killed by its own time limit, or never ran
        slow = rc is not None and (rc < 0 or rc == 142)
        what, todo = WHY["timeout"] if slow else ("The test ended without an answer.", "Test again. The command output has the details.")
        return Result(False, "It did not work" if slow else "The test did not run", what, todo)
    what, todo = WHY.get(row["reason"], ("Ward did not accept this attempt.", "Test again. The Reliability page has the details."))
    return Result(False, "It did not work", what, todo)


CAMERA_NAME = {"ir": "Infrared camera", "rgb": "Colour camera"}


def _details(snap: dict) -> list:
    rows = []
    if snap.get("models"):
        rows.append(("Saved views of your face", f"From {snap.get('poses_saved', 0)} of {snap.get('poses_total', 0)} angles", str(snap["models"])))
    for sp, c in sorted((snap.get("cameras") or {}).items()):
        limit = c.get("limit")
        rows.append((CAMERA_NAME.get(sp, sp), f"{c['checks']} checks. A lower number is a closer match" + (
            f", and up to {limit:.2f} is accepted" if limit is not None else ""), f"{c['median']:.2f}"))
    if snap.get("dark_ok"):
        rows.append(("In the dark", "The infrared camera lights your face itself", "Works"))
    if not rows and snap.get("summary"):      # the other styles send lines of text
        rows = [(ln.strip(), "", "") for ln in snap["summary"].splitlines() if ln.strip()]
    return rows


def done_ring(snap: dict, registered: bool) -> tuple:
    """(ticks, ticks not needed) of the finished circle. An angle that was not saved stays unlit there too."""
    cue_of = {name: cue for cue, name in sweep.NAMES.items()}
    missed = {cue_of.get(n) for n in snap.get("missed") or ()} if snap.get("style") == "sweep" else set()
    off = sweep.UP_CUES if snap.get("up_skipped") else ()
    where = [sweep.direction(2 * math.pi * i / sweep.TICKS) for i in range(sweep.TICKS)]
    return [float(registered and c not in missed and c not in off) for c in where], [i for i, c in enumerate(where) if c in off]


def _join(names) -> str:
    return ", ".join(names)                   # no closing "and": "up and to the right" is one name


def _failed(snap: dict, kind: str, app: bool) -> Done:
    unchanged = "Nothing was changed, so a face you registered before still works."
    got, total = snap.get("poses_got", 0), snap.get("poses_total", 0)
    why = {"camera": "The camera stopped answering. It may have been unplugged, or another app took it.",
           "worker": "The part of Ward that reads faces stopped.",
           "poses": f"Ward got a clear picture of {got} of {total} angles and needs at least half. Even light and a slower turn help.",
           "save": f"Your face was read, but it could not be saved: {snap.get('error', 'unknown error')}."}.get(
        snap.get("failed_kind", ""), "Ward did not get a clear picture of your face. Even light, and facing the camera, help.")
    if kind == "calibrate":
        why, unchanged = "Ward could not measure your face often enough.", "The limits stay as they were."
    end = "" if app else " To try again, close this window and run the command once more."
    return Done("Nothing was changed" if kind == "calibrate" else "Nothing was saved", f"{why}\n{unchanged}{end}", badge="warn", mood="flat", registered=False,
                primary=("Try again", "retry") if app else None, note=PASSWORD, footer=("Back" if app else "Close", "finish"))


def done_view(snap: dict, kind: str = "sweep", app: bool = True, stage: str = "card", result: Result | None = None) -> Done:
    """The finished card. `app` = inside the manager app, which can run the test itself; in the window
    a terminal opened, the enrolment command tests the face as soon as the window is closed.
    `stage`: card | closing (the camera is being released) | testing | result."""
    if not snap.get("ok", True):
        return _failed(snap, kind, app)
    cond = snap.get("condition") or ""
    d = Done("Ward knows your face better now" if kind == "calibrate" else f"Registered with {GEAR.get(cond, cond)}" if cond else "Your face is registered",
             "Try it now, while you are in front of the camera. It works like a real unlock.", badge="ok", mood="happy",
             primary=("Test unlock", "test"), note="If Ward ever misses you, your password works as before.", details=_details(snap))
    if not app:
        d.body = "Stay in front of the camera when you close this window: Ward tries it twice and writes the result in the terminal."
        d.primary, d.footer = ("Finish and test", "finish"), None
        if kind == "calibrate":
            d.body, d.primary = "The new limits are saved when you close this window.", ("Finish", "finish")
    if snap.get("closing_in"):
        d.note = f"This window closes by itself in {max(1, round(snap['closing_in']))} seconds, and saves."
    if snap.get("missed"):
        d.rows.append(("dialog-information-symbolic", "Some angles are missing", f"Not saved: {_join(snap['missed'])}. Ward may miss you there. "
                       "You can register again at any time.", None))
    if snap.get("up_skipped"):
        d.rows.append(("dialog-information-symbolic", "Looking up was left out", "This camera sits too low to follow you there. "
                       "With the screen raised a little, it works next time.", None))
    extra = snap.get("extra")
    if extra:
        name = GEAR.get(extra["condition"], extra["condition"]).replace("your ", "")
        if extra.get("stopped") or not extra.get("models"):
            d.rows.append(("dialog-warning-symbolic", f"{name.capitalize()} were not added" if name.endswith("s") else f"The {name} was not added",
                           "What you registered before is safe. You can add them later on the People page.", None))
        else:
            d.rows.append(("object-select-symbolic", f"Also with {name}", f"Not saved: {_join(extra['missed'])}." if extra.get("missed") else
                           f"{extra['models']} more views of your face", None))
    if snap.get("offer_glasses"):
        d.rows.insert(0, ("", "Do you also wear glasses?", "One more circle with them on", ("Add glasses", "glasses")))
    if stage == "closing":
        d.busy, d.primary = True, None
        d.body = "One moment. Ward is closing the camera."
    elif stage == "testing":
        d.busy, d.primary, d.title, d.badge, d.mood = True, None, "Look at the camera", "", "calm"
        d.body = "Ward is trying to recognise you. " + APPROVE
    elif stage == "result" and result is not None:
        d.title, d.body = result.title, f"{result.reason}\n{result.todo}".strip()
        d.badge, d.mood = ("ok", "happy") if result.ok else ("warn", "flat")
        d.primary, d.suggested = ("Test again", "test"), not result.ok
        if not result.ok:
            d.note = "Your face stays registered, and your password works as before."
    if stage != "card":                       # the capture process is ending or gone: no second sweep from here
        d.rows = [r for r in d.rows if not (r[3] and r[3][1] == "glasses")]
    return d


# ------------------------------------------------------------------- session ----
class Session:
    """One enrolment in the manager app. Feed it what happens; it answers with what to do, in order:

    "send:KEY"  write a key to the capture process      "card"   draw the finished card (again)
    "test"      run the unlock test, then call tested()  "retry"  start the same command over
    "leave"     close the page; `code` is the result to hand on (0 = a face was saved)

    The enrolment is on disk before the finished card appears (gui.guided_setup's `commit`), or, for the
    other styles, when their process ends with 0. So nothing after that point can lose it: not Finish,
    not a failed or refused test, not a process that dies while closing."""

    def __init__(self):
        self.stage = "live"                   # live | closing | testing | over
        self.want = ""                        # what to do once the process has ended: test | leave | retry
        self.last: dict = {}                  # the latest snapshot's phase
        self.card: dict | None = None         # the last successful finished card
        self.registered = False
        self.result: Result | None = None
        self.seen = self.left = False
        self.rc: int | None = None

    @property
    def code(self) -> int:
        return 0 if self.registered else (self.rc or 1)

    @property
    def view(self) -> str:
        """done_view's `stage`."""
        return {"closing": "closing", "testing": "testing"}.get(self.stage) or ("result" if self.result else "card")

    def snapshot(self, snap: dict) -> None:
        if snap.get("phase") in ("intro", "run", "measuring", "done"):
            self.last, self.seen = snap, True
        if snap.get("phase") == "done" and snap.get("ok", True):
            self.card = snap
            self.registered = self.registered or bool(snap.get("saved"))

    def _leave(self) -> list:
        if self.left:
            return []
        self.left = True
        return ["leave"]

    def press(self, action: str) -> list:
        """A button: enter (Start, Skip) | esc (Cancel) | glasses | test | retry | finish."""
        done = self.last.get("phase") == "done"
        if self.stage == "testing":
            return []                         # the engine ends by itself within seconds
        if self.stage == "closing":           # pressed again: do not make them wait
            return self._leave() if action in ("finish", "esc") else []
        if self.stage == "over":
            if action == "test" and self.registered:
                self.stage, self.result = "testing", None
                return ["card", "test"]
            if action == "retry":
                self.left = True
                return ["retry"]
            return self._leave() if action in ("finish", "esc", "enter") else []
        if action == "esc" and not self.seen:
            self.want = "leave"               # still at the administrator prompt: go back now, the key waits for it
            return ["send:esc"] + self._leave()
        if done and action in ("test", "retry", "finish", "enter", "esc"):
            self.want = action if action in ("test", "retry") else "leave"
            self.stage = "closing"
            return ["send:enter", "card"]
        if action == "esc":
            self.want = "card" if self.card else "leave"     # cancelling the glasses goes back to the finished card
        return [f"send:{action}"]

    def exited(self, rc: int) -> list:
        """The capture process ended, so the camera is free."""
        self.rc, self.stage = rc, "over"
        self.registered = self.registered or rc == 0
        if self.left:
            return []
        if self.want == "retry":
            self.left = True
            return ["retry"]
        if self.registered and self.card is not None and self.want in ("test", "card"):
            self.card = dict(self.card, offer_glasses=False)
            self.last = self.card
            if self.want == "test":
                self.stage = "testing"
                return ["card", "test"]
            return ["card"]
        if self.registered or (self.want == "leave" and self.card is None) or not self.seen:
            return self._leave()
        if self.last.get("phase") != "done" or self.last.get("ok", True):      # a good card whose save then failed
            self.last = {"phase": "done", "ok": False, "style": self.last.get("style"),
                         "failed_kind": "save" if self.card else "worker"}
        return ["card"]                       # it stopped by itself: say so instead of vanishing

    def tested(self, rc: int | None, out: str = "") -> list:
        self.stage, self.result = "over", test_result(rc, out)
        return [] if self.left else ["card"]
