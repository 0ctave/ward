"""The words on the app's People page: who is on this login, when they last unlocked, which looks
Ward knows for them. No GTK here. The records are `appdata.people()`'s (through `ward models
--json`); unlock counts and times come from the attempt log rows the app already has, so they stay
current without asking for the administrator password again.
"""
from __future__ import annotations

from datetime import date, datetime

# not strftime: GTK switches the process to the user's locale, and the app speaks English
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def day(text: str) -> str:
    """'2026-11-12…' → '12 November 2026'; '' when it is not a date."""
    try:
        d = date.fromisoformat((text or "")[:10])
    except ValueError:
        return ""
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def when(text: str, now: datetime | None = None) -> str:
    """A log time as people say it: 'today at 08:41', 'Sunday at 19:12', '3 November at 07:05'."""
    try:
        t = datetime.fromisoformat((text or "")[:19])
    except ValueError:
        return ""
    now = now or datetime.now()
    ago = (now.date() - t.date()).days
    if ago == 0:
        d = "today"
    elif ago == 1:
        d = "yesterday"
    elif 1 < ago < 7:
        d = DAYS[t.weekday()]
    else:
        d = f"{t.day} {MONTHS[t.month - 1]}" + (f" {t.year}" if t.year != now.year else "")
    return f"{d} at {t:%H:%M}"


def unlocks(rows: list[dict], identity: str, user: str = "") -> dict:
    """{'n', 'last', 'since'} from the log rows. A row without `who` is the owner's; rows of other
    logins on this computer (the log is shared) are left out."""
    ours = [r for r in rows if not user or r.get("user", user) == user]
    mine = [r for r in ours if r.get("accepted") and (r.get("who") or "") == identity]
    return {"n": len(mine), "last": mine[-1]["time"] if mine else "", "since": ours[0]["time"] if ours else ""}


def roster(people: list[dict], user: str) -> list[dict]:
    """Owner first. When only other people are registered, the owner still gets an (empty) entry:
    otherwise there would be nowhere to register them again."""
    if people and not any(p.get("owner") for p in people):
        return [{"identity": "", "name": user, "owner": True, "models": {}, "learned": 0, "conditions": [],
                 "enrolled": "", "accepts": 0, "last_seen": ""}, *people]
    return list(people)


def pick(people: list[dict], wanted: str | None) -> dict | None:
    """The selected person: the one asked for while they exist, else the first."""
    return next((p for p in people if p["identity"] == wanted), people[0] if people else None)


def tile(p: dict, use: dict, now: datetime | None = None) -> tuple[str, str]:
    """The two small lines under the name."""
    if not p["models"] and not p["conditions"] and not p["learned"]:      # learned views alone still unlock
        return ("Account owner" if p["owner"] else "Can also unlock", "Not registered")
    last = when(use["last"], now) or when(p.get("last_seen", ""), now)
    return ("Account owner" if p["owner"] else "Can also unlock", f"Last unlock {last}" if last else "No unlock yet")


CAMERA = {"ir": "infrared", "rgb": "colour"}


def usual_look(p: dict) -> str:
    cams = [CAMERA[s] for s in ("ir", "rgb") if p["models"].get(s)]
    on = day(p.get("enrolled", ""))
    if not cams:
        return "Nothing registered with the camera. Only views learned from unlocks are left, and they still unlock."
    text = "Registered" + (f" {on}" if on else "") + (f" with the {' and '.join(cams)} camera{'s' if len(cams) > 1 else ''}" if cams else "") + "."
    lost = also_cleared(p)
    return text + (f" Registering again also clears {lost}." if lost else "")


def also_cleared(p: dict) -> str:
    """What `enroll --fresh` deletes besides the usual look; '' when there is nothing else."""
    bits = (["the added looks"] if p["conditions"] else []) + (["the learned views"] if p["learned"] else [])
    return " and ".join(bits)


def again_question(p: dict) -> tuple[str, str]:
    """(heading, body) before registering someone again who has more than the usual look."""
    looks = ", ".join(p["conditions"])
    bits = ([f"the added looks ({looks})"] if looks else []) + \
           ([f"{p['learned']} view{'s' if p['learned'] != 1 else ''} learned from unlocks"] if p["learned"] else [])
    return (f"Register {p['name']} again?",
            f"This replaces everything stored for {p['name']}: the usual look, {' and '.join(bits)}. "
            "Add the looks again afterwards. Nothing is deleted if you stop before the end.")


def views(n: int) -> str:
    return f"{n} view{'s' if n != 1 else ''} added automatically after confident unlocks"


def unlock_text(use: dict, now: datetime | None = None) -> str:
    if not use["n"]:
        return "None in the log yet"
    since = day(use["since"])
    return f"{use['n']} in the log" + (f" since {since}" if since else "") + f", the last one {when(use['last'], now)}"


def matching(p: dict, owner: str, calibrated: str) -> str:
    """The match limit is ONE value for the whole login, measured on the owner."""
    on = day(calibrated)
    if not p["owner"]:
        return (f"One limit for everyone on this login, measured from {owner}'s face" + (f" on {on}" if on else "") +
                f". Pick {owner} to measure it again.")
    if not on:
        return "Not measured yet, so Ward uses its standard limit."
    return f"Measured from {owner}'s face on {on}. Measure again if unlocks have become unreliable."


def _others(people: list[dict], p: dict) -> str:
    names = [x["name"] for x in people if x is not p and (x["models"] or x["learned"])]
    if not names:
        return ""
    if len(names) > 2:
        return "Everyone else is not affected."
    return f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} not affected."


def delete_text(p: dict, people: list[dict]) -> str:
    who = (f"{p['name']} uses the password until registered again." if p["owner"] else
           f"{p['name']} can no longer unlock this login.")
    return " ".join(x for x in (who, _others(people, p)) if x)


def look_problem(name: str) -> str:
    """'' when `name` can be a new look, else what to change."""
    import re
    return "" if re.fullmatch(r"[a-z][a-z0-9-]{0,23}", name.strip().lower()) else "Use one word: letters, digits or dashes"


def without(people: list[dict], argv: list[str]) -> list[dict]:
    """The records after a successful `ward models --remove-… / --forget-learned`, so the page is right
    at once, even when re-reading the store (another admin prompt) is refused."""
    def value(flag):
        return argv[argv.index(flag) + 1] if flag in argv else None
    gone = value("--remove-identity")
    if gone is not None:
        return [p for p in people if p["identity"] != gone]
    out, who = [], value("--identity")
    for p in people:
        if who is None or p["identity"] == who:
            look = value("--remove-condition")
            if look is not None:
                p = dict(p, conditions=[c for c in p["conditions"] if c != look])
            elif "--forget-learned" in argv:
                p = dict(p, learned=0)
        out.append(p)
    return out
