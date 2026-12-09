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
    """The in-app setup wizard's ordered steps (GTK-free so it is unit-tested). Each step runs an
    existing `ward …` action through the app: `argv` (+ optional `then_argv`) into the console,
    `camera` through the in-app camera page, or `keyring` via a password dialog. `optional` steps
    offer Skip; the emitter step only appears with an IR camera.

    The terminal counterpart is `cli.setup.cmd_setup` (the same chain, run interactively); the two
    are separate because one drives `ward` subprocesses and the other prompts inline — keep them in
    step. Both delegate to the SAME `ward …` commands, which stay the single implementation."""
    report = report or {}
    profile = report.get("profile")
    has_ir = profile in ("A", "B")
    has_rgb = profile in ("A", "C")                    # the anti-spoof CNN is colour-only (grey/IR abstain)
    steps = [{"key": "cameras", "title": "Cameras",
              "desc": "Detect the infrared and colour cameras and write the pair (stable USB ids).",
              "argv": ["setup", "--cameras-only"], "run_label": "Detect"}]
    if has_ir:
        steps.append({"key": "emitter", "title": "Infrared emitter",
                      "desc": "Find the IR LED control by measurement and benchmark its switch — this enables the "
                              "shadow liveness test. Sit in front of the camera and keep still.",
                      "argv": ["emitter", "probe"], "then_argv": ["emitter", "toggle-bench"],
                      "run_label": "Probe", "optional": True})
    if has_rgb:                                        # no colour camera → the CNN can never contribute a vote
        anti_on = bool(report.get("cfg", {}).get("liveness", {}).get("antispoof_cnn", True))
        if anti_on:
            steps.append({"key": "antispoof", "title": "Anti-spoof", "satisfied": True, "run_label": "Done",
                          "desc": "The anti-spoof CNN is already on — a second liveness check on the colour camera "
                                  "that abstains when unsure and never blocks a real face. Nothing to do here."})
        else:
            steps.append({"key": "antispoof", "title": "Anti-spoof",
                          "desc": "Turn on the anti-spoof CNN — a second liveness check on the colour camera that "
                                  "abstains when unsure and never blocks a real face.",
                          "argv": ["antispoof", "on"], "run_label": "Turn on", "optional": True})
    # A working embedder must exist before Register, or the first frame fails to embed. On distros
    # without python3-dlib (Fedora/Ubuntu/Debian) steer to the bundled ArcFace model — mirrors
    # cli.setup.cmd_setup step 3. embedder_ok comes from health.collect; None (unknown) → assume ok.
    rk = report.get("recogniser") or report.get("cfg", {}).get("recognition", {}).get("recogniser") or "dlib"
    if report.get("embedder_ok") is False:
        steps.append({"key": "recogniser", "title": "Face recogniser",
                      "desc": "No face embedder is installed yet — your distro doesn't package dlib. Install the "
                              "bundled ArcFace model so Ward can recognise you (no dlib, no pip needed).",
                      "argv": ["recogniser", "install", "-y"], "then_argv": ["recogniser", "use", "arcface"],
                      "run_label": "Install ArcFace"})
    else:
        steps.append({"key": "recogniser", "title": "Face recogniser", "satisfied": True, "run_label": "Done",
                      "desc": f"The {'ArcFace' if rk == 'arcface' else 'dlib'} recogniser is ready — it turns each "
                              "frame into the numbers Ward matches against your enrolment. Nothing to do here."})
    steps.append({"key": "register", "title": "Register your face",
                  "desc": "One guided sweep, right here in this window: follow the ring and the arrow through each "
                          "pose. The same sweep sets the recognition gate from your own frames.",
                  "camera": ENROL, "run_label": "Register"})
    steps.append({"key": "keyring", "title": "Keyring",
                  "desc": "Optional: let a face login unlock GNOME Keyring / KWallet by storing your login password "
                          "sealed (by your encrypted disk or TPM). It is released only after a face accept.",
                  "keyring": True, "run_label": "Enable", "optional": True})
    steps.append({"key": "pam", "title": "Turn on face unlock",
                  "desc": "Wire Ward into login, sudo and polkit. Your password always keeps working — a failed face "
                          "check simply falls back to it.",
                  "argv": ["pam", "enable"], "run_label": "Turn on"})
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

    The order is the one the single-closure version had: GTK is imported first, the environment
    is set after, the window classes are defined last."""
    import gi
    gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk  # noqa: F401
    from .display import user_wayland_env
    for k, v in user_wayland_env().items():
        os.environ.setdefault(k, v)
    os.environ.setdefault("GSK_RENDERER", "ngl")
    ROOT = os.geteuid() == 0
    if ROOT:
        os.environ.setdefault("GTK_A11Y", "none")
    from .app_window import App
    app = App()
    args = list(argv if argv is not None else sys.argv[:1])
    app.selftest = "--selftest" in args
    return app.run([a for a in args if a != "--selftest"])
