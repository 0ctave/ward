"""One map from a failure reason to its plain label, what helps, and the command that fixes it.

Shared by the manager app (Overview and Reliability), `ward log --summary` and the health checks, so
they can never drift: a new failure reason gets its words here, once. `feedback.RESULT` holds the
*during-attempt* sentences (a different register, shown under the password field at the moment of the
attempt); keep a new reason in step across both. No GTK, no camera, nothing printed.

What helps depends on WHERE it failed. sudo and admin prompts are `strict` by default, and strict does
not count movement (policy.accept_votes wants a PASS from policy.STRONG_VOTERS) and needs the colour
camera to agree, so "move your head" and "it works in the dark" are only true at the looser levels.
Callers therefore pass `Seen` facts, with the level in force for that place, rather than a bare reason.
"""
from __future__ import annotations

from dataclasses import dataclass

# short label for a failure-reason code as recorded in the log (attempts.read → row["reason"])
LABEL = {
    "no-match": "face not recognised",
    "liveness": "not sure it was a real face",
    "spoof": "looked like a photo or screen",
    "no-face": "no face seen",
    "dark": "too dark to see you",
    "timeout": "took too long",
    "lockout": "paused after failed real-face checks",
    "camera": "camera unavailable",
    "policy": "face unlock is off here",
    "no-models": "no face registered",
    "store": "could not read the registered faces",
    "login": "first login uses the password",
    "ssh": "remote session, no camera used",
}

# Ward did not look, because a setting (or a remote session) told it not to: not a failure, and never
# part of a success rate.
NOT_TRIED = ("policy", "login", "ssh")

# what helps with a reason that does not depend on the place ("" = nothing the user can do)
TIP = {
    "no-match": "Register again in the light you usually have.",
    "liveness": "Look straight at the camera, with good light on your face.",
    "spoof": "Ward refuses photos and screens. If it was you, face the camera in even light and try again.",
    "no-face": "Sit in front of the camera, with your whole face in view.",
    "dark": "Turn on a light, or sit closer to the camera.",
    "timeout": "Close other apps that use the camera, then try again.",
    "lockout": "Use your password for now. Face unlock comes back by itself after a few minutes.",
    "camera": "Close other apps that use the camera, and check that it is plugged in and not covered.",
    "no-models": "Register your face first.",
    "store": "Register again to replace the face data that cannot be read.",
}


@dataclass(frozen=True)
class Seen:
    """Where and how one failure happened: the place as words ("for sudo"), the security level in force
    there now (policy.level_for), and whether the room was dark (infrared camera only). Then what this
    configuration has: a colour camera, a rule that it must always agree (recognition.require_rgb_match),
    the movement check, and a check the strict level accepts (strong_check)."""
    place: str = ""
    level: str = "balanced"
    dark: bool = False
    colour: bool = True
    agree: bool = False
    moves: bool = True
    strong: bool = True

    @property
    def needs_colour(self) -> bool:
        return self.agree or colour_needed(self.level)

    @property
    def helpless(self) -> bool:
        """No face can unlock there as Ward is set up, so there is nothing to do better next time."""
        return self.level == "off" or (self.needs_colour and not self.colour)


@dataclass(frozen=True)
class Fix:
    """One command that helps: `argv` without "ward", as in health.Item.fix."""
    argv: tuple
    button: str
    title: str
    detail: str


REGISTER = ("enroll", "--fresh", "--selfcheck")
LIGHT_TITLE = "Set up the infrared light check"
LIGHT_DETAIL = "Sit in front of the camera while Ward times the infrared light. After that it can confirm a real face without you moving."
PHOTO_TITLE = "Turn on the photo check"
PHOTO_DETAIL = "It looks for signs of a printed photo or a screen, and can confirm a real face in good light."


def label(reason: str) -> str:
    """The human label for a reason code, or the code itself if unknown."""
    return LABEL.get(reason, reason)


def movement_counts(level: str) -> bool:
    """Can moving your head prove a real face at this level? False when a strong voter is required."""
    from .engine import policy
    return not policy.PRESETS.get(level, {}).get("need_strong_voter", False)


def colour_needed(level: str) -> bool:
    """Must the colour camera recognise the face too? Then nothing unlocks on infrared alone in the dark."""
    from .engine import policy
    return bool(policy.PRESETS.get(level, {}).get("require_rgb_match", False))


def strong_check(cfg: dict) -> bool:
    """Is one of policy.STRONG_VOTERS switched on and able to run? The strict level needs one."""
    from .engine.auth import Engine
    from .engine.liveness import antispoof_cnn
    cams, live = cfg.get("cameras") or {}, cfg.get("liveness") or {}
    light = bool(cams.get("ir")) and (Engine._shadow_enabled(live) or Engine._active_ir_enabled(live))
    return light or bool(cams.get("rgb") and live.get("antispoof_cnn", True) and antispoof_cnn.available())


