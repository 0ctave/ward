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
import sys
import time
from collections import deque, namedtuple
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

# Live-view embed throttle (ms). The dlib embedding (~85 ms) holds the GIL, so doing it every frame
# stalls the preview continuously. When NOT recording, re-embed+evaluate at most this often and keep
# the preview fresh in between — the numbers refresh several times a second, the video stays smooth.
EVAL_INTERVAL_MS = 200
POLICY_TEXT = {
    "convenience": "raw ≤ gate or the whitened path · one liveness PASS, no FAIL",
    "balanced": "+ RGB must agree when it sees you well · one PASS, no FAIL (default)",
    "strict": "gate −0.05 · RGB match required · no whitened path · a shadow/CNN PASS required",
}
KINDS = ("genuine", "impostor", "spoof")   # for FRR/FAR: who the recorded subject really is

# What the preview needs from an observation: just a frame to draw and a face box to outline. The lab
# window reads last_obs[view][-1].frame / .box (ward/appui.py). In worker mode the parent fills this
# with a cheap YuNet detect every frame (no dlib) so the overlay box tracks at camera rate while the
# numbers trail by one embed; the in-process path fills it the same way. Keeps appui unchanged.
_LightObs = namedtuple("_LightObs", ["frame", "box"])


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
    recognised: dict = field(default_factory=dict)   # spectrum -> recognised? (balanced gate) for IR/RGB agreement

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
        self._last_eval = 0.0     # live-view embed throttle (see step): keeps the preview smooth
        self.last = None          # last evaluated Sample (reused on throttled frames)
        self.last_frames: dict = {}
        self.last_obs: dict = {}
        self.last_fused: dict = {}
        self.n_steps = 0          # total frame-sets processed and how many carried a face (for face_fraction)
        self.n_face = 0
        # Worker-process embed (lab window only; opt-in via open(worker=True)). The GIL-heavy
        # evaluate() runs in a spawn child so the preview stays smooth; the in-process throttled
        # path above is the fallback. None = run everything in-process (today's known-good path).
        self._worker = None
        self._seq = 0             # monotonic submit counter for in-order result attribution
        self._respawns = 0
        self._prev_box: dict = {}  # last preview box per spectrum, to seed the cheap parent-side detect
        self._last_capture_ms = 0.0
        self._worker_err_logged = False

    # -- lifecycle ------------------------------------------------------------
    def open(self, worker: bool = False) -> None:
        """Open the cameras. `worker=True` (the lab window) also spawns a background process for the
        GIL-heavy embed so the live preview stays smooth; text mode and `ward calibrate` pass False and
        run fully in-process (they read last_fused synchronously, which the worker can't provide).
        WARD_LAB_WORKER=0 forces the worker off everywhere (tests, debugging)."""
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
        want_worker = worker and os.environ.get("WARD_LAB_WORKER") != "0"
        self._worker = self._make_worker() if want_worker else None
        if self._worker is None:
            self.models.preload()                  # in-process path embeds here; warm dlib up front
        # else: the parent only needs YuNet for the preview box (loads lazily); dlib lives in the child.

    def record_frames(self, directory) -> Path:
        from .replay import Recorder
        self.recorder = Recorder(Path(directory))
        return self.recorder.dir

    def close(self) -> None:
        self.stop_recording()
        if self._worker is not None:               # before cap.close(): a wedged child must never hang
            try:                                   # shutdown, and the camera must be released cleanly
                self._worker.close()
            except Exception:
                pass
            self._worker = None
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
        """One live step. Reads a frame-set, keeps the preview fresh at camera rate (cheap YuNet box,
        no dlib), then produces the measured numbers. With a worker it submits the frame-set and drains
        finished results asynchronously (the preview never waits on the ~85 ms embed); otherwise it runs
        the throttled in-process pipeline — which is also the fallback whenever the worker is absent or
        has died. Recording always uses the dense in-process path so no recorded sample is dropped."""
        if self.cap is None:
            return None
        clk = time.monotonic
        t_cap = clk()
        fs = self.cap.read_set()
        if not fs:
            return None
        self._last_capture_ms = round((clk() - t_cap) * 1000, 1)
        if self.recorder is not None:
            self.recorder.write(fs)
        self.last_frames = fs
        self._fps_n += 1
        if clk() - self._fps_t >= 1.0:
            self.fps = self._fps_n / (clk() - self._fps_t); self._fps_n, self._fps_t = 0, clk()
        # Camera-rate preview overlay: a cheap detect per spectrum (YuNet ~4 ms, no dlib). The box
        # tracks the live frame even while the numbers (from the worker) trail by one embed.
        recording = self.recording or self.recorder is not None
        # In worker mode evaluate() runs in the child with no camera, so auth's exposure steering would
        # be lost; drive the real device here at camera rate instead. In every in-process case evaluate()
        # already steers via _observe(cap), so steer here only in the async worker path (never doubled).
        steer = self._worker is not None and not recording and self.cap is not None
        for sp, fr in fs.items():
            try:
                box = self.models.detect(fr.gray, self._prev_box.get(sp))
            except Exception:
                box = None
            self._prev_box[sp] = box
            self.last_obs[sp] = [_LightObs(fr, box)]
            if steer and box is not None:
                try:
                    self.cap.meter(sp, fr.gray, box)   # meter + steer; a no-op unless the camera takes manual exposure
                except Exception:
                    pass

        if recording or self._worker is None:
            # In-process path (today's known-good). Throttle only when NOT recording; recording forces
            # a dense evaluation of every frame so recorded samples stay complete.
            due = recording or self.last is None or (t_cap - self._last_eval) * 1000 >= EVAL_INTERVAL_MS
            if not due:
                return self.last
            self._last_eval = t_cap
            return self._finish(self.evaluate(fs, self.cap))

        # Worker path: the child owns the GIL-heavy embed. Submit the freshest set (dropped silently if
        # the child is still busy — backpressure, never blocks) and absorb whatever finished.
        if not self._worker.alive:
            self._respawn_or_disable_worker()
            return self.last if self.last is not None else self._empty_sample()
        self._worker.submit(self._seq, fs); self._seq += 1
        for kind, _seq, payload in self._worker.drain():
            if kind == "ok":
                self._finish(payload)
            else:
                self._log_worker_error(payload)
        return self.last if self.last is not None else self._empty_sample()

    def evaluate(self, fs: dict, cap=None) -> Sample:
        """The GIL-heavy pipeline for one frame-set: observe (detect + embed) → fuse → recognise →
        liveness → pose. Appends to self.obs for multi-frame fusion and returns a Sample with the
        measured facts but decisions/reason unset (the parent fills those from live thresholds). Pure
        apart from self.obs, so it runs identically in the parent (cap=self.cap) or the worker process
        (cap=None — no camera there, so exposure metering falls back to the frame)."""
        clk = time.monotonic
        cams, rec, live = self.cfg["cameras"], self.cfg["recognition"], self.cfg["liveness"]
        t_obs = clk()
        for s, fr in fs.items():
            if s not in self.obs:
                self.obs[s] = deque(maxlen=self.window)
            prev = next((o.box for o in reversed(self.obs[s]) if o.box is not None), None)
            self.obs[s].append(self.engine._observe(fr, s, cams, rec, prev, cap))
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
        timings = {"observe": round((t_rec - t_obs) * 1000, 1),
                   "recognise": round((t_live - t_rec) * 1000, 1), "liveness": round((t_pose - t_live) * 1000, 1),
                   "pose": round((t_end - t_pose) * 1000, 1)}
        self.last_fused = fused           # parent-side only matters on the in-process path (calibration reads it)
        return Sample(time.time(), self.subject, self.primary, faces, raw, label, wd, wthr, votes, light,
                      yaw, pitch, roll=roll, face_w=face_w, kind=self.kind, rgb_sees_well=rgb_sees_well, timings=timings)

    def _finish(self, sample: Sample) -> Sample:
        """Stamp a freshly-evaluated Sample with the live parent state (subject/kind, the preset
        decisions under the current slider thresholds, the capture time), count it and record it. Runs
        in the parent for both paths, so the sliders and the 3-policy decision stay instant and local."""
        sample.subject = self.subject
        sample.kind = self.kind
        sample.timings.setdefault("capture", self._last_capture_ms)
        sample.decisions, sample.reason = self.decide(sample)
        self.n_steps += 1
        if any(sample.faces.values()):
            self.n_face += 1
            self._record(sample)          # always kept in memory; CSV only when recording a named subject
        self.last = sample
        return sample

    def _empty_sample(self) -> Sample:
        """A transient no-face Sample so the preview renders from the first frame, before the worker has
        returned anything. Not recorded and not stored as self.last."""
        return Sample(time.time(), self.subject, self.primary, {}, {}, {}, {}, {}, [], {}, None, None, kind=self.kind)

    # -- worker process (lab window only) -----------------------------------------
    def _make_worker(self, factory=None):
        """Spawn the embed worker, or return None on any failure (fall back to in-process, never raise —
        the lab window must not crash just because a background process couldn't start)."""
        try:
            return (factory or _LabWorker)(self.user, self.cfg, self.devices, self.primary, self.window)
        except Exception as e:                       # pragma: no cover - spawn failure is environment-specific
            print(f"ward lab: embed worker unavailable ({e}); the preview will embed in-process", file=sys.stderr)
            return None

    def _respawn_or_disable_worker(self) -> None:
        """The child died. Restart it up to twice (a fresh child only loses in-flight jobs and a few
        frames of fusion history — all durable state is parent-owned), then coast on the in-process
        throttled path for good."""
        code = getattr(getattr(self._worker, "proc", None), "exitcode", None)
        if self._respawns < 2:
            self._respawns += 1
            print(f"ward lab: embed worker exited (code {code}); restarting ({self._respawns}/2)", file=sys.stderr)
            self._worker = self._make_worker()
        else:
            print("ward lab: embed worker keeps dying; embedding in-process from here", file=sys.stderr)
            self._worker = None

    def _log_worker_error(self, tb: str) -> None:
        if not self._worker_err_logged:
            self._worker_err_logged = True
            print(f"ward lab: a frame failed in the embed worker (further such errors silenced):\n{tb}", file=sys.stderr)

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
        _out, rec_map = polmod.recognise(self._knobs("balanced"), prim, devs, dpair, wdists, wthrs, s.rgb_sees_well)
        s.recognised = rec_map                        # per-spectrum recognition, for IR/RGB agreement insight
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

    def face_fraction(self) -> float:
        """Fraction of processed frame-sets that carried a usable face — a basic liveness-of-session
        signal (a low number means the camera rarely sees you)."""
        return (self.n_face / self.n_steps) if self.n_steps else 0.0


