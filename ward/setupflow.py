"""What the setup wizard and the Advanced page say and do, without GTK (so it is unit-tested).

`SetupFlow` is the wizard's state machine over `app.setup_steps`: which check runs next, what a
finished command means, and `view()`, the plain description of the page to draw. The window
(`app_window.App._wiz_*`) runs the commands and draws the view; it decides nothing itself.
`advanced_parts` is the same idea for the Advanced page: one line of state per part of Ward, and
the actions that make sense on this machine.
"""
from __future__ import annotations

from . import health
from .app import setup_steps

STAGES = ("Prepare", "Your face", "Turn on")
CAMERAS = {"A": "Infrared and colour", "B": "Infrared only", "C": "Colour only"}
RECOGNISERS = {"dlib": "dlib", "arcface": "ArcFace", "sface": "SFace"}
SFACE_MB = 37                            # recognise.SFACE_SIZE_MB, without loading OpenCV here (tested)
PASSWORD_NOTE = "Your password always works, during setup and after it."
LICENCE_URL = "https://github.com/deepinsight/insightface#license"
SEE_OUTPUT = "The command output says why."
NOT_ON = "The login settings did not change, so your password is still what logs you in. The command output says more."
DENIED = (126, 127)                  # pkexec: the prompt was closed / not authorised


def problem(key: str, rc: int, out: str = "") -> str:
    """Why a step failed, in words that say what to do. `out` is what the command printed; anything
    not recognised points at that output, which the window opens for a failure."""
    text = out.lower()
    if key == "recogniser":              # its own errors only: a download can "time out" too
        if "checksum mismatch" in text:
            return "The downloaded file was damaged or has changed. Try again later."
        if any(s in text for s in ("urlopen", "timed out", "connection", "incompleteread", "http error")):
            return "The download did not finish. Check the internet connection and try again."
    for sign, words in (
            ("not installed: run sudo", "Ward itself is not installed on this computer yet. Run its installer first."),
            ("no camera found", "Plug in a camera, or check that yours is not switched off by a key, a slider or the firmware settings."),
            ("no configured camera is connected", "The camera is not connected. Plug it in, or go back and check again."),
            ("no face in", "Ward could not see your face. Sit in front of the camera, a little closer."),
            ("no pose produced a model", "Ward could not see your face well enough, so nothing was saved. Sit a little closer, with more light."),
            ("(busy", "Another app may be using the camera. Close it and try again."),
            ("camera open timed out", "The camera did not answer. Close other apps that use it and try again."),
            ("not the current login password", "That is not your login password."),
            ("root disk is not encrypted", "This computer's disk is not encrypted, so a stored password could be read from it. Ward leaves it out."),
            ("systemd-creds is missing", "This system is too old to store the password safely."),
            ("second-factor", "Login on this computer asks for a second factor, and face unlock would skip it. Ward changed nothing."),
            ("authselect", "Login settings on this computer are managed by authselect. The command output says what to do."),
            ("no shared pam auth stack", "On this system, face unlock is turned on in the system configuration, not from Ward.")):
        if sign in text:
            return words
    return SEE_OUTPUT


def owner_face(people: list[dict] | None, profile: str | None) -> str:
    """unknown (list not read yet) | none | partial (a camera has no models of the owner) | ok"""
    if people is None:
        return "unknown"
    models = next((p.get("models") or {} for p in people if p.get("owner")), {})
    if not models:
        return "none"
    need = {"A": ("ir", "rgb"), "B": ("ir",), "C": ("rgb",)}.get(profile or "", ())
    return "ok" if all(models.get(s) for s in need) else "partial"


def keyring_state(report: dict) -> str:
    """on | off | unknown (needs administrator rights to tell) | unavailable (no native module).
    `report["native"]` False = the password could be stored, but would never reach the keyring."""
    if report.get("native") is False:
        return "unavailable"
    st = health.keyring_state(i for s in report.get("sections", []) if s.key == "access" for i in s.items)
    return {"slow": "on", "first-login": "off", "no-module": "unavailable"}.get(st, st)


