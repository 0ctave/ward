"""The attempt log shaped for the manager's Overview and Reliability pages.

Pure data in, plain words and numbers out: no GTK, nothing printed. The input is attempts.read()
rows; the pages only draw what comes back, so every sentence and count here is testable without a
display. Labels, advice and fixes for a failure come from reasons.py.

Two rules: a row where a setting told Ward not to look (reasons.NOT_TRIED: password-only places, the
first login, a remote session) is not an attempt and never counts as a failure; and counts come from
the last WINDOW attempts, so old failures do not haunt a new registration.
"""
from __future__ import annotations

import os
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import reasons
from .engine import policy

WINDOW = 50                 # attempts that count towards rates and causes
STRIP = 10                  # bars per place on Overview
FEW = 5                     # below this, say that it is too early to judge
SLOW_MS = 2000
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")     # not strftime: GTK switches the process to the user's locale


# ---- places ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Place:
    key: str
    title: str
    phrase: str             # completes "Unlocked …" and "Failed …"
    icon: str
    services: tuple         # PAM service names; the first one stands for its policy level


SCREEN_ICON, TERMINAL_ICON = "system-lock-screen-symbolic", "utilities-terminal-symbolic"
# one PAM service covers both the login and the lock screen on GNOME and COSMIC; KDE has two
SCREENS = (
    Place("gdm", "Login and lock screen", "at the login or lock screen", SCREEN_ICON, ("gdm-password",)),
    Place("cosmic", "Login and lock screen", "at the login or lock screen", SCREEN_ICON, ("cosmic-greeter",)),
    Place("sddm", "Login screen", "at the login screen", SCREEN_ICON, ("sddm",)),
    Place("lightdm", "Login screen", "at the login screen", SCREEN_ICON, ("lightdm",)),
    Place("greetd", "Login screen", "at the login screen", SCREEN_ICON, ("greetd",)),
    Place("kde", "Lock screen", "at the lock screen", SCREEN_ICON, ("kde",)),
)
SUDO = Place("sudo", "sudo in a terminal", "for sudo", TERMINAL_ICON, ("sudo", "sudo-i", "su", "su-l", "doas"))
ADMIN = Place("polkit", "Admin prompts", "at an admin prompt", "security-high-symbolic", ("polkit-1",))
CONSOLE = Place("console", "Text console login", "at a text console", TERMINAL_ICON, ("login",))
TEST = Place("test", "Test unlocks", "in a test", "camera-web-symbolic", ("",))
PLACES = SCREENS + (SUDO, ADMIN, CONSOLE, TEST)
_BY_SERVICE = {s: p for p in PLACES for s in p.services}


def place_of(service: str) -> Place:
    """The place a PAM service belongs to; an unknown service is a place of its own, under its name."""
    s = (service or "").lower()
    return _BY_SERVICE.get(s) or Place(s, s, f"for {s}", "system-run-symbolic", (s,))


def screens_here(pamd: Path | None = None, link: Path | None = None) -> list[Place]:
    """The login/lock screens this machine uses, so one that has no attempts yet is still listed.
    The enabled display manager decides; where the unit has no telling name (NixOS), the installed PAM
    services do. Reads directory entries only."""
    pamd = Path(pamd or os.environ.get("WARD_PAMD_DIR", "/etc/pam.d"))
    link = Path(link or "/etc/systemd/system/display-manager.service")
    try:
        unit = Path(os.readlink(link)).name.lower()
    except OSError:
        unit = ""
    found = [p for p in SCREENS if (pamd / p.services[0]).exists()]
    used = [p for p in SCREENS if p.key != "kde" and unit.startswith(p.key)]
    if not used:
        return found
    return used + [p for p in found if p.key == "kde" and used[0].key == "sddm"]


# ---- rows ------------------------------------------------------------------------------------

def of_user(rows: list[dict], user: str) -> list[dict]:
    """This login's rows (the log is shared by every login on the machine)."""
    return [r for r in rows if r.get("user") == user]


def tried(rows: list[dict]) -> list[dict]:
    """The rows where Ward really looked for a face."""
    return [r for r in rows if r.get("reason") not in reasons.NOT_TRIED]


def visits(rows: list[dict]) -> list[dict]:
    """The attempts at a real prompt: tried(), without the test unlocks (a test is not somewhere you unlock)."""
    return [r for r in tried(rows) if place_of(r["service"]) is not TEST]


def in_dark(r: dict) -> bool:
    return bool(r.get("dark")) or r.get("reason") == "dark"


