"""Structured health checks (the data behind `ward doctor` and the app's Status page).

`collect()` returns plain data — sections of items with a level (ok / warn / fail / info), a
sentence, and, when one command fixes it, that command as an argv list (without "ward").
Both the terminal doctor and the GTK app render from this; nothing here prints.
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field

from . import cameras, probe, reasons
from .engine import config as cfgmod
from .engine import pam as pammod


@dataclass
class Item:
    level: str                      # ok | warn | fail | info
    text: str
    fix: list[str] | None = None    # e.g. ["emitter", "probe"]
    fix_label: str = ""
    detail: str = ""                # one more plain sentence: what it means, or what the fix does
    state: str = ""                 # for code that must not read the words, e.g. "keyring:on"


def keyring_state(items) -> str:
    """on | slow (on, TPM-sealed) | off | first-login | no-module | unknown, from the items' own state."""
    return next((i.state.partition(":")[2] for i in items if i.state.startswith("keyring:")), "unknown")


@dataclass
class Section:
    key: str
    title: str
    items: list[Item] = field(default_factory=list)

    @property
    def worst(self) -> str:
        order = {"fail": 3, "warn": 2, "info": 1, "ok": 0}
        return max((i.level for i in self.items), key=lambda l: order.get(l, 0), default="ok")


LEVEL_TEXT = {
    "convenience": "A good match and one real-face check are enough. Easiest to unlock.",
    "balanced": "The colour camera must agree when it sees you well, and one real-face check must pass.",
    "strict": "The colour camera must always agree, and the photo or infrared light check must pass.",
    "off": "Password only.",
}


def profile_of(cfg: dict) -> str:
    ir, rgb = bool(cfg["cameras"]["ir"]), bool(cfg["cameras"]["rgb"])
    return "A" if ir and rgb else "B" if ir else "C" if rgb else "-"