# -- embed worker process (lab window live preview) -----------------------------------------------
#
# The live preview must stay smooth, but dlib embeddings hold the GIL for ~85 ms — on the UI thread
# that stalls everything. So the GIL-heavy evaluate() runs in a spawn child (mirrors gui._Sampler):
# the parent streams raw frame-sets down a bounded queue and drains Samples back. Only picklable data
# crosses — numpy frames down, a Sample of scalars up; no camera, cv2, dlib or GTK object is ever
# pickled. The child builds its own Engine/Models/Store from (user, cfg). Spawn (not fork) because the
# parent already holds the camera + GTK; keep this module import-time side-effect-free (spawn re-imports
# it) — ward/__main__.py's `if __name__ == "__main__"` guard stops the CLI from re-running in the child.

def _lab_worker_main(req, res, user, cfg, devices, primary, window) -> None:
    """Child entrypoint: build an evaluator with no camera, then embed whatever frame-sets arrive."""
    import traceback
    from .. import hw
    hw.apply()                                       # NON-NEGOTIABLE: else the parent + child both grab
    ev = LiveEvaluator(user, cfg, window)            # every core and the embed balloons ~85 ms -> ~500 ms
    ev.devices = dict(devices)
    ev.primary = primary
    ev.obs = {s: deque(maxlen=window) for s in devices}
    ev.models.preload()
    while True:
        job = req.get()
        if job is None:                              # sentinel: clean shutdown
            break
        _tag, seq, fs = job
        try:
            res.put(("ok", seq, ev.evaluate(fs, cap=None)))
        except Exception:                            # one bad frame must never kill the worker
            res.put(("err", seq, traceback.format_exc()))


