"""Live evaluation ("lab"): run the recognition + liveness pipeline continuously and expose
every intermediate number, with the decision under the real security presets at once.

Used by `ward lab` (GTK window or text mode) to test reliability with other people, poses,
lighting, and spoof attempts, and to compare presets on the same frames. Nothing here
authenticates anything; it only observes.

The decision comes from policy.decide_from_signals — the SAME function auth uses — so the lab
tests exactly what sudo/login/polkit would decide, not a private copy that drifts.
"""
from __future__ import annotations

import csv
import os
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .. import hw
from . import brightness, config, policy as polmod, pose as posemod, store as storemod
from .auth import Engine
from .capture import Capture, CaptureError
from .liveness import Result, Vote

def _lab_dir() -> Path:
    """Recordings dir: WARD_LAB, else under WARD_ETC when that override is set (tests,
    unprivileged runs), else the system location."""
    if os.environ.get("WARD_LAB"):
        return Path(os.environ["WARD_LAB"])
    if os.environ.get("WARD_ETC"):
        return Path(os.environ["WARD_ETC"]) / "lab"
    return Path("/var/lib/ward/lab")


LAB_DIR = _lab_dir()

# The real shipping security presets, compared side by side. These resolve through the SAME knobs auth
# uses at attempt time (ward/engine/policy.py), so a column shows what that service would really decide.
POLICIES = ("convenience", "balanced", "strict")
POLICY_TEXT = {
    "convenience": "raw ≤ gate or the whitened path · one liveness PASS, no FAIL",
    "balanced": "+ RGB must agree when it sees you well · one PASS, no FAIL (default)",
    "strict": "gate −0.05 · RGB match required · no whitened path · a shadow/CNN PASS required",
}
KINDS = ("genuine", "impostor", "spoof")   # for FRR/FAR: who the recorded subject really is


@dataclass
class Sample:
    t: float
    subject: str
    primary: str
    faces: dict                      # spectrum -> bool
    raw: dict                        # spectrum -> raw distance | None
    label: dict                      # spectrum -> nearest model label
    wdist: dict                      # spectrum -> whitened distance | None
    wthr: dict                       # spectrum -> whitened threshold | None
    votes: list                      # [(voter, result, reason)]
    light: dict                      # spectrum -> face light state
    yaw: float | None
    pitch: float | None
    decisions: dict = field(default_factory=dict)   # preset -> bool (the real presets)
    reason: str = ""
    roll: float | None = None
    face_w: int | None = None                        # primary face box width, px (distance proxy)
    kind: str = "genuine"                            # genuine | impostor | spoof (for FRR/FAR)
    rgb_sees_well: bool = False                      # the colour camera saw the face well
    timings: dict = field(default_factory=dict)      # per-stage latency ms: capture/observe/recognise/liveness/pose

    def row(self) -> dict:
        r = {"time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.t)), "subject": self.subject,
             "kind": self.kind, "primary": self.primary}
        for sp in ("ir", "rgb"):
            r[f"{sp}_face"] = int(bool(self.faces.get(sp)))
            r[f"{sp}_raw"] = "" if self.raw.get(sp) is None else round(self.raw[sp], 3)
            r[f"{sp}_label"] = self.label.get(sp, "")
            r[f"{sp}_w"] = "" if self.wdist.get(sp) is None else round(self.wdist[sp], 3)
            r[f"{sp}_wthr"] = "" if self.wthr.get(sp) is None else round(self.wthr[sp], 3)
            r[f"{sp}_light"] = self.light.get(sp, "")
        r["votes"] = " ".join(f"{v}:{res}" for v, res, _ in self.votes)
        r["yaw"] = "" if self.yaw is None else round(self.yaw, 1)
        r["pitch"] = "" if self.pitch is None else round(self.pitch, 1)
        r["roll"] = "" if self.roll is None else round(self.roll, 1)
        r["face_w"] = "" if self.face_w is None else self.face_w
        for p in POLICIES:
            r[p] = int(bool(self.decisions.get(p)))
        for stage in ("capture", "observe", "recognise", "liveness", "pose"):
            r[f"ms_{stage}"] = self.timings.get(stage, "")
        r["reason"] = self.reason
        return r