class SetupFlow:
    """One run through the wizard. The window calls `next_check` / `begin` / `finish` around each
    command and draws `view()`. A flow left half-way is kept and `resume`d."""

    def __init__(self, report: dict | None, people: list[dict] | None = None):
        self.rep = dict(report or {})
        self.people = people
        self.status: dict[str, str] = {}   # ok | none (nothing to do on this machine) | failed | denied
        self.why: dict[str, str] = {}      # one sentence for a failed step
        self.running = ""                  # a step key, or "people" / "test"
        self.stage = 0
        self.finished = False
        self.prompted = False              # an administrator command ran: another one now asks nothing
        self.consent = False               # agreed to download ArcFace
        self.again: set[str] = set()       # satisfied checks the user asked to run again
        self.unreadable = False            # saved faces exist but cannot be used with this recogniser

    # ---- state
    @property
    def steps(self) -> list[dict]:
        return setup_steps(self.rep)

    def step(self, key: str) -> dict:
        return next((s for s in self.steps if s["key"] == key), {})

    def state(self, key: str) -> str:
        if key in self.status:
            return self.status[key]
        return "ok" if self.step(key).get("satisfied") and key not in self.again else ""

    def commands(self, key: str) -> list[list[str]]:
        s = self.step(key)
        return [a for a in (s.get("argv"), s.get("then_argv")) if a]

    def next_check(self) -> str:
        """The check to run now, or "" when Prepare waits for the user or has nothing left to do.
        The photo check is never turned on unasked: it is on by default, so off was somebody's choice."""
        for s in self.steps:
            key = s["key"]
            if s["stage"] or key == "antispoof":
                continue
            st = self.state(key)
            if st == "denied" or (st == "failed" and not s.get("optional")):
                return ""
            if st:
                continue
            return "" if key == "recogniser" and not self.consent else key
        return ""

    def prepared(self) -> bool:
        return all(self.state(s["key"]) == "ok" or (s.get("optional") and self.state(s["key"]) not in ("", "denied"))
                   for s in self.steps if s["stage"] == 0 and s["key"] != "antispoof")

    def face(self) -> str:
        return "ok" if self.status.get("register") == "ok" else owner_face(self.people, self.rep.get("profile"))

    def power(self) -> str:
        """on | old (wired in by an older version) | off | system (only the OS configuration can do it).
        What the login files say (`rep["pam"]`) wins over the exit code of the command that edited them."""
        if self.rep.get("pam") is not False and self.state("pam") == "ok":
            return "on"
        if self.rep.get("shared_stack") is False:
            return "system"
        return "old" if self.rep.get("pam") else "off"

    def _recogniser(self) -> str:
        return ((self.rep.get("cfg") or {}).get("recognition") or {}).get("recogniser", "dlib")

    # ---- events
    def go(self, stage: int) -> None:
        """Move to a stage. Failures of the later stages are left behind: their page starts fresh."""
        self.stage = stage
        for k in ("people", "register", "keyring", "pam"):
            if self.status.get(k) in ("failed", "denied"):
                self.status.pop(k); self.why.pop(k, None)

    def begin(self, key: str) -> None:
        self.running = key
        self.status.pop(key, None); self.why.pop(key, None)

    def finish(self, key: str, rc: int, out: str = "") -> bool:
        """Record a finished command; True when its output should be opened (a failure that needs it)."""
        self.running = ""
        if rc in DENIED:
            self.status[key] = "denied"; return False
        self.prompted = True
        if rc == 0 and key == "pam" and self.rep.get("pam") is False:      # it said yes, the login files say no
            self.status[key] = "failed"; self.why[key] = NOT_ON
            return True
        if rc == 0:
            self.status[key] = "ok"; self.again.discard(key)
            if key == "register":
                self.go(2)
            elif key == "pam":
                self.finished = True
            return False
        if key == "emitter" and (rc == 2 or "ir mean:" in out.lower()):     # measured, and there is nothing Ward can use
            self.status[key] = "none"; self.again.discard(key)
            self.why[key] = ("Ward cannot switch it, so it stays as it is. Unlocking in the dark can still work."
                             if rc == 2 else "It could not be timed well enough for the extra check.")
            return False
        self.status[key] = "failed"; self.why[key] = problem(key, rc, out)
        if key == "test" and self.why[key] == SEE_OUTPUT:                  # not recognised: its own row says so
            self.why.pop(key); return False
        if key == "register" and self.why[key] == SEE_OUTPUT and "nothing changed" in out:                 # cancelled: no mystery
            self.why[key] = "Registration stopped before the end, so nothing was saved. A face registered before is still there."
            return False
        return self.why[key] == SEE_OUTPUT

    def got_people(self, rc: int, people: list[dict] | None, out: str = "") -> None:
        """The answer to `ward models --json`. Only the store's own refusal ("model store was written
        with recogniser …") means the saved faces are unusable: any other failure says nothing about
        them, so registering (which replaces them) is not offered."""
        self.running = ""
        if rc in DENIED:
            self.status["people"] = "denied"; return
        self.prompted = True
        self.unreadable = rc != 0 and "model store " in out
        self.people = [] if self.unreadable else people if rc == 0 else None
        if self.people is None:
            self.status["people"] = "failed"; self.why["people"] = problem("people", rc, out)
        else:
            self.status.pop("people", None)

    def check_again(self) -> None:
        self.again |= {"cameras", "emitter"}
        for k in ("cameras", "emitter"):
            self.status.pop(k, None); self.why.pop(k, None)

    def resume(self, report: dict | None, people: list[dict] | None) -> None:
        """Back after leaving. The fresh report and people list say what is in place now (either may
        have changed on another page); only what they cannot tell is remembered. Failures are forgotten,
        so they are tried again."""
        before = self._recogniser()
        self.rep.update(report or {})
        switched = self._recogniser() != before          # faces read or saved for the other recogniser no longer count
        self.people = people if people is not None or switched else self.people
        keep = {"emitter", "keyring"} | ({"register"} if people is None and not switched else set())
        self.status = {k: v for k, v in self.status.items() if k in keep and v in ("ok", "none")}
        self.why = {k: v for k, v in self.why.items() if k in self.status}
        if not self.prepared():
            self.stage = 0
        elif self.stage == 2 and self.face() in ("none", "unknown"):
            self.stage = 1

    # ---- what to draw
    def view(self) -> dict:
        """{stage, icon, tone, title, body, rows, note, start, end}. A row is (title, subtitle, mark,
        state text, action id, action label); a button is (id, label, primary)."""
        v = (self._done if self.finished else (self._prepare, self._face, self._turn_on)[self.stage])()
        v = {"stage": self.stage, "icon": "camera-web-symbolic", "tone": "accent", "note": PASSWORD_NOTE,
             "start": [("leave", "Leave setup", False)], "rows": [], **v}
        v["busy"] = "" if not self.running else {
            "register": "The camera is in use.", "recogniser": "Available when the download ends.",
            "emitter": "Available when the test ends.", "test": "Available when the test ends.",
        }.get(self.running, "Available when this is done.")
        return v

    def _denied(self, what: str) -> dict:
        return {"icon": "dialog-password-symbolic", "title": "Ward needs your permission",
                "body": f"{what} needs an administrator password, and the prompt was closed. Approve it to go on."}

    def _row(self, s: dict) -> tuple:
        key = s["key"]; st = self.state(key)
        if self.running == key:
            return (s["title"], "", "run", {"cameras": "Looking…", "emitter": "Testing…", "recogniser": "Downloading…"}.get(key, "Working…"), "", "")
        if st == "failed":
            optional = bool(s.get("optional"))
            return (s["title"], self.why.get(key, "") if optional else "", "warn" if optional else "fail", "" if optional else "Failed",
                    f"retry:{key}" if optional else "", "Try again")
        if st == "none":
            return (s["title"], self.why.get(key, ""), "info", "No extra check", "", "")
        if key == "antispoof" and st in ("", "denied"):
            return (s["title"], "Spots photos and screens in daylight", "warn", "" if self.prepared() else "Off",
                    "antispoof" if self.prepared() else "", "Turn on")
        if st == "denied" or not st:
            return (s["title"], "", "todo", "Not installed" if key == "recogniser" else "Waiting", "", "")
        return (s["title"], "", "ok", {"cameras": CAMERAS.get(self.rep.get("profile") or "", "Found"), "emitter": "Working",
                                       "recogniser": "Installed", "antispoof": "On"}[key], "", "")

    def _prepare(self) -> dict:
        v: dict = {"rows": [self._row(s) for s in self.steps if s["stage"] == 0], "end": [("next", "Register your face", True)]}
        states = {s["key"]: self.state(s["key"]) for s in self.steps if s["stage"] == 0}
        sface = self.step("recogniser").get("model") == "sface"
        if self.running:
            body = {"cameras": "Ward is looking for the cameras. If it asks for an administrator password, type it to go on.",
                    "emitter": "Ward is testing the infrared light, which lets it see you in the dark. You have nothing to press.",
                    "recogniser": f"Ward is downloading SFace, about {SFACE_MB} MB." if sface else "Ward is downloading ArcFace, about 16 MB.",
                    "antispoof": "Ward is turning on the extra check against photos.",
                    "people": "Ward is checking whether your face is already registered."}.get(self.running, "")
            still = self.running in ("cameras", "emitter")
            return {**v, "body": body, "title": "Sit in front of the camera and keep still" if still else "One moment"}
        if any(st == "denied" for k, st in states.items() if k != "antispoof"):
            return {**v, **self._denied("Preparing this computer"),
                    "end": [("prepare", "Try again", True)]}
        if states["cameras"] == "failed":
            none = "Plug in a camera" in self.why["cameras"]
            return {**v, "tone": "error", "title": "No camera found" if none else "The cameras could not be set up",
                    "body": self.why["cameras"], "end": [("prepare", "Try again", True)]}
        if states["recogniser"] == "failed":
            return {**v, "icon": "avatar-default-symbolic", "tone": "error", "title": "The face recogniser could not be installed",
                    "body": self.why["recogniser"], "end": [("download", "Try again", True)]}
        if states["cameras"] == "ok" and not states["recogniser"] and sface:
            return {**v, "icon": "avatar-default-symbolic", "title": "The face recogniser is missing",
                    "body": f"Ward is set to SFace, but it is not installed. Ward can download it, about {SFACE_MB} MB.",
                    "end": [("download", "Download SFace", True)]}
        if states["cameras"] == "ok" and not states["recogniser"]:
            return {**v, "icon": "avatar-default-symbolic", "title": "Ward needs a face recogniser",
                    "body": "This computer has none. Ward can download ArcFace, about 16 MB. Its licence allows non-commercial use only.",
                    "link": (LICENCE_URL, "Read the licence"), "end": [("download", "Download ArcFace", True)]}
        limits = {"C": "There is no infrared camera, so face unlock needs some light. In the dark, use your password.",
                  "B": "There is no colour camera, so everything relies on the infrared one."}.get(self.rep.get("profile") or "", "")
        v["title"] = "This computer is ready"
        v["body"] = limits or ("Next, Ward learns what you look like." if self.face() == "none" else "Everything it needs is in place.")
        v["start"] = [("leave", "Leave setup", False), ("again", "Check again", False)]
        if self.face() != "none":
            v["end"] = [("next", "Continue", True)]
        return v

    def _face(self) -> dict:
        v: dict = {"icon": "avatar-default-symbolic", "start": [("leave", "Leave setup", False), ("back", "Back", False)]}
        if self.running == "people":
            return {**v, "title": "One moment", "body": "Ward is checking whether your face is already registered. If it asks for an "
                    "administrator password, type it to go on.", "end": [("next", "Continue", True)]}
        if self.running:
            return {**v, "title": "Register your face", "body": "Follow the ring with your head.", "end": [("register", "Register your face", True)]}
        if self.status.get("register") == "denied":
            return {**v, **self._denied("Registering your face"), "end": [("register", "Try again", True)]}
        if self.status.get("register") == "failed":
            return {**v, "tone": "error", "title": "Your face was not registered",
                    "body": self.why["register"],
                    "end": [("register", "Try again", True)]}
        if self.status.get("people") == "denied":
            return {**v, **self._denied("Checking whether you are already registered"), "end": [("people", "Try again", True)]}
        if self.status.get("people") == "failed" or self.face() == "unknown":
            return {**v, "tone": "error", "title": "Ward could not see who is registered", "body": self.why.get("people", "Try again."),
                    "end": [("people", "Try again", True)]}
        if self.face() == "none":
            return {**v, "title": "Register your face", "body":
                    "The faces saved before belong to another recogniser and cannot be used. Registering replaces all of them."
                    if self.unreadable else "Ward shows you how to turn your head, and learns what you look like.",
                    "end": [("register", "Register your face", True)]}
        if self.status.get("register") == "ok":
            return {**v, "icon": "object-select-symbolic", "tone": "success", "title": "Your face is registered",
                    "body": "Next, turn face unlock on.", "end": [("keep", "Continue", True)]}
        partial = self.face() == "partial"
        return {**v, "title": "Your face is already registered",
                "body": "One of the cameras does not know you yet. Register again so that both do." if partial else "You can keep it as it is.",
                "rows": [("Register again", "Replaces your face, with any glasses or other looks you added. Other people stay",
                          "warn" if partial else "info", "", "register", "Register")],
                "end": [("keep", "Continue", True)]}

    def _turn_on(self) -> dict:
        power, ks = self.power(), self.status.get("keyring") or keyring_state(self.rep)
        title = self.step("keyring")["title"]
        if self.running == "keyring":
            row = (title, "", "run", "Storing…", "", "")
        elif ks in ("ok", "on"):
            row = (title, "", "ok", "On" if power == "on" else "Ready", "", "")      # it works through face unlock
        elif ks == "unavailable":
            row = (title, "This installation cannot do it", "info", "Not available", "", "")
        elif ks in ("failed", "denied"):
            row = (title, self.why.get("keyring", "The administrator prompt was closed"), "warn", "", "keyring", "Try again")
        else:
            row = (title, "Optional. Needs your login password once", "todo", "", "keyring", "Set up")
        v: dict = {"icon": "system-lock-screen-symbolic", "rows": [("Your face", "", "ok", "Registered", "", ""), row],
                   "start": [("leave", "Leave setup", False), ("back", "Back", False)]}
        if self.running == "pam":
            return {**v, "title": "Turning on face unlock", "body": "If Ward asks for an administrator password, type it to go on.",
                    "end": [("turn_on", "Turn on face unlock", True)]}
        if self.status.get("pam") == "denied":
            return {**v, **self._denied("Turning on face unlock"), "end": [("turn_on", "Try again", True)]}
        if self.status.get("pam") == "failed":
            return {**v, "tone": "error", "title": "Face unlock could not be turned on", "body": self.why["pam"],
                    "end": [("turn_on", "Try again", True)]}
        if power == "on":
            return {**v, "title": "Face unlock is already on", "body": "There is nothing left to switch on.", "end": [("end", "Continue", True)]}
        if power == "system":
            return {**v, "title": "One step left, outside Ward", "body": "On this system, face unlock is turned on in the system "
                    "configuration (on NixOS, the ward module). Ward cannot change it from here.", "end": [("end", "Continue", True)]}
        if power == "old":
            return {**v, "title": "Update face unlock", "body": "It is on, but was set up by an older version of Ward.",
                    "end": [("turn_on", "Update", True)]}
        return {**v, "title": "Turn on face unlock", "body": "Ward then looks for your face when you log in, use sudo or approve an "
                "administrator prompt.", "end": [("turn_on", "Turn on face unlock", True)]}

    def _done(self) -> dict:
        power = self.power(); on = power == "on"
        test = {"ok": ("Test unlock", "Ward recognised you", "ok", "", "test", "Test again"),
                "failed": ("Test unlock", self.why.get("test") or "Ward did not unlock. Face the camera and try again", "warn", "", "test", "Test again"),
                "denied": ("Test unlock", "The administrator prompt was closed", "warn", "", "test", "Try again"),
                }.get(self.status.get("test", ""), ("Test unlock", "One try, as when sudo asks for you", "todo", "", "test", "Test"))
        if self.running == "test":
            test = ("Test unlock", "Look at the camera", "run", "Testing…", "", "")
        return {"stage": 3 if on else 2, "icon": "object-select-symbolic", "tone": "success", "note": "Your password always works as well.",
                "title": "Face unlock is on" if on else "Your face is registered",
                "body": "Look at the camera when Ward asks for you." if on else
                "Face unlock starts working once the system configuration turns it on." if power == "system" else "Face unlock is not on. Run setup again to turn it on.",
                "rows": [test], "start": [], "end": [("finish", "Finish", True)]}