class _LabWorker:
    """Parent-side handle for the embed child — same spawn/queue/cancel_join_thread/daemon/None-sentinel
    shape as gui._Sampler. submit() never blocks (drops when the child is busy); drain() is non-blocking;
    close() drains in-flight work, then stops the child."""

    def __init__(self, user: str, cfg: dict, devices: dict, primary: str, window: int):
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        self.req = ctx.Queue(maxsize=1)              # live view only wants the freshest set; drop stale
        self.res = ctx.Queue()
        self.req.cancel_join_thread()                # a dead child must never block interpreter exit
        self.res.cancel_join_thread()
        self.proc = ctx.Process(target=_lab_worker_main,
                                args=(self.req, self.res, user, cfg, devices, primary, window), daemon=True)
        self.proc.start()
        self.pending = 0

    @property
    def alive(self) -> bool:
        return self.proc.is_alive()

    def submit(self, seq: int, fs: dict) -> bool:
        import queue
        try:
            self.req.put_nowait(("frame", seq, fs))
        except queue.Full:
            return False
        self.pending += 1
        return True

    def drain(self) -> list:
        import queue
        out = []
        while True:
            try:
                out.append(self.res.get_nowait())
            except queue.Empty:
                break
        self.pending = max(0, self.pending - len(out))
        return out

    def close(self, timeout: float = 3.0) -> list:
        import queue
        drained = []
        end = time.monotonic() + timeout
        while self.pending > 0 and self.proc.is_alive() and time.monotonic() < end:
            drained += self.drain()
            if self.pending > 0:
                time.sleep(0.02)
        try:
            self.req.put_nowait(None)
        except queue.Full:
            pass
        self.proc.join(1.0)
        if self.proc.is_alive():
            self.proc.terminate()
        return drained


