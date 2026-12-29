"""What the app's Settings page shows for a config, and what a click on it turns into.

No GTK here, so all of it is unit-tested. Two halves:

* **Views and changes.** `levels_view`, `admin_view`, `places_view`, `everyday_view` turn a config
  into words and control states; `pick_level`, `admin_set`, `lowered` turn a click into the keys to
  write. The words describe what `engine/policy.py` really decides on THIS computer's cameras
  (`tests/test_appsettings.py` checks them against that code).
* **`Changes`**, the queue of writes. Every change saves at once as `ward tune key=value …`, one
  command at a time: clicks made while a command (or its admin prompt) is still open are merged into
  the next write, and a refused prompt drops the whole queue so every control goes back.

Keys are the ones `ward tune` takes: `policy` (the main level), `security.policy_sudo`, …, plus the
pseudo-key `daemon` ("true"/"false"), which becomes `ward daemon enable|disable`.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field

from .engine import config as cfgmod, policy as polmod

SUDO, POLKIT = "security.policy_sudo", "security.policy_polkit"
LOGIN, UNLOCK = "security.policy_login", "security.policy_unlock"
ADMIN = (SUDO, POLKIT)
TTY = "behaviour.tty_login"
SKIP, LEARN, NOTIFY = "behaviour.skip_login", "behaviour.learn", "behaviour.notify"
DAEMON = "daemon"
# one PAM service per key, to ask policy.level_for() what really applies there
SERVICE = {SUDO: "sudo", POLKIT: "polkit-1", LOGIN: "login", UNLOCK: "gdm-password"}
RANK = {"convenience": 0, "balanced": 1, "strict": 2, "off": 3}
NAMES = {"convenience": "Convenience", "balanced": "Balanced", "strict": "Strict", "off": "Password only"}
FOLLOW = "As picked above"
LEVEL_OPTIONS = [("", FOLLOW)] + [(lv, NAMES[lv]) for lv in polmod.LEVELS]
CONSOLE_OPTIONS = [("false", "Password only"), ("true", "Same as login")]
NOTIFY_OPTIONS = [("accept", "After unlocks"), ("all", "After every attempt"), ("off", "Never")]
SWITCH_TITLE = {SKIP: "Use the password for the first login", LEARN: "Learn from unlocks", DAEMON: "Keep face unlock ready"}


# ---- reading a config
def readable(cfg: dict) -> bool:
    """False for the empty stand-in the app uses when config.toml could not be parsed."""
    return bool(cfg) and "cameras" in cfg and "liveness" in cfg


def raw(cfg: dict, key: str) -> str:
    """The stored value of `key`, spelled the way `ward tune` takes it."""
    if key == DAEMON:
        return "true" if cfg.get("_daemon") else "false"
    section, name = ("security", "policy") if key == "policy" else key.split(".")
    v = cfg.get(section, {}).get(name, cfgmod.DEFAULTS[section][name])
    return ("true" if v else "false") if isinstance(cfgmod.DEFAULTS[section][name], bool) else str(v or "")


def overlay(cfg: dict, changes: dict) -> dict:
    """`cfg` with `changes` applied the way `ward tune` would; the original is untouched."""
    out = copy.deepcopy(cfg)
    for k, v in changes.items():
        if k == DAEMON:
            out["_daemon"] = v == "true"; continue
        k = "security.policy" if k == "policy" else k
        out.setdefault(k.split(".")[0], {})
        cfgmod.set_key(out, k, v)
    return out


def level(cfg: dict, key: str = "") -> str:
    """The level that applies: the main one, or the one at the place behind `key`."""
    return polmod.level_for(cfg, SERVICE.get(key, ""))


# ---- the main question: how careful?
def capabilities(cfg: dict) -> dict:
    """What this computer can check. ir/rgb None = no camera configured yet, so nothing is claimed."""
    from .engine.auth import Engine                    # what the engine itself uses to enable a check
    from .engine.liveness import antispoof_cnn
    cams, live = cfg.get("cameras", {}), cfg.get("liveness", {})
    ir, rgb = bool(cams.get("ir")), bool(cams.get("rgb"))
    known = ir or rgb
    shadow = Engine._shadow_enabled(live)
    active = Engine._active_ir_enabled(live)
    cnn = bool(live.get("antispoof_cnn", True)) and antispoof_cnn.available()
    return {"ir": ir if known else None, "rgb": rgb if known else None,
            "strong": (cnn and rgb) or ((shadow or active) and ir) if known else True,
            "checks": (not known or bool(live.get("motion", True)) or (cnn and rgb) or ((shadow or active) and ir)
                       or (bool(live.get("cross_spectrum", True)) and ir and rgb)),
            "check_required": bool(live.get("require_liveness_when_available", True)),
            "both_always": bool(cfg.get("recognition", {}).get("require_rgb_match", False))}


def can_unlock(lvl: str, caps: dict) -> bool:
    """Can a face ever be accepted at this level with these cameras?"""
    if lvl == "off":
        return False
    needs_rgb = caps["ir"] and (caps["both_always"] or polmod.PRESETS[lvl]["require_rgb_match"])
    if needs_rgb and not caps["rgb"]:
        return False
    return caps["strong"] or not polmod.PRESETS[lvl]["need_strong_voter"]


NEVER = "so you will always type your password"
DARK = "In the dark, expect to type your password."


def level_text(lvl: str, caps: dict) -> str:
    """One or two plain sentences saying what `lvl` does on this computer."""
    ir, rgb = caps["ir"], caps["rgb"]
    two = ir is None or (ir and rgb)
    if not can_unlock(lvl, caps):
        if ir and not rgb:
            return f"Needs a colour camera, which this computer does not have, {NEVER}."
        return f"Needs a stronger check against photos, which is not available here, {NEVER}."
    if lvl == "strict":
        if two:
            return f"Both cameras must agree on a closer match, with a stronger check against photos. {DARK}"
        return f"Needs a closer match and a stronger check against photos. {DARK}"
    if two and caps["both_always"]:                   # recognition.require_rgb_match, set by hand
        return f"Both cameras must agree, because the configuration file asks for it. {DARK}"
    if lvl == "balanced":
        if ir is None:
            return "The colour camera must agree when it sees you well. Works in the dark with an infrared camera."
        if two:
            return "The colour camera must agree when it sees you well. Works in the dark with the infrared camera."
        return "Works the same as Convenience here, because this computer has one camera." + ("" if ir else f" {DARK}")
    who = "One camera recognising you is enough" if two else "The camera recognising you is enough"
    if not caps["checks"]:
        return f"{who}. No check that you are really there is turned on."
    return who + (", with one check that you are really there." if caps["check_required"]
                  else ", with a check that you are really there when one is possible.")


def levels_view(cfg: dict) -> list[dict]:
    caps, now = capabilities(cfg), level(cfg)
    return [{"level": lv, "title": NAMES[lv], "text": level_text(lv, caps), "active": lv == now}
            for lv in ("convenience", "balanced", "strict")]


def levels_hint(cfg: dict, waiting: bool = False) -> str:
    if waiting:                                       # stays as long as it is true, unlike a toast
        return "Not saved yet: another command is still running. What you picked here is saved when it ends."
    if level(cfg) == "off":                           # `ward tune policy off`
        return "Face unlock is set to password only, except where chosen below. Pick a level to use your face again."
    return "Whatever you pick, your password always works."


def pick_level(cfg: dict, lvl: str) -> dict:
    """Changes for picking a main level. Exceptions are never touched. If administrator actions are
    strict only because the main level was, they are pinned to strict in the same write: a lighter
    main level must not quietly lower them."""
    out = {"policy": lvl}
    if RANK[level(cfg)] >= RANK["strict"] > RANK[lvl]:
        out.update({k: "strict" for k in ADMIN if not raw(cfg, k)})
    return out


# ---- administrator actions
ADMIN_WORD = {SUDO: "sudo", POLKIT: "system prompts"}


def _low(lvl: str) -> str:
    return NAMES[lvl].lower()


def admin_view(cfg: dict) -> dict:
    """{'on', 'sensitive', 'text'} for "Always strict for administrator actions". On = both places
    are at least strict (password only counts: it is stricter still)."""
    lv = {k: level(cfg, k) for k in ADMIN}
    main = level(cfg)
    if all(RANK[x] >= RANK["strict"] for x in lv.values()):
        if set(lv.values()) == {"off"}:
            return {"on": True, "sensitive": False, "text": "sudo and system prompts are password only, which is stricter still"}
        text = "sudo and system prompts" if lv[SUDO] == lv[POLKIT] else \
            f"sudo is {_low(lv[SUDO])}, system prompts are {_low(lv[POLKIT])}"
        if not can_unlock("strict", capabilities(cfg)):
            text += f". This computer cannot meet strict, {NEVER} there"
        if main == "strict":
            return {"on": True, "sensitive": False, "text": f"{text}. Already covered by the level above"}
        return {"on": True, "sensitive": main != "off", "text": text}
    if lv[SUDO] == lv[POLKIT]:
        return {"on": False, "sensitive": True, "text": f"sudo and system prompts are {_low(lv[SUDO])} now"}
    return {"on": False, "sensitive": True, "text": f"sudo is {_low(lv[SUDO])}, system prompts are {_low(lv[POLKIT])}"}


def admin_set(cfg: dict, on: bool) -> dict:
    """On: strict wherever it is lighter (password only stays). Off: back to the main level."""
    if on:
        return {k: "strict" for k in ADMIN if RANK[level(cfg, k)] < RANK["strict"] or (level(cfg, k) == "strict" and not raw(cfg, k))}
    return {k: "" for k in ADMIN if level(cfg, k) == "strict" and raw(cfg, k)}


def lowered(cfg: dict, changes: dict) -> dict:
    """Administrator places `changes` would take below strict → the level they would get."""
    after = overlay(cfg, changes)
    return {k: level(after, k) for k in ADMIN
            if RANK[level(cfg, k)] >= RANK["strict"] > RANK[level(after, k)]}


EXPOSES = {SUDO: "run any command as administrator", POLKIT: "install software and change system settings"}


def loosest(levels: dict) -> str:
    return min(levels.values(), key=RANK.__getitem__)


def lower_again(cfg: dict, changes: dict, agreed: dict) -> dict:
    """Settings can move while the question is open (a prompt refused behind it, another tool). {} when
    `changes` still means what was `agreed`; else what it would do now, to be asked again."""
    after = overlay(cfg, changes)
    now = {**{k: level(after, k) for k in agreed}, **lowered(cfg, changes)}
    return {} if all(k in agreed and RANK[v] >= RANK[agreed[k]] for k, v in now.items()) else now


def lower_question(low: dict, cfg: dict) -> tuple[str, str]:
    """(heading, body) of the confirmation for `lowered(...)`: what it opens up, in plain words."""
    lv = _low(loosest(low))
    was = {level(cfg, k) for k in low}
    instead = f" instead of {_low(was.pop())}" if len(was) == 1 and lv not in {_low(w) for w in was} else ""
    if len(low) == 2:
        subject = "Sudo and system prompts"
    else:
        w = ADMIN_WORD[next(iter(low))]; subject = w[0].upper() + w[1:]
    return ("Use a lighter check for administrator actions?",
            f"{subject} would be {lv}{instead}. At that level a printed photo of you may be enough, and "
            f"whoever holds it could {' and '.join(EXPOSES[k] for k in low)} without your password. "
            "Your own password keeps working either way.")


# ---- each place
def _option(options, value: str, fallback: int) -> int:
    return next((i for i, (v, _l) in enumerate(options) if v == value), fallback)


def places_view(cfg: dict) -> list[dict]:
    """Rows of "Choose for each place": id, title, text, keys written, options, selected index.
    Login and lock share a row while they agree. GNOME uses ONE service (gdm-password, the unlock
    key) for both, so two rows only appear when another tool has set them apart."""
    def row(rid, title, text, *keys):
        v = raw(cfg, keys[0])
        now = NAMES[level(cfg, keys[0])]
        sub = f"{text}. {now} now" if text and not v else text or (f"{now} now" if not v else "")
        return {"id": rid, "title": title, "text": sub, "keys": keys, "options": LEVEL_OPTIONS,
                "selected": _option(LEVEL_OPTIONS, v, _option(LEVEL_OPTIONS, "balanced", 0))}   # level_for reads junk as balanced
    if raw(cfg, LOGIN) == raw(cfg, UNLOCK):
        out = [row("login", "Login and lock screen", "", LOGIN, UNLOCK)]
    else:
        out = [row("login", "Login screen", "SDDM, LightDM and greetd", LOGIN),
               row("unlock", "Lock screen", "Also GNOME's login screen", UNLOCK)]
    out += [row("sudo", "Terminal commands with sudo", "", SUDO), row("polkit", "System prompts", "", POLKIT)]
    on = raw(cfg, TTY) == "true"
    out.append({"id": "tty", "title": "Text consoles", "keys": (TTY,), "options": CONSOLE_OPTIONS, "selected": int(on),
                "text": "Logins on Ctrl+Alt+F3" + (f". {NAMES[level(cfg, LOGIN)]} now" if on else "")})
    return out


def exceptions_text(cfg: dict) -> str:
    """The folded row's subtitle: every place that does not simply follow what the page shows above."""
    main, bits = level(cfg), []
    skip = ADMIN if admin_view(cfg)["on"] and all(level(cfg, k) == "strict" for k in ADMIN) else ()
    plural = {"login": "Login and lock screen", "unlock": "The lock screen", "sudo": "Sudo", "polkit": "System prompts"}
    many = {"polkit"}
    split = raw(cfg, LOGIN) != raw(cfg, UNLOCK)
    for r in places_view(cfg):
        if r["id"] == "tty":
            if raw(cfg, TTY) != "true" and main != "off":
                bits.append("Text consoles are password only.")
            continue
        k = r["keys"][0]
        if k in skip or not raw(cfg, k):
            continue
        name = "The login screen" if r["id"] == "login" and split else plural[r["id"]]
        lv = level(cfg, k)
        verb = ("stay" if lv == main else "are") if r["id"] in many or (r["id"] == "login" and not split) else ("stays" if lv == main else "is")
        bits.append(f"{name} {verb} {_low(lv)}.")
    return " ".join(bits or ["No exceptions."]) + " Open to change any place."


