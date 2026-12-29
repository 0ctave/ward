"""Record how the face landmarks move while you turn your head, to compare head-pose estimators on a
real person instead of on synthetic points.

    tools/dev.sh pose-record              # about 45 seconds, both cameras, no root
    tools/dev.sh pose-record --out F.json

Saves landmark POSITIONS and face boxes only — never a picture — to a private file (0600) under
~/.cache/ward/. Nothing is enrolled, logged or sent anywhere; delete the file when you are done.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

STEPS = [   # (label, what to do, seconds). "rest" steps are the zero every other step is compared with.
    ("rest", "Look straight at the camera", 4),
    ("up", "Slowly look UP as far as is comfortable, and stay there", 6),
    ("rest", "Back to the camera", 3),
    ("down", "Slowly look DOWN, and stay there", 5),
    ("rest", "Back to the camera", 3),
    ("left", "Slowly turn LEFT, and stay there", 5),
    ("rest", "Back to the camera", 3),
    ("right", "Slowly turn RIGHT, and stay there", 5),
    ("rest", "Back to the camera", 3),
    ("circle", "Turn your head slowly in one full circle", 9),
]


def open_cameras():
    """(Capture, Models, config, emitter or None), opened the way enrolment opens them."""
    from ward import hw
    from ward.engine import config as cfgmod
    from ward.engine.capture import Capture
    from ward.engine.detect import Models
    hw.apply()
    cfg = cfgmod.load()
    devices, notes = cfgmod.camera_paths(cfg)
    for n in notes:
        print(n, file=sys.stderr)
    if not devices:
        raise SystemExit("pose-record: no camera is connected")
    rec = cfg["recognition"]
    models = Models("yunet", rec["max_height"], recogniser=rec.get("recogniser", "dlib"))
    em = None
    if "ir" in devices:
        try:
            from ward.engine import emitter
            ins = emitter.instructions_for(cfg)
            em = emitter.Emitter(devices["ir"], ins) if ins else None
            if em is not None and em.available:
                em.on()
        except Exception:
            em = None
    cap = Capture(dict(devices))
    models.preload_pose()
    return cap, models, cfg, em


def observe(models, fr, prev_box, dark_threshold):
    """One frame → (row, box). The row holds raw, unfiltered numbers; box None when no face is seen."""
    from ward.engine import brightness
    from ward.engine.quality import measure
    q = measure(fr.gray, models.max_height)
    gray = brightness.normalise(fr.gray, q.mean)
    box = None if (q.sharpness < 5.0 and q.mean < dark_threshold) else models.detect(gray, prev_box)
    row = {"mean": round(float(q.mean), 1), "sharp": round(float(q.sharpness), 1), "box": None}
    if box is not None:
        row["box"] = [int(box.x), int(box.y), int(box.w), int(box.h)]
        lm5 = getattr(box, "lm5", None)
        row["lm5"] = None if lm5 is None else [[round(float(v), 2) for v in p] for p in lm5]
        row["lm68"] = [[round(float(v), 2) for v in p] for p in models.landmarks68(gray, box)]
    return row, box


def record(cap, models, cfg, em, steps=STEPS, say=print, clock=time.monotonic) -> dict:
    boxes, rows, size = {}, [], {}
    t0, emit_t = clock(), 0.0
    for i, (label, text, seconds) in enumerate(steps):
        say(f"\a\n   {i + 1}/{len(steps)}   {text}")
        end = clock() + seconds
        while clock() < end:
            now = clock()
            if em is not None and em.available and now - emit_t > 0.8:
                em.on(); emit_t = now
            got = False
            for sp in cap.spectra:
                fr = cap.read_one(sp, flush=0)
                if fr is None:
                    continue
                got = True
                size[sp] = [int(fr.gray.shape[1]), int(fr.gray.shape[0])]
                row, boxes[sp] = observe(models, fr, boxes.get(sp), cfg["cameras"][f"{sp}_dark_threshold"])
                rows.append({"t": round(now - t0, 3), "step": i, "label": label, "cam": sp, **row})
            if not got:
                time.sleep(0.005)
    return {"version": 1, "steps": [list(s) for s in steps], "size": size, "dlib": bool(models.has_dlib), "rows": rows}


def readings(data: dict) -> dict:
    """{cam: {label: (yaw, pitch, frames)}} from TODAY's estimator, relative to the first rest and
    in what-you-see directions. Uses the second half of each step, when the head has arrived."""
    import numpy as np
    from ward.engine import pose as posemod
    from ward.gui import to_display
    out = {}
    for cam, (w, h) in data["size"].items():
        zero, res = None, {}
        for i, (label, _t, _s) in enumerate(data["steps"]):
            rows = [r for r in data["rows"] if r["cam"] == cam and r["step"] == i]
            if not rows or label == "circle" or (label == "rest" and zero is not None):
                continue
            mid = (rows[0]["t"] + rows[-1]["t"]) / 2
            ps = [posemod.estimate(np.array(r["lm68"]), w, h) for r in rows if r["t"] >= mid and r["box"]]
            ps = [p for p in ps if p is not None]
            if not ps:
                res[label] = (None, None, 0); continue
            y, p = (float(np.median([getattr(q, a) for q in ps])) for a in ("yaw", "pitch"))
            if label == "rest":
                zero = (y, p)
            if zero is None:
                continue
            d = to_display(posemod.Pose(y - zero[0], p - zero[1], 0.0), -1.0)
            res[label] = (round(d.yaw, 1), round(d.pitch, 1), len(ps))
        out[cam] = res
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tools/dev.sh pose-record", description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", help="where to save (default: ~/.cache/ward/pose-DATE.json)")
    a = ap.parse_args(argv)
    out = a.out or os.path.join(os.path.expanduser("~/.cache/ward"), time.strftime("pose-%Y%m%d-%H%M%S.json"))
    print("\n   Sit as you normally do. Follow each line; a beep marks the next one.\n"
          "   Only landmark positions are saved, no pictures. Ctrl+C stops without saving.")
    cap, models, cfg, em = open_cameras()
    try:
        data = record(cap, models, cfg, em)
    except KeyboardInterrupt:
        print("\n   Stopped, nothing saved.")
        return 130
    finally:
        cap.close()
        if em is not None:
            em.close()
    if not any(r["box"] for r in data["rows"]):
        print("\n   No face was seen, nothing saved.")
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(out)), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)
    print("\n   What Ward reads today (degrees from your resting pose; up and right are positive)")
    for cam, res in readings(data).items():
        for label, (y, p, n) in res.items():
            if label != "rest":
                print(f"     {cam:4} {label:6}" + ("  no face" if not n else f"  sideways {y:+6.1f}   up/down {p:+6.1f}"))
    print(f"\n   Saved: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
