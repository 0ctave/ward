"""The ward manager — one GTK 4 / libadwaita window to run face unlock without a terminal.

Pages: Overview (is it on, does it work, what needs fixing), People (who can unlock this login:
register, re-enrol, conditions, remove), Reliability (rates by light, service and person, failure
reasons, next steps, test unlock), Settings (security policy, behaviour, login integration) and
Advanced (setup steps, lab, maintenance). The app is a DRIVER over the command line: every action
runs the matching `ward …` command as a subprocess whose output streams into the console, so
the CLI stays complete on its own and the two can never disagree.

Privileges: the window runs as the logged-in user — a GUI toolkit never runs as root. Reading the
status, the config and the log needs nothing; each action that touches /etc/ward, PAM or the
keyring runs through `pkexec` (polkit action org.ward.app: administrator password). The policy is
`auth_admin_keep`, so an authorisation is remembered for a few minutes in the active session — a
multi-step setup (or an action and its follow-up store read) asks ONCE, not per step. The face
store is 0600, read via `ward models --json`. Started as root (`sudo ward app`) it runs directly.
"""
from __future__ import annotations

import os
import re
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CONDITIONS = ("glasses", "sunglasses", "headset", "hat", "beard")   # night needs none: IR covers the dark
from .paths import BIN as INSTALLED, LIB as INSTALLED_LIB
PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENROL = ["enroll", "--fresh", "--selfcheck"]
CAMERA_CMDS = ("enroll", "calibrate")       # drawn inside the app (display.StreamDisplay), not in a second window
PROFILE_TEXT = {"A": "IR + colour camera found", "B": "IR camera found", "C": "colour camera only"}


def setup_steps(report: dict) -> list[dict]:
    """The in-app setup wizard's ordered steps (GTK-free so it is unit-tested). `stage` places each one
    in the wizard's three stages (0 Prepare, 1 Your face, 2 Turn on). Each step runs an existing
    `ward …` action through the app: `argv` (+ optional `then_argv`), `camera` through the in-app
    camera page, or `keyring` via a password dialog. A failed `optional` step never stops setup.
    `satisfied` = already in place on this machine: shown as done and not run again unless asked
    (cameras and infrared light keep their `argv` for that). The infrared step only appears with an
    infrared camera, the photo check only with a colour one.

    The terminal counterpart is `cli.setup.cmd_setup` (the same chain, run interactively); the two
    are separate because one drives `ward` subprocesses and the other prompts inline — keep them in
    step. Both delegate to the SAME `ward …` commands, which stay the single implementation. What the
    wizard shows and does with these steps is `setupflow.SetupFlow`."""
    report = report or {}
    cfg = report.get("cfg") or {}
    live = cfg.get("liveness", {})
    profile = report.get("profile")
    has_ir = profile in ("A", "B")
    has_rgb = profile in ("A", "C")                    # the anti-spoof CNN is colour-only (grey/IR abstain)
    # cameras that health flags with "Run setup" (moved, unplugged, no config yet) must be found again
    cam_items = [i for s in report.get("sections", []) if s.key == "cameras" for i in s.items]
    cams_ok = (has_ir or has_rgb) and not any(i.level == "fail" or (i.level == "warn" and i.fix) for i in cam_items)
    steps = [{"key": "cameras", "stage": 0, "title": "Cameras", "satisfied": cams_ok, "run_label": "Find the cameras",
              "desc": "Finds the infrared and colour cameras and remembers which is which.",
              "argv": ["setup", "--cameras-only"]}]
    if has_ir:
        from .engine import emitter as emitmod
        step = {"key": "emitter", "stage": 0, "title": "Infrared light", "optional": True, "run_label": "Test the light",
                "desc": "Finds the infrared light by measurement and times how fast it switches, which gives Ward "
                        "one more check against photos.",
                "argv": ["emitter", "probe"], "then_argv": ["emitter", "toggle-bench"]}
        if emitmod.config_instruction({"emitter": cfg.get("emitter", {})}) is not None:    # as cli.setup: keep a known control
            if int(live.get("shadow_toggle_ms", -1)) >= 0:
                step["satisfied"] = True
            else:
                step["argv"] = step.pop("then_argv")
        steps.append(step)
    # A working embedder must exist before Register, or the first frame fails to embed. On distros
    # without python3-dlib (Fedora/Ubuntu/Debian) steer to the ArcFace model — mirrors
    # cli.setup.cmd_setup step 3. embedder_ok comes from health.collect; None (unknown) → assume ok.
    if report.get("embedder_ok") is False and report.get("recogniser") == "sface":     # chosen earlier: put it back, never swap it
        steps.append({"key": "recogniser", "stage": 0, "title": "Face recogniser", "run_label": "Download SFace", "model": "sface",
                      "desc": "SFace is chosen but not installed. Ward can download it.",
                      "argv": ["recogniser", "install", "sface", "-y"], "then_argv": ["recogniser", "use", "sface"]})
    elif report.get("embedder_ok") is False:
        steps.append({"key": "recogniser", "stage": 0, "title": "Face recogniser", "run_label": "Download ArcFace",
                      "desc": "None is installed. Ward can download ArcFace, for non-commercial use.",
                      "argv": ["recogniser", "install", "-y"], "then_argv": ["recogniser", "use", "arcface"]})
    else:
        steps.append({"key": "recogniser", "stage": 0, "title": "Face recogniser", "satisfied": True, "run_label": "Done",
                      "desc": "Turns each picture into the numbers Ward compares with your registration."})
    if has_rgb:                                        # no colour camera → the CNN can never contribute a vote
        step = {"key": "antispoof", "stage": 0, "title": "Extra check against photos", "run_label": "Turn on",
                "desc": "Looks for photos and screens in the colour picture. When unsure it stays out of the decision."}
        if live.get("antispoof_cnn", True):
            step["satisfied"] = True
        else:
            step.update(argv=["antispoof", "on"], optional=True)
        steps.append(step)
    steps.append({"key": "register", "stage": 1, "title": "Your face", "run_label": "Register your face",
                  "desc": "One guided sweep in this window. It also sets how close a match has to be.",
                  "camera": ENROL})
    steps.append({"key": "keyring", "stage": 2, "title": "Unlock your keyring by face", "run_label": "Set up", "optional": True,
                  "desc": "Optional. Stores your login password sealed, and uses it only after your face is accepted.",
                  "keyring": True})
    steps.append({"key": "pam", "stage": 2, "title": "Face unlock", "run_label": "Turn on face unlock",
                  "satisfied": bool(report.get("pam")) and report.get("pam_current", True),
                  "desc": "For login, sudo and administrator prompts. Your password always works as well.",
                  "argv": ["pam", "enable"]})
    return steps