# -- insight aggregators (pure; over recorded Samples — the data the lab Insights view charts) --------
#
# Each takes an iterable of Sample and returns plain dicts/lists, so the GUI (and tests) consume them
# without touching the engine. They answer the four questions the lab exists to answer: reliability
# (error rates, accept-by pose/light/distance) · spoof ceiling (FAR, spoof-pass) · responsiveness
# (latency) · recognition quality (distance spread, IR/RGB agreement, vote mix).

def _accepted(s: "Sample", preset: str) -> bool:
    return bool(s.decisions.get(preset))


def _facey(records) -> list:
    return [s for s in records if any(s.faces.values())]


def error_rates(records, presets=POLICIES) -> dict:
    """Per preset, split by who the subject really is: FRR (genuine rejected), FAR (impostor accepted),
    spoof-pass (spoof accepted). A rate is None when that kind has no samples."""
    face = _facey(records)
    by_kind = {k: [s for s in face if s.kind == k] for k in KINDS}
    out = {}
    for p in presets:
        g, imp, sp = by_kind["genuine"], by_kind["impostor"], by_kind["spoof"]
        out[p] = {
            "frr": (sum(1 for s in g if not _accepted(s, p)) / len(g)) if g else None,
            "far": (sum(1 for s in imp if _accepted(s, p)) / len(imp)) if imp else None,
            "spoof_pass": (sum(1 for s in sp if _accepted(s, p)) / len(sp)) if sp else None,
        }
    out["n"] = {k: len(by_kind[k]) for k in KINDS}
    return out


def voter_rates(records) -> dict:
    """Per liveness voter: counts of PASS / FAIL / ABSTAIN over every frame it ran on — which voters
    actually carry, and which abstain away their vote."""
    out: dict = {}
    for s in records:
        for voter, res, _ in s.votes:
            d = out.setdefault(voter, {"PASS": 0, "FAIL": 0, "ABSTAIN": 0})
            key = str(res).upper()
            if key in d:
                d[key] += 1
    return out


def vote_mix(records) -> dict:
    """Distribution of the PASS-vote count per face frame: how often a frame has 0, exactly 1, or 2+
    PASSes. The documented reality is that ~1 PASS carries most accepts."""
    mix = {"0": 0, "1": 0, "2+": 0}
    for s in _facey(records):
        n = sum(1 for _, res, _ in s.votes if str(res).upper() == "PASS")
        mix["0" if n == 0 else "1" if n == 1 else "2+"] += 1
    return mix


def spectrum_agreement(records) -> dict:
    """IR vs RGB recognition over frames where both cameras saw a face: how often they agree, and how
    often each carries alone. Surfaces an underexposed or misaligned colour camera."""
    both = [s for s in records if s.faces.get("ir") and s.faces.get("rgb")]
    agree = ir_only = rgb_only = neither = 0
    for s in both:
        i, r = bool(s.recognised.get("ir")), bool(s.recognised.get("rgb"))
        if i and r:
            agree += 1
        elif i:
            ir_only += 1
        elif r:
            rgb_only += 1
        else:
            neither += 1
    return {"n_both_faces": len(both), "agree": agree, "ir_only": ir_only,
            "rgb_only": rgb_only, "neither": neither}