# ---------------------------------------------------------------- Advanced ----
def advanced_parts(report: dict, arcface: bool = False, dlib: bool = True, sface: bool = False) -> list[dict]:
    """The parts of Ward, each {key, title, icon, state, rows}. A row is {id, title, sub, label} for a
    button or {id, title, sub, on} for a switch; `off` = why it cannot be used. No rows = nothing to
    open. `arcface` / `dlib` / `sface` = is that recogniser installed."""
    cfg = report.get("cfg") or {}
    live, profile = cfg.get("liveness", {}), report.get("profile")
    has_ir, has_rgb = profile in ("A", "B"), profile in ("A", "C")
    items = {s.key: s.items for s in report.get("sections", [])}
    parts = []

    cams = items.get("cameras", [])
    if any(i.level == "fail" for i in cams):
        state = "No camera found"
    elif not (has_ir or has_rgb):
        state = "Not set up yet"
    elif any(i.level == "warn" and i.fix for i in cams):
        state = "Changed since setup. Find them again"
    else:
        state = {"A": "Infrared and colour camera found", "B": "Infrared camera found, no colour camera",
                 "C": "Colour camera found, no infrared camera"}[profile]
    parts.append({"key": "cameras", "title": "Cameras", "icon": "camera-web-symbolic", "state": state, "rows": [
        {"id": "cameras", "title": "Find the cameras again", "sub": "After plugging in or replacing one", "label": "Find"}]})

    light = {"key": "emitter", "title": "Infrared light", "icon": "weather-clear-night-symbolic", "rows": []}
    if not has_ir:
        light["state"] = "This computer has no infrared camera" if has_rgb else "Find the cameras first"
    else:
        from .engine import emitter as emitmod
        known = emitmod.config_instruction({"emitter": cfg.get("emitter", {})}) is not None
        ms = int(live.get("shadow_toggle_ms", -1))
        if ms > emitmod.SHADOW_MAX_LATENCY_MS:
            light["state"] = f"Working, but takes {ms} ms to switch: too slow for the extra check"
        elif ms >= 0:
            light["state"] = f"Working, switches in {ms} ms"
        else:
            light["state"] = "Found, but its speed is not known" if known else "Ward has not found how to switch it"
        light["rows"] = [{"id": "emitter", "title": "Test the light again" if known or ms >= 0 else "Test the light",
                          "sub": "It shows your face in the dark. Keep still during the test", "label": "Test"}]
    parts.append(light)

    rk = cfg.get("recognition", {}).get("recogniser", "dlib")
    part = {"key": "recogniser", "title": "Face recogniser", "icon": "avatar-default-symbolic",
            "state": RECOGNISERS.get(rk, rk) + (". Not installed, so face unlock cannot work" if report.get("embedder_ok") is False else ""), "rows": []}
    if report.get("embedder_ok") is False and rk == "arcface":
        part["rows"].append({"id": "install", "title": "Install ArcFace", "sub": "Downloads about 16 MB, for non-commercial use", "label": "Install…"})
    if report.get("embedder_ok") is False and rk == "sface":
        part["rows"].append({"id": "install-sface", "title": "Install SFace", "sub": f"Downloads about {SFACE_MB} MB", "label": "Install…"})
    if rk != "sface":
        part["rows"].append({"id": "sface", "title": "Use SFace instead", "label": "Switch…",
                             "sub": "Everyone must register again afterwards" + ("" if sface else f". Downloads about {SFACE_MB} MB")})
    if rk != "arcface":
        part["rows"].append({"id": "arcface", "title": "Use ArcFace instead", "label": "Switch…",
                             "sub": "Everyone must register again afterwards" + ("" if arcface else ". Downloads about 16 MB, for non-commercial use")})
    if rk != "dlib":
        part["rows"].append({"id": "dlib", "title": "Use dlib instead", "label": "Switch…",
                             "sub": "Everyone must register again afterwards" if dlib else "dlib is not installed on this computer",
                             "off": "" if dlib else "dlib is not installed on this computer"})
    parts.append(part)

    photo = {"key": "antispoof", "title": "Extra check against photos", "icon": "security-high-symbolic", "rows": []}
    broken = any(i.fix == ["antispoof", "status"] for i in items.get("engine", []))
    if not has_rgb:
        photo["state"] = "Needs a colour camera, which this computer does not have" if has_ir else "Find the cameras first"
    elif broken:
        photo["state"] = "Its file is missing or damaged. Install Ward again"
    else:
        on = bool(live.get("antispoof_cnn", True))
        photo["state"] = "On" if on else "Off. Photos and screens are easier to pass off as you"
        photo["rows"] = [{"id": "antispoof", "title": "Use this check", "sub": "Colour camera, in daylight", "on": on}]
    parts.append(photo)
    return parts