# ---- everyday switches
def everyday_view(cfg: dict) -> dict:
    """{key: (title, text, value)} for the switches; notify's value is an index into NOTIFY_OPTIONS."""
    used = [level(cfg)] + [level(cfg, k) for k in SERVICE]
    idle = all(RANK[x] >= RANK["strict"] for x in used)
    return {
        SKIP: (SWITCH_TITLE[SKIP], "It also unlocks your saved passwords (the keyring)", raw(cfg, SKIP) == "true"),
        DAEMON: (SWITCH_TITLE[DAEMON], "Starts about 1 second sooner and uses about 150 MB of memory", raw(cfg, DAEMON) == "true"),
        LEARN: (SWITCH_TITLE[LEARN], "Nothing is learned while every place is strict or password only" if idle else
                "Adds a view after a confident unlock, except where the level is strict", raw(cfg, LEARN) == "true"),
        NOTIFY: ("Desktop notification", "", _option(NOTIFY_OPTIONS, raw(cfg, NOTIFY), 0)),
    }


def keyring_view(items) -> dict:
    """{'state': on|off|unknown, 'text'} from the health report's items about the keyring."""
    it = next((i for i in items if "keyring" in i.text and "commented out" not in i.text), None)
    text = "Keeps a sealed copy of your login password on this computer"
    if it is None or "needs root" in it.text or "skip_login" in it.text:
        return {"state": "unknown", "text": text}
    if "native module" in it.text:                    # the password could be stored but never handed over
        return {"state": "unknown", "text": "Needs Ward's own login module, which is not installed. Run the installer again."}
    if "sealed with the TPM" in it.text:
        return {"state": "on", "text": "On, but adds 2 to 4 seconds to each login. Turn it on again to make it instant."}
    if it.level == "ok":
        return {"state": "on", "text": "On. " + text}
    return {"state": "off", "text": text}