def strip_ansi(s: str) -> str:
    return ANSI.sub("", s)


def ward_cmd(argv: list[str]) -> list[str]:
    """The command line for `ward …` run by this same interpreter and package."""
    return [sys.executable, "-m", "ward", *argv]


def priv_cmd(argv: list[str], root: bool | None = None, pkg_parent: str = PKG_PARENT) -> list[str]:
    """`ward …` with administrator rights. As root: directly. Otherwise through pkexec — the
    root-owned installed launcher (it carries the polkit action). Never a user-writable checkout as
    root (any process of the user could edit it before the next action) unless the developer opts in
    with WARD_DEV_PKEXEC=1; without an install the command just explains what to do."""
    if root if root is not None else os.geteuid() == 0:
        return ward_cmd(argv)
    if os.environ.get("WARD_DEV_PKEXEC") == "1" and pkg_parent not in ("/usr/local/lib/ward", "/usr/lib/ward", INSTALLED_LIB):
        return ["pkexec", "env", f"PYTHONPATH={pkg_parent}", "NO_COLOR=1", sys.executable, "-m", "ward", *argv]
    if os.path.exists(INSTALLED):
        return ["pkexec", INSTALLED, *argv]
    return ["sh", "-c", "echo 'ward is not installed: run sudo ./install.sh first "
            "(or WARD_DEV_PKEXEC=1 to run this checkout as root)' >&2; exit 1"]


def child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = PKG_PARENT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("NO_COLOR", "1")
    return env


def pct(x) -> str:
    return "—" if x is None else f"{round(100 * x)} %"


def describe_stats(s: dict) -> str:
    if not s or not s.get("attempts"):
        return "no attempts"
    med = f" · median {s['median_ms'] / 1000:.1f} s" if s.get("median_ms") is not None else ""
    return f"{pct(s['rate'])} of {s['attempts']}{med}"


def main(argv=None) -> int:
    """Load GTK, prepare the environment, then build and run the window (ward/app_window.py).

    Order matters: the user's session first, because importing GTK opens the display; then GTK and
    what depends on its version; the window classes last."""
    from .display import gl_renderer, use_user_session
    use_user_session()
    import gi
    gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk  # noqa: F401
    os.environ.setdefault("GSK_RENDERER", gl_renderer(Gtk))
    ROOT = os.geteuid() == 0
    if ROOT:
        os.environ.setdefault("GTK_A11Y", "none")
    from .app_window import App
    app = App()
    args = list(argv if argv is not None else sys.argv[:1])
    app.selftest = "--selftest" in args
    return app.run([a for a in args if a != "--selftest"])