def photo_check_warning(report: dict) -> str:
    """What turning the photo check off exposes on this machine."""
    cfg = report.get("cfg") or {}
    live, sec = cfg.get("liveness", {}), cfg.get("security", {})
    from .engine.emitter import SHADOW_MAX_LATENCY_MS
    text = "This check spots photos and screens held in front of the camera in daylight. Without it, someone with a picture of you has a better chance of unlocking this computer."
    if report.get("profile") == "C":
        text += " There is no infrared camera here, so little else would stop them."
    shadow = report.get("profile") == "A" and (live.get("active_ir") or live.get("shadow_test", "auto") is True or (
        live.get("shadow_test", "auto") == "auto" and 0 <= int(live.get("shadow_toggle_ms", -1)) <= SHADOW_MAX_LATENCY_MS))
    strict = [n for k, n in (("policy_sudo", "sudo"), ("policy_polkit", "administrator prompts"),
                             ("policy_login", "login"), ("policy_unlock", "the lock screen"))
              if (sec.get(k) or sec.get("policy")) == "strict"]
    if strict and not shadow:
        text += f" The strict setting for {' and '.join(strict)} relies on this check, so you will type your password there."
    return text


def daemon_note(state: dict | None) -> dict | None:
    """The background service, only when it is not running (its switch is on the Settings page)."""
    if not state or state.get("active"):
        return None
    if not state.get("installed"):
        return {"title": "Background service", "sub": "Not installed. Unlocking works, but starts about a second later"}
    return {"title": "Background service", "sub": "Stopped. Unlocking works, but starts about a second later", "label": "Start"}
