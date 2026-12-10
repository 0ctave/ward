"""Security policy (DESIGN.md §6.8): presets, per-service overrides, and the spoof lockout.

ward is convenience-grade authentication with a password behind it. The policy makes the
trade-off explicit and tunable instead of scattered over a dozen keys:

    convenience   raw ≤ gate or whitened path · ≥ 1 PASS, 0 FAIL · learning on
    balanced      + RGB match required when the colour camera sees the face well · ≥ 1 PASS,
                    0 FAIL · learning on (strict novelty)                             ← default
    strict        gate tightened by 0.05 (never above 0.35), RGB match required, whitened path
                    off · ≥ 1 PASS that is shadow or the CNN, 0 FAIL · learning off

Honest note on `required_votes`: `balanced` carries `required_votes = 2`, but in `_decide` an
accept needs only ONE PASS (and zero FAILs) — when the other enabled voters all ABSTAIN, as they
do on a typical IR-only night unlock (cross-spectrum is usually the sole non-abstaining voter),
the engine accepts on that single PASS by design, so a working night unlock is never blocked.
`required_votes = 2` is therefore a soft ceiling, not a hard two-of-two gate; raising it to a real
two-voter requirement is a deliberate opt-in (see CLAUDE.md / DESIGN §6.5), not the default.
`strict` differs by additionally requiring that the one PASS come from a STRONG voter (shadow/CNN).

`effective(cfg, service)` resolves the level for one PAM service (`security.policy_sudo`,
`policy_polkit`, `policy_login`, `policy_unlock` override the default) and returns the
recognition/liveness knobs the engine uses for THIS attempt — the config file itself is never
rewritten by an unlock.

Lockout: `security.lockout_failures` liveness FAILs (spoof signals — never "no face" or a
plain no-match) within `security.lockout_minutes` pause face unlock for that user for
`lockout_minutes`. The password path is untouched; a lockout can only ever fall to it.
"""
from __future__ import annotations

import time
from datetime import datetime

LEVELS = ("convenience", "balanced", "strict", "off")

PRESETS = {
    "convenience": {"require_rgb_match": False, "rgb_when_bright": False, "whitened": True,
                    "required_votes": 1, "need_strong_voter": False, "learn": True, "gate_delta": 0.0, "gate_max": 0.45},
    "balanced":    {"require_rgb_match": False, "rgb_when_bright": True, "whitened": True,
                    "required_votes": 2, "need_strong_voter": False, "learn": True, "gate_delta": 0.0, "gate_max": 0.45},
    "strict":      {"require_rgb_match": True, "rgb_when_bright": True, "whitened": False,
                    "required_votes": 2, "need_strong_voter": True, "learn": False, "gate_delta": -0.05, "gate_max": 0.35},
}
STRONG_VOTERS = ("shadow", "cnn", "active_ir")   # active_ir is a hardware-rooted challenge → counts as a strong voter and satisfies strict's need_strong_voter
SPOOF_VOTERS = ("cross", "shadow", "cnn", "active_ir")   # a FAIL from these is sticky for the attempt (motion stays soft); active_ir included so enabling only active_ir+motion still gives real anti-spoof backing
SPOOF_TAIL_BYTES = 1 << 20
SERVICE_KEYS = {"sudo": "policy_sudo", "sudo-i": "policy_sudo", "su": "policy_sudo", "su-l": "policy_sudo", "doas": "policy_sudo",
                "polkit-1": "policy_polkit", "gdm-password": "policy_unlock", "kde": "policy_unlock", "sddm": "policy_login",
                "lightdm": "policy_login", "login": "policy_login", "greetd": "policy_login",
                "cosmic-greeter": "policy_login"}


def level_for(cfg: dict, service: str = "") -> str:
    sec = cfg.get("security", {})
    key = SERVICE_KEYS.get((service or "").lower(), "")
    lvl = (sec.get(key) if key else "") or sec.get("policy", "balanced")
    return lvl if lvl in LEVELS else "balanced"


def effective(cfg: dict, service: str = "") -> dict:
    """Resolved knobs for one attempt: {'level', 'certainty', 'rgb_certainty', 'whitened',
    'require_rgb_match', 'rgb_when_bright', 'required_votes', 'need_strong_voter', 'learn', 'off'}."""
    lvl = level_for(cfg, service)
    rec, live, beh = cfg["recognition"], cfg["liveness"], cfg["behaviour"]
    if lvl == "off":
        return {"level": "off", "off": True}
    p = PRESETS[lvl]
    gate = min(float(rec["certainty"]) + p["gate_delta"], p["gate_max"])
    rgb_gate = min(float(rec["rgb_certainty"]) + p["gate_delta"], p["gate_max"])
    return {"level": lvl, "off": False,
            "certainty": round(gate, 3), "rgb_certainty": round(rgb_gate, 3),
            "whitened": bool(rec.get("whitened", False)) and p["whitened"],
            "require_rgb_match": bool(rec.get("require_rgb_match", False)) or p["require_rgb_match"],
            "rgb_when_bright": p["rgb_when_bright"],
            "required_votes": max(int(live.get("required_votes", 2)), p["required_votes"]) if lvl != "convenience" else 1,
            "need_strong_voter": p["need_strong_voter"],
            "learn": bool(beh.get("learn", True)) and p["learn"]}