def log_problem(path) -> str:
    """'unreadable' when the log is there but closed to this account (it is 0640, group adm or wheel)."""
    try:
        with open(path, "rb"):
            return ""
    except FileNotFoundError:
        return ""
    except OSError:
        return "unreadable"


def registered(rep: dict, people: list | None, rows: list[dict]) -> bool | None:
    """Has anyone registered a face for this login? None = cannot tell: the store is private and the log is silent."""
    if people is not None:
        return any(x.get("models") for x in people)
    if rep.get("identities"):
        return True
    faces = next((s for s in rep.get("sections", ()) if s.key == "faces"), None)
    if faces and any(i.level == "fail" and i.fix and i.fix[0] == "enroll" for i in faces.items):
        return False
    for r in reversed(rows):
        if r["accepted"]:
            return True
        if r["reason"] == "no-models":
            return False
    return None


def saved_store(rep: dict, people: list | None, rows: list[dict]) -> str:
    """The full name ("arcface:mbf") of what the saved faces were made with, when the recogniser in use
    cannot read them; else "". Without root the store is private: then the newest attempt says it, as the engine logged it."""
    if any(x.get("models") for x in people or ()) or rep.get("identities"):
        return ""
    have = rep.get("saved_for") or ""
    if not have and rows and rows[-1].get("reason") == "store":
        m = re.search(r"written with recogniser (\S+), config now uses ([^\s;]+)", rows[-1].get("detail") or "")
        have = m.group(1) if m and _kind(m.group(2)) == rep.get("recogniser", "dlib") else ""        # not when it was switched since
    return have


def _kind(name: str) -> str:
    return next((k for k in ("dlib", "arcface", "sface") if name.startswith(k)), "")


def saved_for(rep: dict, people: list | None, rows: list[dict]) -> str:
    """"dlib" | "arcface" | "sface": the recogniser behind `saved_store`, else "".
    It can be the one in use: then the faces were saved with another version of it."""
    return _kind(saved_store(rep, people, rows))


# ---- words -----------------------------------------------------------------------------------

def cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def count_of(n: int, thing: str) -> str:
    return f"{n} {thing}{'' if n == 1 else 's'}"