# ---- saying what changed
def describe(cfg: dict, changes: dict) -> str:
    """Short sentence for the toast: what `changes` did, with `cfg` = the config before them."""
    after = overlay(cfg, changes)
    left, bits = dict(changes), []
    if "policy" in left:
        lv = left.pop("policy")
        pinned = [k for k in ADMIN if k in left and lv in ("convenience", "balanced")]
        bits.append(f"Main level: {_low(lv if lv in NAMES else 'balanced')}")
        if pinned and all(left[k] == "strict" for k in pinned):
            bits.append("administrator actions stay strict")
            for k in pinned:
                left.pop(k)
    if all(k in left for k in ADMIN) and left[SUDO] == left[POLKIT]:
        v = left.pop(SUDO); left.pop(POLKIT)
        bits.append("Administrator actions: " + (_low(v) if v in NAMES else f"{_low(level(after, SUDO))}, as picked above"))
    if LOGIN in left and UNLOCK in left and left[LOGIN] == left[UNLOCK]:
        v = left.pop(UNLOCK); left.pop(LOGIN)
        bits.append("Login and lock screen: " + (_low(v) if v in NAMES else f"{_low(level(after, LOGIN))}, as picked above"))
    names = {LOGIN: "Login screen", UNLOCK: "Lock screen", SUDO: "Sudo", POLKIT: "System prompts"}
    for k, v in left.items():
        if k in names:
            bits.append(f"{names[k]}: " + (_low(v) if v in NAMES else f"{_low(level(after, k))}, as picked above"))
        elif k == TTY:
            bits.append("Text consoles: " + ("same as login" if v == "true" else "password only"))
        elif k == NOTIFY:
            bits.append("Desktop notification: " + NOTIFY_OPTIONS[_option(NOTIFY_OPTIONS, v, 0)][1].lower())
        elif k in SWITCH_TITLE:
            bits.append(f"{SWITCH_TITLE[k]}: {'on' if v == 'true' else 'off'}")
    return "; ".join(bits)