def apply_preset(cfg: dict, level: str) -> dict:
    """`ward tune policy X`: record the level; the presets are resolved at attempt time so the
    measured gate (calibration) stays the source of truth. Returns what changed."""
    if level not in LEVELS:
        raise ValueError(f"policy must be one of {', '.join(LEVELS)}")
    sec = cfg.setdefault("security", {})
    old = sec.get("policy", "balanced")
    sec["policy"] = level
    return {"security.policy": (old, level)}


def describe(level: str) -> str:
    return {"convenience": "raw gate or whitened path · one liveness PASS · learning on",
            "balanced": "RGB must agree when it sees you well · one liveness PASS, no FAILs · learning on",
            "strict": "gate −0.05 (≤ 0.35) · RGB match required · no whitened path · shadow/CNN PASS required · learning off",
            "off": "face unlock disabled for this service"}.get(level, level)


# -- the accept/reject decision (shared by Engine._decide and the lab) -----------------------------
# PURE functions of the per-attempt SIGNALS — raw distances, whitened distances + thresholds, the
# liveness votes, and the resolved knobs. No camera, no store. Engine._decide computes the signals
# from the store and cameras and calls these; the lab computes them from a recorded Sample and calls
# the SAME functions, so the lab tests exactly what auth decides instead of a drifting private copy.
from .liveness import Result   # noqa: E402  (local to the decision section; liveness never imports policy)

STRONG_MARGIN = 0.03        # near-gate band width; a privileged near-gate accept is "low confidence"
SAT_STRONG_MARGIN = 0.05    # saturation carve-out needs a match this far inside the gate (> STRONG_MARGIN)
SHADOW_VOTER = "shadow"


def recognised_gate(raw, gate, whitened, hard_cap, wd, thr):
    """Gate decision for ONE spectrum (DESIGN §6.5a): raw ≤ gate, or — when the store has whitening —
    the within-class whitened distance under a hard raw cap. wd/thr = the store's whitened distance
    and its threshold (None when there is no whitening). Returns (ok, (wd_used, thr_used))."""
    if raw is None:
        return False, (None, None)
    if raw <= gate:
        return True, ((wd, thr) if whitened else (None, None))
    if whitened and raw <= hard_cap:
        if wd is not None and wd <= thr:
            return True, (wd, thr)
        return False, (wd, thr)
    return False, (None, None)


def accept_votes(votes, required_votes, need_strong, require_when_available):
    """The liveness vote decision (§7): a FAIL always rejects; strict needs a STRONG_VOTERS PASS; with
    nothing enabled recognition alone carries; otherwise enough PASSes, or one PASS when the rest
    abstain (degraded profile), or — when nothing passed — only if liveness is not required."""
    n_pass = sum(v.result == Result.PASS for v in votes)
    n_fail = sum(v.result == Result.FAIL for v in votes)
    enabled = len(votes)
    required = min(required_votes, enabled)
    strong = any(v.result == Result.PASS and v.voter in STRONG_VOTERS for v in votes)
    if n_fail:
        return False
    if need_strong and not strong:
        return False            # strict: a shadow-test or CNN PASS is mandatory
    if enabled == 0:
        return True
    if n_pass >= required:
        return True
    if n_pass >= 1:
        return True             # everything else abstained (degraded profile)
    return not require_when_available


def low_confidence(primary, device_spectra, deciding, deciding_gate, privileged):
    """P4: a LOW-CONFIDENCE accept motion alone must not carry. A FLIP to RGB (an IR device present
    but its face went dark) always counts; a NEAR-GATE match counts only on privileged services."""
    if primary == "rgb" and "ir" in device_spectra:
        return True
    if not privileged:
        return False
    return deciding is not None and deciding > deciding_gate - STRONG_MARGIN


def spoof_backed(votes, low_conf):
    """P4: a low-confidence accept must be carried by a real anti-spoof voter (SPOOF_VOTERS PASS), not
    `motion` alone. False only when low-confidence AND an anti-spoof voter ran but none passed."""
    if not low_conf:
        return True
    present = any(v.voter in SPOOF_VOTERS for v in votes)
    passed = any(v.result == Result.PASS and v.voter in SPOOF_VOTERS for v in votes)
    return passed or not present