def stamp(r: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(r["time"]).replace(tzinfo=None)
    except (KeyError, TypeError, ValueError):
        return None


def day(r: dict, now: datetime) -> str:
    """'today', 'yesterday', '27 December', or '27 December 2025' outside this year."""
    t = stamp(r)
    if t is None:
        return "on an unknown day"
    n = (now.date() - t.date()).days
    if n in (0, 1):
        return ("today", "yesterday")[n]
    return f"{t.day} {MONTHS[t.month - 1]}" + ("" if t.year == now.year else f" {t.year}")


def when(r: dict, now: datetime) -> str:
    t = stamp(r)
    return f"{day(r, now)} at {t:%H:%M}" if t else "at an unknown time"


def ago(r: dict, now: datetime) -> str:
    """Like when(), but counted in minutes within the last hour."""
    t = stamp(r)
    if t is None:
        return when(r, now)
    m = int((now - t).total_seconds() // 60)
    if m < 0 or m >= 60:
        return when(r, now)
    return "just now" if m < 1 else f"{count_of(m, 'minute')} ago"


def outcome(r: dict) -> str:
    if r["accepted"]:
        return "unlocked"
    return reasons.label(r["reason"]) if r["reason"] in reasons.NOT_TRIED else f"failed, {reasons.label(r['reason'])}"


def strip_text(rows: list[dict], now: datetime, most: int = 5) -> str:
    """What a strip of bars shows, for a screen reader: the count, then the failures, newest first."""
    if not rows:
        return "No attempts yet"
    bad = [r for r in reversed(rows) if not r["accepted"]]
    text = f"{len(rows) - len(bad)} of the last {count_of(len(rows), 'attempt')} unlocked."
    if bad:
        text += " Failed " + ", ".join(when(r, now) for r in bad[:most])
        text += f" and {len(bad) - most} more." if len(bad) > most else "."
    return text


# ---- overview --------------------------------------------------------------------------------

@dataclass
class PlaceCard:
    place: Place
    password_only: bool     # no face can unlock here, by choice or because of how Ward is set up
    accepted: int
    attempts: int
    recent: list = field(default_factory=list)      # oldest first, at most STRIP
    lines: list = field(default_factory=list)


def place_cards(rows: list[dict], cfg: dict, screens: list[Place], now: datetime) -> list[PlaceCard]:
    """One card per place. Counts, bars and the last failure come from the last WINDOW attempts overall;
    the last unlock may be older, so a place you rarely use does not look untouched."""
    real = visits(rows)
    window = real[-WINDOW:]
    seen = [place_of(r["service"]) for r in real]
    order = list(dict.fromkeys([*screens, SUDO, ADMIN, *(p for p in PLACES if p in seen), *seen]))
    cards = []
    for p in order:
        mine = [r for r in window if place_of(r["service"]) == p]
        here = facts(cfg, p.services[0])
        c = PlaceCard(p, here.helpless, sum(r["accepted"] for r in mine), len(mine), mine[-STRIP:])
        if c.password_only:
            c.lines = ["Ward does not look for your face here." if here.level == "off" else
                       f"Only your password works: {'the strict level needs' if reasons.colour_needed(here.level) else 'your settings need'} a colour camera."]
        else:
            last = next((r for r in reversed(real) if r["accepted"] and place_of(r["service"]) == p), None)
            bad = next((r for r in reversed(mine) if not r["accepted"]), None)
            if last:
                c.lines.append(f"Last unlocked {ago(last, now)}")
            elif mine:
                c.lines.append("Not unlocked with your face yet")
            else:
                c.lines.append("No attempts yet")
            if bad:
                c.lines.append(f"Last failed {when(bad, now)}: {reasons.label(bad['reason'])}")
        cards.append(c)
    return cards


# ---- reliability -----------------------------------------------------------------------------

@dataclass
class Cause:
    reason: str
    title: str
    subtitle: str
    advice: str
    fixes: list
    rows: list              # newest first
    hopeless: bool = False  # no face can unlock at any of these places as Ward is set up


def facts(cfg: dict, service: str, dark: bool = False) -> reasons.Seen:
    """The facts advice depends on; the level is the one in force NOW, not the one that was logged."""
    cams, live, rec = (cfg.get(k) or {} for k in ("cameras", "liveness", "recognition"))
    # with no infrared camera the colour one recognises alone, so nothing has to agree with it
    return reasons.Seen(place_of(service).phrase, policy.level_for(cfg, service), dark, bool(cams.get("rgb")) or not cams.get("ir"),
                        bool(rec.get("require_rgb_match")), bool(live.get("motion", True)), reasons.strong_check(cfg))


def seen(r: dict, cfg: dict) -> reasons.Seen:
    return facts(cfg, r["service"], in_dark(r))


def causes(rows: list[dict], cfg: dict, now: datetime) -> list[Cause]:
    """Why the attempts in `rows` failed, most common first (the most recent first on a tie)."""
    by: dict[str, list] = {}
    for r in reversed(rows):
        if not r["accepted"]:
            by.setdefault(r["reason"], []).append(r)
    out = []
    for why, mine in sorted(by.items(), key=lambda kv: -len(kv[1])):
        where = [seen(r, cfg) for r in mine]
        out.append(Cause(why, cap(reasons.label(why)), f"{cap(times(len(mine)))}, last {when(mine[0], now)}",
                         reasons.advice(why, where), reasons.fixes(why, cfg, where), mine, all(s.helpless for s in where)))
    return out


def where_text(r: dict, now: datetime) -> str:
    """'Today at 08:12, for sudo, in the dark'"""
    return f"{cap(when(r, now))}, {place_of(r['service']).phrase}" + (", in the dark" if in_dark(r) else "")


def happened(rows: list[dict], now: datetime, most: int = 6) -> str:
    """One line per failure, newest first; the rest as a count."""
    out = [where_text(r, now) for r in rows[:most]]
    if len(rows) > most:
        out.append(f"and {len(rows) - most} more, listed in All attempts")
    return "\n".join(out)


def median_s(rows: list[dict]) -> float | None:
    ms = [r["ms"] for r in rows if r["accepted"] and r.get("ms") is not None]
    return statistics.median(ms) / 1000 if ms else None


def headline(rows: list[dict]) -> tuple[str, str]:
    """(title, sentence) for the summary card."""
    n, ok = len(rows), sum(r["accepted"] for r in rows)
    if not n:
        return "No attempts yet", "Lock your screen and unlock it with your face, or use Test unlock."
    title = f"{ok} of {count_of(n, 'attempt')} unlocked with your face"
    bad, s = n - ok, median_s(rows)
    text = "" if not bad else "It asked for your password instead. " if n == 1 else \
        f"The other {'time' if bad == 1 else f'{bad} times'} it asked for your password. " if ok else "Each time it asked for your password. "
    text += f"A normal unlock takes {s:.1f} seconds. " if s is not None else ""
    text += "That is too few attempts to judge yet." if n < FEW else ""
    return title, text.strip()


@dataclass
class Rate:
    title: str
    icon: str
    accepted: int
    attempts: int
    note: str = ""

    @property
    def fraction(self) -> float:
        return self.accepted / self.attempts

    @property
    def text(self) -> str:
        return f"{self.accepted} of {self.attempts}"


def rates(rows: list[dict], cfg: dict) -> list[Rate]:
    """How often it unlocked, by light and then by place. Only groups that have attempts."""
    def rate(title, icon, mine, note=""):
        return [Rate(title, icon, sum(r["accepted"] for r in mine), len(mine), note)] if mine else []
    dark = [r for r in rows if in_dark(r)]
    lit = list(dict.fromkeys(s.place for s in (seen(r, cfg) for r in dark if not r["accepted"]) if s.needs_colour and not s.helpless))
    out = rate("With light", "weather-clear-symbolic", [r for r in rows if not in_dark(r)])
    out += rate("In the dark", "weather-clear-night-symbolic", dark,
                cap(f"{' and '.join(lit)}, turn on a light: the colour camera is needed too.") if lit else "")
    here = [place_of(r["service"]) for r in rows]
    for p in dict.fromkeys([*(p for p in PLACES if p in here), *here]):
        out += rate(p.title, p.icon, [r for r in rows if place_of(r["service"]) == p])
    return out


def notes(rows: list[dict], cfg: dict) -> list[tuple[str, str, reasons.Fix | None]]:
    """(title, detail, fix) for patterns that no single cause shows: the dark, and slow unlocks."""
    out = []
    # only places where the dark can work at all: strict places need the colour camera
    fair = [r for r in rows if not (seen(r, cfg).helpless or seen(r, cfg).needs_colour)]
    dark, day_ = [r for r in fair if in_dark(r)], [r for r in fair if not in_dark(r)]
    if len(dark) >= 3 and day_ and (cfg.get("cameras") or {}).get("ir"):
        rd, rl = (sum(r["accepted"] for r in g) / len(g) for g in (dark, day_))
        if rd < 0.7 <= rl:
            out.append(("It fails more often in the dark", "Check that Ward can control the infrared light, then register again.",
                        reasons.Fix(("emitter", "probe"), "Check the light", "", "")))
    s = median_s(rows)
    if s is not None and s * 1000 > SLOW_MS:
        out.append(("Unlocking is slow", "Power saving mode is a common cause. Keeping face unlock ready, in Settings, saves about a second.", None))
    return out


# ---- all attempts ----------------------------------------------------------------------------

def by_day(rows: list[dict], now: datetime) -> list[tuple[str, list[dict]]]:
    """[(day, rows)] newest first, for the plain list. Each day once, even when the clock was set back."""
    out: dict[str, list[dict]] = {}
    for r in reversed(rows):
        out.setdefault(cap(day(r, now)), []).append(r)
    return list(out.items())


def attempt_text(r: dict) -> tuple[str, str]:
    """(title, subtitle) of one attempt in the list."""
    where, t = place_of(r["service"]).phrase, stamp(r)
    if r["accepted"]:
        title = f"Unlocked {where}" + (f" as {r['who']}" if r.get("who") else "")
    elif r["reason"] in reasons.NOT_TRIED:
        title = f"Not tried {where}: {reasons.label(r['reason'])}"
    else:
        title = f"Failed {where}: {reasons.label(r['reason'])}"
    parts = [f"{t:%H:%M}" if t else "", f"{r['ms'] / 1000:.1f} seconds" if r.get("ms") and r["reason"] not in reasons.NOT_TRIED else "",
             "in the dark" if in_dark(r) else ""]
    return title, ", ".join(x for x in parts if x)


VOTER = {"cross": "infrared and colour pictures agree", "motion": "movement", "shadow": "infrared light check",
         "cnn": "photo check", "active_ir": "infrared light pattern"}
VERDICTS = {"PASS": "yes", "FAIL": "no", "ABSTAIN": "could not tell"}


def readings(r: dict) -> str:
    """What the cameras measured, for the curious: match distances and each real-face check."""
    m = [f"{name} {r[k]:.2f}" for k, name in (("ir", "infrared"), ("rgb", "colour")) if r.get(k) is not None]
    out = ["Face match (lower is closer): " + ", ".join(m)] if m else []
    for v in r.get("votes", ()):
        name, _, res = v.partition(":")
        out.append(f"{cap(VOTER.get(name, name))}: {VERDICTS.get(res, res.lower())}")
    return "\n".join(out)