# ---- the queue of writes
@dataclass
class Job:
    argv: list
    changes: dict = field(default_factory=dict)        # {} for a one-off command
    before: dict = field(default_factory=dict)         # the values Undo writes back
    text: str = ""
    undo: bool = False                                 # this write IS an undo
    stdin: str | None = field(default=None, repr=False)   # may be a password
    people: bool = False                               # it changes the face store: re-read it after


class Changes:
    """One write at a time. `shown()` is what the controls must display at any moment."""

    def __init__(self):
        self.cfg: dict = {}
        self.pending: dict = {}
        self.running: Job | None = None
        self._ops: list = []                           # (changes, undo) of the clicks behind `pending`
        self._jobs: list[Job] = []
        self._ended = self._seen = 0.0                 # when our last command ended / the newest report began

    # -- reports
    def report(self, cfg: dict, began: float | None = None) -> None:
        """A newly read config; `began` = time.monotonic() when that read started. Reads run in threads
        and can end in any order, so one that began before our last command ended (or before a newer
        read) is ignored: it could show a level that is no longer the one in force. While a command
        runs, nothing is taken either. Nothing is lost: the page reads again after every command."""
        began = time.monotonic() if began is None else began
        if self.cfg and (self.running is not None or began < max(self._ended, self._seen)):
            return
        self._seen = began; self.cfg = cfg

    def shown(self) -> dict:
        return overlay(self.cfg, {**(self.running.changes if self.running else {}), **self.pending})

    @property
    def unsaved(self) -> bool:
        return bool(self.pending or self._jobs)

    # -- wishes
    def want(self, changes: dict, undo: bool = False) -> bool:
        """Ask for `changes`. Values already saved (or being saved) are dropped; True = work to do."""
        going = self.running.changes if self.running else {}
        for k, v in changes.items():
            if v == going.get(k, raw(self.cfg, k)):
                self.pending.pop(k, None)
            else:
                self.pending[k] = v
        self._ops = [o for o in [*self._ops, (dict(changes), undo)] if any(self.pending.get(k) == v for k, v in o[0].items())]
        return bool(self.pending)

    def add(self, argv: list, text: str, stdin: str | None = None, people: bool = False) -> None:
        """A one-off command (the keyring, removing a look) that waits its turn; it has no Undo."""
        self._jobs.append(Job(list(argv), text=text, stdin=stdin, people=people))

    # -- running
    def next(self) -> Job | None:
        """The next command to run, or None. It is `running` until `done()`."""
        if self.running is not None:
            return None
        tune = {k: v for k, v in self.pending.items() if k != DAEMON}
        if tune:
            send, argv = tune, ["tune", *(f"{k}={v}" for k, v in tune.items())]
        elif self.pending:
            send, argv = dict(self.pending), ["daemon", "enable" if self.pending[DAEMON] == "true" else "disable"]
        elif self._jobs:
            self.running = self._jobs.pop(0); return self.running
        else:
            return None
        ops = [o for o in self._ops if any(k in send for k in o[0])]
        self._ops = [o for o in self._ops if o not in ops]
        self.pending = {k: v for k, v in self.pending.items() if k not in send}
        text = describe(self.cfg, send) if len(ops) < 2 else f"{len(ops)} changes"
        self.running = Job(argv, send, {k: raw(self.cfg, k) for k in send}, text, undo=bool(ops) and all(o[1] for o in ops))
        return self.running

    def done(self, rc: int) -> Job | None:
        """The running command ended. Success: its values are the saved ones. Otherwise the old values
        stand until the config is read again, and everything still waiting is dropped too: after a
        refused admin prompt the next write would only open another one."""
        job, self.running = self.running, None
        if job is None:
            return None
        self._ended = time.monotonic()
        if rc == 0:
            self.cfg = overlay(self.cfg, job.changes)
        else:
            self.pending, self._ops, self._jobs = {}, [], []
        return job