def collect(user: str | None = None, cfg: dict | None = None, probe_cameras: bool = False) -> dict:
    cfg = cfg or cfgmod.load()
    from .appdata import invoking_user
    user = user or invoking_user()
    out: dict = {"user": user, "profile": profile_of(cfg), "sections": [], "identities": [], "conditions": [],
                 "policy": "", "calibrated": None, "attempts": {}, "root": os.geteuid() == 0}
    S = out["sections"]

    # ---- cameras
    sec = Section("cameras", "Cameras"); S.append(sec)
    try:
        cams, unusable = cameras.list_cameras(include_unusable=True)
    except Exception as e:
        cams, unusable = [], []
        sec.items.append(Item("fail", f"Ward could not look for cameras: {e}"))
    if not cams and not unusable:
        sec.items.append(Item("fail", "No camera found", detail="Check that the camera is plugged in and not switched off by a key or a cover."))
    for c in cams:
        sec.items.append(Item("ok" if c.is_ir else "info", f"{c.path}  {c.describe()}"))
    for u in unusable:
        sec.items.append(Item("warn", f"{u.path} {u.name}: {u.reason}"))
    if cfgmod.CONFIG_PATH.exists():
        paths, notes = cfgmod.camera_paths(cfg)
        sec.items.append(Item("ok", "Ward uses " + (" and ".join(f"the {name} camera {paths[k]}" for k, name in (("ir", "infrared"), ("rgb", "colour")) if paths.get(k)) or "no camera")))
        for n in notes:
            sec.items.append(Item("warn", n, ["setup"], "Run setup"))
        if any(c.is_ir for c in cams) and not cfg["cameras"]["ir"]:
            sec.items.append(Item("warn", "An infrared camera is not being used", ["setup"], "Run setup", "It lets Ward recognise you in the dark."))
        if probe_cameras:
            for s in ("ir", "rgb"):
                dev = paths.get(s, "")
                if dev and os.path.exists(dev):
                    L = probe.lighting(dev)
                    face = f", face {L.face_mean:.0f}" if L.face_mean is not None else ", no face in view"
                    lvl = "fail" if L.frames == 0 else ("warn" if (s == "ir" and L.face_mean is not None and L.face_mean < 60) else "ok")
                    sec.items.append(Item(lvl, f"{'infrared' if s == 'ir' else 'colour'} now: brightness {L.mean:.0f} of 255{face}"))
    else:
        sec.items.append(Item("warn", "Ward is not set up yet", ["setup"], "Run setup", "Setup finds your cameras and registers your face."))

    # ---- emitter
    if cfg["cameras"]["ir"]:
        sec = Section("emitter", "Infrared light"); S.append(sec)
        from .engine import emitter as emitmod
        e = probe.emitter_status()
        own = emitmod.config_instruction(cfg)
        if own is not None:
            sec.items.append(Item("ok", f"Ward can switch the infrared light (unit {own.unit}, selector {own.selector})"))
            ms = int(cfg["liveness"].get("shadow_toggle_ms", -1))
            if ms < 0:
                sec.items.append(Item("warn", reasons.LIGHT_TITLE, ["emitter", "toggle-bench"], "Set up", reasons.LIGHT_DETAIL))
            elif ms <= emitmod.SHADOW_MAX_LATENCY_MS:
                sec.items.append(Item("ok", f"The infrared light check is on (the light switches in {ms} ms)"))
            else:
                sec.items.append(Item("warn", f"The infrared light switches too slowly for the light check ({ms} ms)", detail="Ward uses its other checks for a real face instead."))
        elif e.get("state") == "working":
            sec.items.append(Item("ok", "linux-enable-ir-emitter can switch the infrared light"))
            sec.items.append(Item("info", reasons.LIGHT_TITLE, ["emitter", "toggle-bench"], "Set up", reasons.LIGHT_DETAIL))
        else:
            sec.items.append(Item("warn", reasons.LIGHT_TITLE, ["emitter", "probe"], "Set up", reasons.LIGHT_DETAIL))
        if e.get("installed") and not e.get("enabled"):
            sec.items.append(Item("info", "The linux-enable-ir-emitter service is off (fine when the infrared light is on by default)"))

    # ---- engine / recognition / policy
    sec = Section("engine", "Recognition"); S.append(sec)
    from .engine import detect as det, recognise, policy as polmod
    from .engine.liveness import antispoof_cnn
    rec, live = cfg["recognition"], cfg["liveness"]
    rk = rec.get("recogniser", "dlib")
    out["recogniser"] = rk
    # Does the configured recogniser actually have a working embedder? (ArcFace model installed, or
    # python3-dlib present.) The setup wizard reads this to add a recogniser step on dlib-less distros
    # before the Register step, mirroring `ward setup` step 3 — otherwise the first embedding fails.
    out["embedder_ok"] = recognise.available() if rk == "arcface" else recognise.sface_available() if rk == "sface" else (det.dlib is not None)
    if rk == "arcface":
        sec.items.append(Item("ok" if recognise.available() else "fail",
                              f"Recogniser: ArcFace {recognise.installed_variant() or ''}".strip() if recognise.available() else "The ArcFace recogniser is not installed",
                              None if recognise.available() else ["recogniser", "install", "-y"], "" if recognise.available() else "Install", "" if recognise.available() else "Without it Ward cannot recognise anyone."))
    elif rk == "sface":
        ok = recognise.sface_available()
        sec.items.append(Item("info" if ok else "fail", "Recogniser: SFace" if ok else "The SFace recogniser is not installed",
                              None if ok else ["recogniser", "install", "sface", "-y"], "" if ok else "Install", "" if ok else "Without it Ward cannot recognise anyone."))
    else:
        dlib_ok = det.dlib is not None
        # dlib missing = recogniser=dlib has no embedder (fails at the first embedding): a real problem, not a note
        sec.items.append(Item("info" if dlib_ok else "fail",
                              "Recogniser: dlib" if dlib_ok else "The dlib recogniser is not installed",
                              None if dlib_ok else ["recogniser", "install", "-y"], "" if dlib_ok else "Install ArcFace",
                              "" if dlib_ok else "Without it Ward cannot recognise anyone. Install python3-dlib, or use ArcFace instead."))
    sec.items.append(Item("info", f"Match limit {rec['certainty']} infrared, {rec['rgb_certainty']} colour · detector {rec['detector']} · {rec['fusion_frames']} frames combined"))
    if float(rec["certainty"]) > 0.45:
        sec.items.append(Item("warn", f"The match limit is loose ({rec['certainty']})", ["calibrate"], "Calibrate", "Someone who looks like you could unlock. Calibrating measures the right limit for your face."))
    lvl = polmod.level_for(cfg); out["policy"] = lvl
    sec.items.append(Item("info", f"Security level: {lvl}", detail=LEVEL_TEXT.get(lvl, "")))
    has_ir, has_rgb = bool(cfg["cameras"]["ir"]), bool(cfg["cameras"]["rgb"])
    from .engine.auth import Engine
    still = []
    if has_ir and has_rgb and live["cross_spectrum"]:
        still.append("infrared and colour pictures agree")
    if has_ir and Engine._shadow_enabled(live):
        still.append("infrared light check")
    if has_rgb and live["antispoof_cnn"] and antispoof_cnn.available():
        still.append("photo check")
    if has_rgb:
        ok_model, _ = antispoof_cnn.verify()
        if not ok_model:
            sec.items.append(Item("fail", "The photo check is missing or damaged", ["antispoof", "status"], "Check", f"Install Ward again to restore {cfgmod.ANTISPOOF_MODEL.name}."))
        elif not live["antispoof_cnn"]:
            sec.items.append(Item("warn", reasons.PHOTO_TITLE, ["antispoof", "on"], "Turn on", reasons.PHOTO_DETAIL))
    # the strict level does not count movement: with no other check, those places never unlock by face
    strict = [] if reasons.strong_check(cfg) else [w for s, w in (("sudo", "sudo"), ("polkit-1", "admin prompts"))
                                               if not reasons.movement_counts(polmod.level_for(cfg, s))]
    password = f" For {' and '.join(strict)}, only your password works" + (" until then." if has_ir and has_rgb else ".") if strict else ""
    if still:
        sec.items.append(Item("ok", "Checks that you are a real person: " + ", ".join(still)))
    elif has_ir:
        # the same step as in the infrared light section above (health.Item.fix is what merges the two rows)
        light = next((f for f in reasons.fixes("liveness", cfg) if f.argv[0] == "emitter"), None)
        if light:
            sec.items.append(Item("warn", light.title, list(light.argv), light.button, "Without it you must move your head to unlock." + password))
        else:                                                   # measured and too slow, or switched off: nothing to set up
            sec.items.append(Item("info", "You must move your head to unlock", detail="No other check for a real person is on." + password))
    elif not live.get("require_liveness_when_available", True):
        sec.items.append(Item("info", "Ward does not check for a real person: a good match is enough", detail="A photo of you could unlock this computer."))
    else:
        sec.items.append(Item("warn", "You must move your head to unlock",
                              ["tune", "liveness.require_liveness_when_available", "false"], "Skip the check",
                              "This camera cannot tell a still face from a photo. Skipping the check is easier, but a photo of you could unlock." + password))

    # ---- faces (store)
    sec = Section("faces", "Faces"); S.append(sec)
    from .engine import store as storemod
    try:
        st = storemod.load(user, recognise.store_name(rk))
        if not st.models:
            sec.items.append(Item("fail", f"No face registered for {user}", ["enroll"], "Register"))
        else:
            out["identities"] = [i or user for i in st.identities()]
            out["conditions"] = st.conditions()
            for sp in sorted(st.spectra()):
                n = len(st.by_spectrum(sp))
                sec.items.append(Item("ok" if n >= 4 else "warn", f"{'Infrared' if sp == 'ir' else 'Colour'}: {n} face models" + (f" ({', '.join(out['identities'])})" if len(out['identities']) > 1 else ""),
                                      None if n >= 4 else ["enroll"], "" if n >= 4 else "Add poses"))
            c = st.calib.get("calibration")
            if c:
                out["calibrated"] = c.get("date", "")[:10]
                sec.items.append(Item("ok", f"Calibrated {out['calibrated']} from " + ", ".join(f"{k} {v}" for k, v in c.get("n", {}).items()) + " measurements"))
            else:
                sec.items.append(Item("warn", "The match limit was never measured for your face", ["calibrate"], "Calibrate", "Ward uses a standard limit until you calibrate."))
            learned = [m for m in st.models if m.learned]; enrolled = [m for m in st.models if not m.learned]
            if learned and len(learned) >= len(enrolled):
                sec.items.append(Item("warn", f"Ward learned more looks ({len(learned)}) than you registered ({len(enrolled)})", ["models", "--forget-learned"], "Forget learned",
                                      "Forgetting them keeps matching strict. Your registered face stays."))
            if out["conditions"]:
                sec.items.append(Item("info", "Also registered with: " + ", ".join(out["conditions"])))
    except PermissionError:
        sec.items.append(Item("info", "Registered faces can only be read with the admin password"))
    except storemod.StoreError as e:
        out["saved_for"] = e.saved_for
        sec.items.append(Item("fail", str(e), ["enroll", "--fresh"], "Re-enrol"))

    # ---- keyring + PAM
    sec = Section("access", "Login, sudo and keyring"); S.append(sec)
    from .engine import keyring as kr
    ps = pammod.status()
    if ps["enabled"] and not ps.get("current"):
        sec.items.append(Item("warn", "The login setup is from an older version of Ward", ["pam", "enable"], "Upgrade"))
    elif ps["enabled"]:
        sec.items.append(Item("ok", "Face unlock is on for login, sudo and admin prompts" + (" (native module)" if ps.get("native") else " (pam_exec)")))
        # Pre-flight the user resolution: sudo/login authenticate the human (the login uid), and an
        # unlock only works if THAT user is enrolled. Catches the "sudo authenticated root → no-models"
        # class of bug before the user hits it at a password prompt.
        from .client import _human_user
        human = _human_user()
        if human and human != user:
            sec.items.append(Item("info", f"sudo and login look for {human}, who is logged in"))
        try:
            hstore = storemod.load(human, recognise.store_name(rk))
            if not hstore.models:
                sec.items.append(Item("warn", f"Face unlock is on, but {human} has no registered face",
                                      ["enroll", "--fresh"], "Register", "Login and sudo ask for the password until a face is registered."))
            else:
                sec.items.append(Item("ok", f"sudo and login recognise {human} ({len(hstore.models)} face models)"))
        except PermissionError:
            pass
        except storemod.StoreError:
            pass
    elif not pammod.has_shared_stack():
        sec.items.append(Item("fail", "Face unlock must be turned on in your system configuration",
                              detail="This system (NixOS, for example) manages logins itself. Use the Ward module or security.pam.services."))
    else:
        sec.items.append(Item("fail", "Face unlock is off", ["pam", "enable"], "Turn on"))
    if ps.get("howdy"):
        sec.items.append(Item("info", "Howdy is also on, so your face is checked twice", ["pam", "enable"], "Turn off Howdy"))
    ks = kr.status(user)
    dis = kr.disabled_keyring_lines()
    if dis:
        sec.items.append(Item("fail", "The keyring no longer opens at login: its lines were commented out", ["keyring", "repair"], "Repair", "Even a password login leaves the keyring locked until this is repaired."))
    if ps.get("native") and ks["enrolled"] and ks.get("kind") == "tpm2" and kr.root_is_encrypted():
        sec.items.append(Item("warn", "Unlocking the keyring by face takes 2 to 4 seconds",
                              ["keyring", "enable"], "Make it faster", "The TPM chip protects the password now. The key on your encrypted disk is instant, and survives firmware updates.", "keyring:slow"))
    elif ps.get("native") and ks["enrolled"]:
        sec.items.append(Item("ok", "A face login unlocks the keyring", state="keyring:on"))
    elif ks["enrolled"] is None:
        sec.items.append(Item("info", "Whether a face login unlocks the keyring: needs root to check", state="keyring:unknown"))
    elif not ps.get("native"):
        sec.items.append(Item("info", "Unlocking the keyring by face needs the native module (gcc and install.sh)", state="keyring:no-module"))
    elif cfg["behaviour"].get("skip_login"):
        sec.items.append(Item("info", "The first login uses the password, which unlocks the keyring", state="keyring:first-login"))
    else:
        sec.items.append(Item("warn", "Unlock the keyring by face", ["keyring", "enable"], "Turn on", "After a face login, the keyring still asks for your password the first time an app needs it.", "keyring:off"))

    # ---- resident engine (speed)
    try:
        from .cli import daemon_state
        ds = daemon_state()
        if ds["active"]:
            sec.items.append(Item("ok", "Face unlock is kept ready, so it starts at once"))
        elif ds["installed"]:
            sec.items.append(Item("warn", "Keep face unlock ready", ["daemon", "enable"], "Turn on", "Each unlock loads everything first now, which takes about a second longer."))
    except Exception:
        pass

    # ---- attempts
    sec = Section("attempts", "Attempts"); S.append(sec)
    from . import attempts
    rows = attempts.read(cfgmod.LOG_PATH, 20)
    if rows:
        sm = attempts.summary(rows); out["attempts"] = sm
        sec.items.append(Item("ok" if sm["accept_rate"] >= 0.9 else "warn",
                              f"{sm['accepted']} of the last {sm['attempts']} attempts unlocked" + ("; " + ", ".join(f"{reasons.label(k)}: {v}" for k, v in sm["reasons"].items()) if sm["reasons"] else "")))
        if sm["median_accept_ms"] is not None:
            sec.items.append(Item("ok" if sm["median_accept_ms"] <= 800 else "info", f"A normal unlock takes {sm['median_accept_ms'] / 1000:.1f} seconds"))
    elif os.path.exists(cfgmod.LOG_PATH) and not os.access(cfgmod.LOG_PATH, os.R_OK):
        sec.items.append(Item("info", f"Your account cannot read the attempt log ({cfgmod.LOG_PATH})"))
    else:
        sec.items.append(Item("info", "No attempts yet"))

    # ---- updates (cache only; `ward update` does the network check)
    from . import __version__, update as upd
    rec = upd.cached()
    sec = Section("updates", "Updates"); S.append(sec)
    if rec and upd.is_newer(rec["latest"]):
        sec.items.append(Item("warn", f"A newer Ward is available: {rec['latest']}", ["update"], "Check", f"You have {__version__}."))
    else:
        sec.items.append(Item("info", f"Ward {__version__}. Run `ward update` to check for a newer one"))

    # ---- compatibility
    sec = Section("compat", "Compatibility"); S.append(sec)
    sec.items.append(Item("info", f"Python {sys.version.split()[0]} · opencv {__import__('cv2').__version__} (YuNet {'yes' if det.yunet_available() else 'no'}) · dlib {'yes' if det.dlib is not None else 'no'}"))
    try:
        import gi; gi.require_version("Adw", "1"); from gi.repository import Adw  # noqa: F401
        import cairo  # noqa: F401  (appui draws with pycairo)
        sec.items.append(Item("ok", "GTK 4 and libadwaita are installed"))
    except Exception:
        sec.items.append(Item("warn", "GTK 4 and libadwaita are missing, so Ward uses text instead of windows"))
    sec.items.append(Item("info", f"gcc {('yes' if os.path.exists('/usr/include/errno.h') else 'yes, no libc headers') if shutil.which('gcc') else 'no'} · TPM chip {'yes' if kr.has_tpm() else 'no'} · encrypted disk {'yes' if kr.root_is_encrypted() else 'no'}"))
    return out


def problems(report: dict) -> int:
    return sum(1 for s in report["sections"] for i in s.items if i.level in ("warn", "fail"))