class LiveEvaluator:
    """Rolling window over the last few frame-sets; call step() at camera rate."""

    def __init__(self, user: str, cfg: dict | None = None, window: int = 6):
        self.cfg = cfg or config.load()
        self.user = user
        self.engine = Engine(self.cfg)
        self.models = self.engine.models
        self.store = storemod.load(user, self.models.recogniser_name, self.models.distance_scale)
        self.window = window
        self.obs: dict[str, deque] = {}
        self.cap: Capture | None = None
        self.devices: dict[str, str] = {}
        self.primary = "ir"
        self.subject = "me"
        self.kind = "genuine"
        self.thresholds = {"certainty": float(self.cfg["recognition"]["certainty"]),
                           "rgb_certainty": float(self.cfg["recognition"]["rgb_certainty"]),
                           "hard_cap": float(self.cfg["recognition"].get("hard_cap", 0.55)),
                           "required_votes": int(self.cfg["liveness"]["required_votes"])}
        self.recording = False
        self._csv = None
        self._writer = None
        self.records: deque = deque(maxlen=10000)   # in-memory samples for the summary, with or without CSV recording
        self.recorder = None                       # replay.Recorder when --record-frames is on
        self.fps = 0.0
        self._fps_t, self._fps_n = time.monotonic(), 0

    # -- lifecycle ------------------------------------------------------------
    def open(self) -> None:
        hw.apply()                                 # bound the OpenCV thread count (keeps the loop responsive)
        paths, notes = config.camera_paths(self.cfg)
        self.notes = notes
        self.devices = {s: paths[s] for s in ("ir", "rgb") if paths.get(s)}
        if not self.devices:
            raise CaptureError("no configured camera connected")
        self.primary = "ir" if "ir" in self.devices else "rgb"
        self.cap = Capture(self.devices)
        self.cap.warm_up(5)
        self.obs = {s: deque(maxlen=self.window) for s in self.devices}
        self.models.preload()

    def record_frames(self, directory) -> Path:
        from .replay import Recorder
        self.recorder = Recorder(Path(directory))
        return self.recorder.dir

    def close(self) -> None:
        self.stop_recording()
        if self.recorder is not None:
            self.recorder.close(); self.recorder = None
        if self.cap:
            self.cap.close(); self.cap = None

    # -- recording --------------------------------------------------------------
    def start_recording(self, subject: str, kind: str = "genuine") -> Path:
        self.stop_recording()
        LAB_DIR.mkdir(parents=True, exist_ok=True)
        path = LAB_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{''.join(c if c.isalnum() else '_' for c in subject)}.csv"
        self._csv = open(path, "w", newline="")
        self._writer = None
        self.subject = subject
        self.kind = kind if kind in KINDS else "genuine"
        self.recording = True
        self.record_path = path
        return path

    def stop_recording(self) -> None:
        if self._csv:
            self._csv.close()
        self._csv = self._writer = None
        self.recording = False

    def _record(self, s: Sample) -> None:
        """Keep the sample in memory for the summary (always), and append it to the CSV when a named
        subject is being recorded. The in-memory ring means Ctrl+C always has a summary to show."""
        self.records.append(s)
        if self._csv:
            row = s.row()
            if self._writer is None:
                self._writer = csv.DictWriter(self._csv, fieldnames=list(row))
                self._writer.writeheader()
            self._writer.writerow(row)
            self._csv.flush()

    # -- evaluation ---------------------------------------------------------------
    def step(self) -> Sample | None:
        if self.cap is None:
            return None
        clk = time.monotonic
        t_cap = clk()
        fs = self.cap.read_set()
        if not fs:
            return None
        if self.recorder is not None:
            self.recorder.write(fs)
        cams, rec, live = self.cfg["cameras"], self.cfg["recognition"], self.cfg["liveness"]
        t_obs = clk()
        for s, fr in fs.items():
            prev = next((o.box for o in reversed(self.obs[s]) if o.box is not None), None)
            self.obs[s].append(self.engine._observe(fr, s, cams, rec, prev, self.cap))
        self._fps_n += 1
        if time.monotonic() - self._fps_t >= 1.0:
            self.fps = self._fps_n / (time.monotonic() - self._fps_t); self._fps_n, self._fps_t = 0, time.monotonic()

        obs = {s: list(d) for s, d in self.obs.items()}
        st = self.store
        faces, raw, label, wd, wthr, light = {}, {}, {}, {}, {}, {}
        fused = {}
        t_rec = clk()
        for s, lst in obs.items():
            last = lst[-1] if lst else None
            faces[s] = bool(last and last.box is not None)
            light[s] = last.light if last else ""
            f = self.engine._fused(lst, rec["fusion_frames"])
            fused[s] = f
            if f is not None and st.by_spectrum(s):
                d, lab = st.min_distance(f, s)
                raw[s], label[s] = d, lab or ""
                w, thr = st.wdist(f, s)
                wd[s], wthr[s] = w, thr
            else:
                raw[s] = None; label[s] = ""; wd[s] = None; wthr[s] = None
        rgb_sees_well = any(o.light in ("ok", "bright") and o.embedding is not None for o in obs.get("rgb", [])[-3:])
        self.engine._shadow_done = None   # each lab sample is an independent attempt: don't freeze the first shadow vote (authenticate resets this per attempt; the lab reuses one Engine across samples)
        t_live = clk()
        votes_v = self.engine._liveness(st, obs, self.devices, live) if any(faces.values()) else []
        votes = [(v.voter, v.result.value, v.reason) for v in votes_v]
        # pose of the primary face (display convention not needed here: camera angles)
        yaw = pitch = roll = None
        face_w = None
        t_pose = clk()
        lst = obs.get(self.primary, [])
        last = lst[-1] if lst else None
        if last is not None and last.box is not None:
            face_w = int(last.box.w)
            try:
                lm = self.models.landmarks68(brightness.normalise(last.frame.gray, last.quality.mean), last.box)
                shape = np.array(st.calib["shape3d"]) if st.calib.get("shape3d") else None
                neutral = posemod.Neutral(st.calib["neutral_ratios"]) if st.calib.get("neutral_ratios") else None
                p = posemod.estimate(lm, last.frame.gray.shape[1], last.frame.gray.shape[0], shape3d=shape, neutral=neutral)
                if p is not None:
                    yaw, pitch, roll = p.yaw, p.pitch, p.roll
                    if shape is not None and st.calib.get("pose_offset"):
                        yaw -= float(st.calib["pose_offset"][0]); pitch -= float(st.calib["pose_offset"][1])
            except Exception:
                pass
        t_end = clk()
        timings = {"capture": round((t_obs - t_cap) * 1000, 1), "observe": round((t_rec - t_obs) * 1000, 1),
                   "recognise": round((t_live - t_rec) * 1000, 1), "liveness": round((t_pose - t_live) * 1000, 1),
                   "pose": round((t_end - t_pose) * 1000, 1)}
        sample = Sample(time.time(), self.subject, self.primary, faces, raw, label, wd, wthr, votes, light,
                        yaw, pitch, roll=roll, face_w=face_w, kind=self.kind, rgb_sees_well=rgb_sees_well, timings=timings)
        sample.decisions, sample.reason = self.decide(sample)
        if any(faces.values()):
            self._record(sample)          # always kept in memory; CSV only when recording a named subject
        self.last = sample
        self.last_frames = fs
        self.last_obs = obs
        self.last_fused = fused
        return sample

    # -- decision -----------------------------------------------------------------
    def _knobs(self, level: str) -> dict:
        """Resolve preset `level` against the CURRENT (slider-adjusted) base gates — mirrors
        policy.effective() but sourced from self.thresholds so the live sliders move every preset."""
        th = self.thresholds
        p = polmod.PRESETS[level]
        rec, live = self.cfg["recognition"], self.cfg["liveness"]
        gate = min(th["certainty"] + p["gate_delta"], p["gate_max"])
        rgb_gate = min(th["rgb_certainty"] + p["gate_delta"], p["gate_max"])
        return {
            "certainty": round(gate, 3), "rgb_certainty": round(rgb_gate, 3),
            "whitened": bool(rec.get("whitened", False)) and p["whitened"],
            "hard_cap": th["hard_cap"],
            "require_rgb_match": bool(rec.get("require_rgb_match", False)) or p["require_rgb_match"],
            "rgb_when_bright": p["rgb_when_bright"],
            "required_votes": 1 if level == "convenience" else max(int(th["required_votes"]), p["required_votes"]),
            "need_strong_voter": p["need_strong_voter"],
            "require_liveness_when_available": bool(live.get("require_liveness_when_available", False)),
            "accept_strong_when_saturated": bool(live.get("accept_strong_when_saturated", False)),
        }

    def decide(self, s: Sample) -> tuple[dict, str]:
        """Every real preset on one sample via the shared decision (policy.decide_from_signals) — the
        same accept/reject auth computes — using the current (slider-adjusted) thresholds."""
        prim = s.primary if s.raw.get(s.primary) is not None else ("rgb" if s.raw.get("rgb") is not None else s.primary)
        r = s.raw.get(prim)
        if r is None:
            return {p: False for p in POLICIES}, "no face"
        dpair = {"ir": s.raw.get("ir"), "rgb": s.raw.get("rgb")}
        wdists = {"ir": s.wdist.get("ir"), "rgb": s.wdist.get("rgb")}
        wthrs = {"ir": s.wthr.get("ir"), "rgb": s.wthr.get("rgb")}
        votes = [Vote(v, Result(res), reason) for v, res, reason in s.votes]
        devs = getattr(self, "devices", None) or {sp: True for sp in ("ir", "rgb") if s.faces.get(sp)}
        results = {}
        for level in POLICIES:
            recog, ok, _carve = polmod.decide_from_signals(self._knobs(level), prim, devs, dpair, wdists, wthrs,
                                                            votes, s.rgb_sees_well, privileged=False)
            results[level] = (recog, ok)
        decisions = {level: ok for level, (_recog, ok) in results.items()}
        recog_b, ok_b = results["balanced"]
        note = "accept" if ok_b else ("recognised · liveness hold" if recog_b else "no match")
        return decisions, f"{prim}={r:.2f} · balanced: {note}"

    # -- summary ------------------------------------------------------------------
    def summary(self) -> list[dict]:
        """Per subject: samples, kind, accept rate per REAL preset, and per-spectrum raw/whitened stats
        (fixed to report IR and RGB separately, not just the first sample's primary)."""
        by: dict[str, list[Sample]] = {}
        for s in self.records:
            by.setdefault(s.subject, []).append(s)
        out = []
        for subject, lst in by.items():
            kinds = [s.kind for s in lst]
            row = {"subject": subject, "n": len(lst), "kind": max(set(kinds), key=kinds.count)}
            for p in POLICIES:
                row[p] = sum(1 for s in lst if s.decisions.get(p)) / len(lst)
            for sp in ("ir", "rgb"):
                raws = [s.raw[sp] for s in lst if s.raw.get(sp) is not None]
                wds = [s.wdist[sp] / s.wthr[sp] for s in lst if s.wdist.get(sp) is not None and s.wthr.get(sp)]
                row[f"{sp}_raw_median"] = float(np.median(raws)) if raws else None
                row[f"{sp}_raw_min"] = float(np.min(raws)) if raws else None
                row[f"{sp}_w_median"] = float(np.median(wds)) if wds else None
            out.append(row)
        return out


def format_summary(rows: list[dict]) -> str:
    if not rows:
        return "no recorded samples"
    g = lambda r, k: (r.get(k) if r.get(k) is not None else float("nan"))
    header = f"{'subject':<14}{'kind':>9}{'n':>5}  " + " ".join(f"{p[:8]:>8}" for p in POLICIES) + f"   {'ir med':>7}{'ir min':>7}{'w/thr':>6}"
    lines = [header]
    for r in rows:
        acc = " ".join(f"{r[p] * 100:>7.0f}%" for p in POLICIES)
        lines.append(f"{r['subject']:<14}{r['kind']:>9}{r['n']:>5}  {acc}   "
                     f"{g(r, 'ir_raw_median'):>7.2f}{g(r, 'ir_raw_min'):>7.2f}{g(r, 'ir_w_median'):>6.2f}")
    return "\n".join(lines)