def saturated_strong_match(votes, deciding, deciding_gate):
    """Opt-in carve-out: a match WELL inside the gate, no FAIL/PASS voter, and shadow abstained
    specifically on a saturated (blown) IR face."""
    if deciding is None or deciding > deciding_gate - SAT_STRONG_MARGIN:
        return False
    if any(v.result in (Result.FAIL, Result.PASS) for v in votes):
        return False
    return any(v.voter == SHADOW_VOTER and v.result == Result.ABSTAIN
               and "saturat" in v.reason.lower() for v in votes)


def recognise(knobs, primary, device_spectra, dists, wdists, wthrs, rgb_sees_well):
    """Whole-attempt recognition incl. the 'RGB must agree' second factor. `device_spectra` is any
    container supporting `in` (a dict of devices works — its keys). Returns (recognised, rec_map)."""
    rec = {}
    for sp in ("ir", "rgb"):
        gate = knobs["certainty"] if sp == "ir" else knobs["rgb_certainty"]
        rec[sp], _w = recognised_gate(dists.get(sp), gate, knobs.get("whitened", False),
                                      knobs.get("hard_cap", 0.55), wdists.get(sp), wthrs.get(sp))
    out = rec["ir"] if primary == "ir" else rec["rgb"]
    if primary == "ir" and (knobs.get("require_rgb_match")
                            or (knobs.get("rgb_when_bright") and rgb_sees_well and "rgb" in device_spectra)):
        out = out and rec["rgb"]   # balanced/strict: the colour camera must agree when it can see you
    return out, rec


def accept(knobs, primary, device_spectra, dists, votes, privileged):
    """The liveness + confidence decision once recognised. Returns (accepted, carve_out_applied)."""
    ok = accept_votes(votes, knobs["required_votes"], knobs.get("need_strong_voter"),
                      knobs.get("require_liveness_when_available"))
    deciding = dists.get(primary)
    gate = knobs["certainty"] if primary == "ir" else knobs["rgb_certainty"]
    if ok and not spoof_backed(votes, low_confidence(primary, device_spectra, deciding, gate, privileged)):
        ok = False
    carve = False
    if not ok and knobs.get("accept_strong_when_saturated") and saturated_strong_match(votes, deciding, gate):
        ok, carve = True, True
    return ok, carve


def decide_from_signals(knobs, primary, device_spectra, dists, wdists, wthrs, votes, rgb_sees_well, privileged):
    """The full accept/reject decision from per-attempt SIGNALS — the single source of truth shared by
    the engine and the lab. Returns (recognised, accepted, carve_out). `votes` are the already-computed
    liveness votes (the lab computes them for every frame; the engine runs liveness only once a frame
    is recognised, so it calls recognise()+accept() directly rather than this)."""
    recog, _rec = recognise(knobs, primary, device_spectra, dists, wdists, wthrs, rgb_sees_well)
    if not recog:
        return False, False, False
    ok, carve = accept(knobs, primary, device_spectra, dists, votes, privileged)
    return True, ok, carve


# -- lockout ---------------------------------------------------------------------------------------
def spoof_times(log_path, user: str, since_s: float) -> list[float]:
    """Timestamps (epoch) of liveness FAIL results for `user` in the last `since_s` seconds."""
    out: list[float] = []
    # a byte tail, filtered by TIME below: a fixed line count let other users' and services'
    # attempts push a user's spoof lines out of view (1 MB ≈ 5000+ attempts)
    try:
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - SPOOF_TAIL_BYTES))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return out
    now = time.time()
    for ln in lines:
        if f"user={user} " not in ln or "result=spoof" not in ln:
            continue
        try:
            ts = datetime.strptime(ln[:19], "%Y-%m-%dT%H:%M:%S").timestamp()
        except ValueError:
            continue
        if now - ts <= since_s:
            out.append(ts)
    return out


def locked_out(cfg: dict, log_path, user: str) -> tuple[bool, int]:
    """(locked, seconds remaining). N spoof FAILs within lockout_minutes → paused for lockout_minutes."""
    sec = cfg.get("security", {})
    n = int(sec.get("lockout_failures", 0) or 0)
    minutes = float(sec.get("lockout_minutes", 15) or 15)
    if n <= 0:
        return False, 0
    times = spoof_times(log_path, user, minutes * 60)
    if len(times) < n:
        return False, 0
    remaining = int(minutes * 60 - (time.time() - max(times)))
    return True, max(0, remaining)