def distance_histogram(records, spectrum: str = "ir", bins=None) -> dict:
    """Histogram of raw distances for a spectrum — the recognition-quality spread against the gate."""
    if bins is None:
        bins = [0.0, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 1.0]
    counts = [0] * (len(bins) - 1)
    vals = [s.raw[spectrum] for s in records if s.raw.get(spectrum) is not None]
    for v in vals:
        for i in range(len(bins) - 1):
            if bins[i] <= v < bins[i + 1]:
                counts[i] += 1
                break
    return {"edges": bins, "counts": counts, "n": len(vals)}


def _rate_by(records, keyfn, preset: str = "balanced") -> dict:
    """accept-rate grouped by a bucket function; samples the keyfn maps to None are skipped."""
    buckets: dict = {}
    for s in _facey(records):
        k = keyfn(s)
        if k is None:
            continue
        b = buckets.setdefault(k, [0, 0])
        b[1] += 1
        if _accepted(s, preset):
            b[0] += 1
    return {k: {"accept": v[0] / v[1], "n": v[1]} for k, v in buckets.items()}


def accept_by_light(records, spectrum: str = "ir", preset: str = "balanced") -> dict:
    return _rate_by(records, lambda s: s.light.get(spectrum) or None, preset)


_YAW_BANDS = (("left", -90.0, -12.0), ("centre", -12.0, 12.0), ("right", 12.0, 90.0))
_PITCH_BANDS = (("down", -90.0, -12.0), ("level", -12.0, 12.0), ("up", 12.0, 90.0))


def _band(v, bands):
    if v is None:
        return None
    for name, lo, hi in bands:
        if lo <= v < hi:
            return name
    return None


def accept_by_pose(records, preset: str = "balanced") -> dict:
    """accept-rate in a 3x3 yaw x pitch grid (cells like 'up/left') — where head-angle coverage is weak."""
    grid: dict = {}
    for s in _facey(records):
        yb, pb = _band(s.yaw, _YAW_BANDS), _band(s.pitch, _PITCH_BANDS)
        if yb is None or pb is None:
            continue
        cell = f"{pb}/{yb}"
        b = grid.setdefault(cell, [0, 0])
        b[1] += 1
        if _accepted(s, preset):
            b[0] += 1
    return {k: {"accept": v[0] / v[1], "n": v[1]} for k, v in grid.items()}


def accept_by_distance(records, preset: str = "balanced") -> dict:
    """accept-rate by primary face width (px) — too-far / too-close effects."""
    def bucket(s):
        w = s.face_w
        if w is None:
            return None
        if w < 90:
            return "far (<90)"
        if w < 140:
            return "mid (90-140)"
        if w < 200:
            return "near (140-200)"
        return "close (200+)"
    return _rate_by(records, bucket, preset)


def latency_stats(records) -> dict:
    """Per-stage latency median / p95 / max (ms) from Sample.timings — responsiveness."""
    out: dict = {}
    for stage in ("capture", "observe", "recognise", "liveness", "pose"):
        vals = sorted(s.timings[stage] for s in records if isinstance(s.timings.get(stage), (int, float)))
        if not vals:
            continue
        pct = lambda p: vals[min(len(vals) - 1, int(p * len(vals)))]  # noqa: E731
        out[stage] = {"median": pct(0.5), "p95": pct(0.95), "max": vals[-1], "n": len(vals)}
    return out


def insights(records) -> dict:
    """All insight aggregates in one dict — the convenience the Insights view consumes."""
    return {
        "error_rates": error_rates(records),
        "voter_rates": voter_rates(records),
        "vote_mix": vote_mix(records),
        "spectrum_agreement": spectrum_agreement(records),
        "ir_hist": distance_histogram(records, "ir"),
        "rgb_hist": distance_histogram(records, "rgb"),
        "accept_by_light": accept_by_light(records),
        "accept_by_pose": accept_by_pose(records),
        "accept_by_distance": accept_by_distance(records),
        "latency": latency_stats(records),
    }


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