def _places(seen) -> str:
    """'for sudo and at an admin prompt': the distinct places, in order; '' when any of them has no name."""
    names = list(dict.fromkeys(s.place for s in seen))
    if not names or not all(names):
        return ""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _start(places: str, rest: str) -> str:
    """'For sudo, <rest>.' or '<Rest>.' when the places have no name."""
    text = f"{places}, {rest}" if places else rest
    return text[:1].upper() + text[1:] + "."


def advice(reason: str, seen=()) -> str:
    """What helps right away with these failures (all for the same reason), or '' if nothing does.
    `seen` = the Seen facts of each one; without it the answer is what is true at every level."""
    seen = list(seen)
    text = TIP.get(reason, "")
    on = [s for s in seen if s.level != "off"]
    if seen and not on:                        # it was turned off there since: no tip can help
        return _start(_places(seen), "face unlock is off now, so only your password works")
    seen = on
    if reason == "liveness" and seen:
        moving = [s for s in seen if movement_counts(s.level) and s.moves]
        if len(moving) == len(seen):
            return "Move your head slightly while Ward looks at you."
        stuck = [s for s in seen if not movement_counts(s.level) and not s.strong]
        low = _start(_places(stuck), "the strict level needs the photo check or the infrared light check, and neither is on") if stuck else ""
        if len(stuck) == len(seen):
            return low
        if len(stuck) + len(moving) == len(seen):
            text = _start(_places(moving), "move your head slightly while Ward looks at you")
        elif moving:
            text += " " + _start(_places(moving), "moving your head slightly helps too")
        text = f"{text} {low}".strip()
    if reason == "no-match" and seen:
        never = [s for s in seen if s.helpless]
        if never:                              # even a perfect infrared match is rejected there
            why = "the strict level needs a colour camera and none is set up, so only a lower level can work there" \
                if all(colour_needed(s.level) for s in never) else "your settings need a colour camera and none is set up"
            low = _start(_places(never), why)
            return low if len(never) == len(seen) else f"{text} {low}"
        unlit = [s for s in seen if s.dark and s.needs_colour]
        if unlit:                              # recognised or not, infrared alone cannot unlock there
            light = _start(_places(unlit), "Ward also needs the colour camera, so turn on a light")
            text = light if len(unlit) == len(seen) else f"{text} {light}"
    return text


def tip(reason: str, level: str | None = None) -> str:
    """advice() for one place at one level."""
    return advice(reason, [Seen(level=level)] if level else ())


def fixes(reason: str, cfg: dict | None = None, seen=()) -> list[Fix]:
    """The commands that help with a reason on THIS configuration, most useful first; often none.
    Only what the config says is missing is offered, so a finished fix disappears. With `seen` (as for
    advice), a command that cannot change the outcome at any of those places is left out."""
    cfg, seen = cfg or {}, list(seen)
    if seen and all(s.level == "off" for s in seen):
        return []
    if reason == "no-match" and seen and all(s.helpless or (s.dark and s.needs_colour) for s in seen):
        return []                              # it was the missing colour picture, not the registered face
    if reason == "no-match":
        return [Fix(REGISTER, "Register again", "Register again", "A new guided look at your face replaces the old one.")]
    if reason == "no-models":
        return [Fix(REGISTER, "Register", "Register your face", "One guided look at the camera, in this window.")]
    if reason == "store":
        return [Fix(REGISTER, "Register again", "Register again", "New face data replaces what cannot be read.")]
    if reason == "camera":
        return [Fix(("setup", "--cameras-only"), "Detect cameras", "Find the cameras again",
                    "Helps when a camera was replaced or plugged in somewhere else.")]
    if reason == "liveness":
        cams, live, em = (cfg.get(k) or {} for k in ("cameras", "liveness", "emitter"))
        out = []
        if cams.get("ir") and live.get("shadow_test", "auto") != "off" and int(live.get("shadow_toggle_ms", -1)) < 0:
            # the light's switch has to be known before it can be timed (health.collect: same order)
            known = bool(em.get("unit"))
            out.append(Fix(("emitter", "toggle-bench" if known else "probe"), "Set up", LIGHT_TITLE, LIGHT_DETAIL))
        if cams.get("rgb") and not live.get("antispoof_cnn", True):
            out.append(Fix(("antispoof", "on"), "Turn on", PHOTO_TITLE, PHOTO_DETAIL))
        return out
    return []
