"""`ward recogniser compare`: dlib, SFace and ArcFace on YOUR cameras, on the same frames.

    sudo ward recogniser compare alex     sit down as alex: about a minute, in two parts
    sudo ward recogniser compare sam      the same with another person (this is what tells the most)
    sudo ward recogniser compare          the results
    sudo ward recogniser compare --forget [NAME]

Part one stands for registering (a slow circle with the head), part two for unlocking (later, sitting
as usual). Every recogniser gets the same faces, through the engine's own detection, metering and light
correction. A "try" is `fusion_frames` frames in a row, fused. A real unlock makes several tries and
picks its best frames, so it misses the right person less often than the table says, and gives
someone else more chances. What is compared: how close the right person comes in part two, and how
close anyone else comes.

Each recogniser has its own scale, so distances of two recognisers say little side by side. `apart`
does: the gap between the right person and others, counted in their own usual variation.

Only face measurements are saved (the numbers each recogniser makes of a face), never a picture, in a
folder only root can read. The registered faces and the settings are not touched.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import hw, ui
from .engine import config as cfgmod, recognise
from .engine.detect import Box, Models, fuse
from .setupflow import RECOGNISERS

SECONDS = 14.0          # per part
EVERY_S = 0.2           # one frame set in this time: neighbours in time say nothing new
MIN_FACES = 32          # per camera and part (8 tries), below that the part is repeated once
GATES = (0.40, 0.45)    # Ward's normal limit, and the loosest it ever sets
MAX_MISSED = 0.10       # more misses than this at the loosest limit: not usable, whatever the rest says
CELL_DEG = 12.0         # part one: one model per this much of head turn
PER_MODEL = 3           # frames in one model
SPECTRA = {"ir": "Infrared", "rgb": "Colour"}
PARTS = (("models", "Part 1 of 2, like registering", "Turn your head slowly in a circle, all the way round, twice."),
         ("probes", "Part 2 of 2, like unlocking", "Look at the screen as you would to unlock. Come a little closer, lean back, shift a little."))


def folder() -> Path:
    from .engine import lab
    return lab.LAB_DIR / "compare"


def clean_name(name: str) -> str:
    """One spelling per person: "Alex", "alex " and "alex" must not count as strangers to each other."""
    name = " ".join(unicodedata.normalize("NFC", name).split()).casefold()
    return name if re.fullmatch(r"\w[\w .-]{0,40}", name) else ""


def installed() -> list[str]:
    from .engine import detect
    def dlib_ok():
        try:
            return detect.dlib is not None and all(detect.model_path(f"{m}.dat") for m in ("shape_predictor_5_face_landmarks", "dlib_face_recognition_resnet_model_v1"))
        except FileNotFoundError:
            return False
    return [k for k, ok in (("dlib", dlib_ok()), ("sface", recognise.sface_available()), ("arcface", recognise.available())) if ok]


# ---------------------------------------------------------------- taking the faces ----
@dataclass
class Shot:
    """A face cut out of a frame, ready for any recogniser. Lives in memory only."""
    rgb: np.ndarray
    box: Box


class _Keep(Models):
    """The engine's detector whose `embed` keeps the face instead: each recogniser then gets the same one."""

    def embed(self, rgb, box):
        H, W = rgb.shape[:2]; m = int(0.6 * max(box.w, box.h))       # dlib crops a quarter wider than the face
        x0, y0, x1, y1 = max(0, box.x - m), max(0, box.y - m), min(W, box.x + box.w + m), min(H, box.y + box.h + m)
        lm5 = None if box.lm5 is None else np.asarray(box.lm5) - np.array([x0, y0], np.asarray(box.lm5).dtype)
        return Shot(np.ascontiguousarray(rgb[y0:y1, x0:x1]), Box(box.x - x0, box.y - y0, box.w, box.h, lm5))


def take(cap, engine, seconds: float = SECONDS, tick=None, looks: dict | None = None) -> dict[str, list[tuple]]:
    """{spectrum: [(quality, Shot, (yaw, pitch))]} from the live cameras, `EVERY_S` apart.
    `looks` receives {spectrum: [was this picture too dark?]}, to say why a camera saw nobody."""
    from .engine import pose
    rec, cams = engine.cfg["recognition"], engine.cfg["cameras"]
    rows: dict[str, list[tuple]] = {}
    near, seen, t0, last = {}, {}, time.monotonic(), -1.0
    while (now := time.monotonic() - t0) < seconds:
        frames = cap.read_set(pair_drop=False)       # as the engine: on a shared USB bus colour is never in step
        if not frames or now - last < EVERY_S:
            continue
        last = now
        for sp, fr in frames.items():
            if seen.get(sp) == fr.t:
                continue
            seen[sp] = fr.t
            o = engine._observe(fr, sp, cams, rec, near.get(sp), cap)
            near[sp] = o.box
            if looks is not None:
                looks.setdefault(sp, []).append(bool(o.dark))
            if o.embedding is not None:
                p = pose.from_detector(o.box)
                rows.setdefault(sp, []).append((o.quality.score(), o.embedding, (p.yaw, p.pitch) if p else (0.0, 0.0)))
        if tick:
            tick(now / seconds, {sp: len(r) for sp, r in rows.items()})
    return rows


def measure(rows: dict, embedders: dict) -> dict:
    """{spectrum: {"q", "pose", recogniser: [embedding]}}: the pictures end here."""
    out = {}
    for sp, shots in rows.items():
        out[sp] = {"q": [round(float(q), 4) for q, _s, _p in shots], "pose": [[round(float(a), 1) for a in p] for _q, _s, p in shots]}
        for k, m in embedders.items():
            out[sp][k] = [[round(float(x), 6) for x in m.embed(s.rgb, s.box)] for _q, s, _p in shots]
    return out


# ---------------------------------------------------------------- comparing ----
def models_of(part: dict, kind: str) -> list[np.ndarray]:
    """One fused model per direction the head was turned to, from its best frames (same frames for every recogniser)."""
    cells: dict[tuple, list[int]] = {}
    for i, (yaw, pitch) in enumerate(part["pose"]):
        cells.setdefault((round(yaw / CELL_DEG), round(pitch / CELL_DEG)), []).append(i)
    return [fuse([np.asarray(part[kind][i]) for i in sorted(ix, key=lambda i: -part["q"][i])[:PER_MODEL]]) for ix in cells.values()]


def tries_of(part: dict, kind: str, frames: int) -> list[np.ndarray]:
    """Unlock attempts: `frames` frames in a row, fused."""
    e = [np.asarray(v) for v in part[kind]]
    n = max(1, min(frames, len(e)))
    return [fuse(e[i:i + n]) for i in range(0, len(e) - n + 1, n)]


def distances(takes: list[dict], kind: str, sp: str, frames: int, scale: float) -> tuple[list[float], list[float]]:
    """(right person, someone else): each attempt's distance to the nearest model, in Ward's units."""
    has = lambda t, p: kind in t[p].get(sp, {}) and t[p][sp][kind]
    own, other = [], []
    for a in takes:
        if not has(a, "models"):
            continue
        M = np.stack(models_of(a["models"][sp], kind))
        for b in takes:
            if has(b, "probes"):
                d = [float(np.linalg.norm(M - t, axis=1).min()) * scale for t in tries_of(b["probes"][sp], kind, frames)]
                (own if a["name"] == b["name"] else other).extend(d)
    return own, other


def apart(own, other) -> float:
    """Gap between the right person and others, in units of their own spread: no recogniser's scale enters."""
    return float((np.mean(other) - np.mean(own)) / (np.sqrt((np.var(own) + np.var(other)) / 2) or 1e-9))


def results(takes: list[dict], frames: int) -> list[dict]:
    """A row per camera and recogniser; `_own` / `_other` keep the tries, in the same order for every recogniser."""
    rows = []
    for sp in SPECTRA:
        for kind in RECOGNISERS:
            own, other = distances(takes, kind, sp, frames, recognise.scale_of(kind))
            if not own:
                continue
            rows.append({"camera": sp, "recogniser": kind, "own_n": len(own), "own_mid": float(np.median(own)), "own_p95": float(np.percentile(own, 95)),
                         "other_n": len(other), "other_min": min(other) if other else None, "apart": apart(own, other) if other else None,
                         "people": len({t["name"] for t in takes if kind in t["models"].get(sp, {})}), "_own": own, "_other": other,
                         **{f"missed_{g}": sum(d > g for d in own) / len(own) for g in GATES},
                         **{f"let_in_{g}": (sum(d <= g for d in other) / len(other) if other else None) for g in GATES}})
    return rows


def surely_better(a: dict, b: dict, blocks: int = 4, rounds: int = 1000) -> bool:
    """Does `a` stay further apart than `b` when the tries are drawn again? Drawn in blocks of
    neighbouring tries, the same ones for both: tries from one moment are nearly one try. In simulation
    two equal recognisers get a winner in 5-7 % of comparisons, one twice as far apart is found in 67 % (two people) or 99 % (three)."""
    rng = np.random.default_rng(0)
    A = [np.asarray(x) for x in (a["_own"], a["_other"], b["_own"], b["_other"])]
    def draw(n):
        starts = rng.integers(0, n, -(-n // blocks))
        return ((starts[:, None] + np.arange(blocks)) % n).ravel()[:n]
    wins = 0
    for _ in range(rounds):
        i, j = draw(len(A[0])), draw(len(A[1]))
        wins += apart(A[0][i], A[1][j]) > apart(A[2][i], A[3][j])
    return wins >= 0.995 * rounds


def verdict(rows: list[dict]) -> str:
    """One careful sentence per camera. First what happens at Ward's own limits, then who is further
    apart; no winner from one person, from unequal takes, or when drawing the tries again changes it."""
    if not rows:
        return "Nothing measured yet."
    if all(r["people"] < 2 for r in rows):
        return "Only one person so far. That shows how well each recogniser knows you, not whether it refuses others. Repeat it with a second person."
    said = []
    for sp, name in SPECTRA.items():
        mine = [r for r in rows if r["camera"] == sp]
        if len(mine) < 2:
            continue
        if len({(r["people"], r["own_n"], r["other_n"]) for r in mine}) > 1:
            said.append(f"{name}: not comparable, some takes lack a recogniser or used another version of it. Take them again."); continue
        if mine[0]["people"] < 2 or not mine[0]["other_n"]:
            said.append(f"{name}: only one person so far."); continue
        good = sorted((r for r in mine if not r["let_in_0.4"] and r["missed_0.45"] <= MAX_MISSED), key=lambda r: -r["apart"])
        names = lambda rs: " and ".join(RECOGNISERS[r["recogniser"]] for r in rs)
        bad = [r for r in mine if r not in good]
        text = "" if not bad else f"{names(bad)} let someone else in at {GATES[0]:.2f}, or missed the right person too often. "
        if not good:
            text += "None of them works well enough here."
        elif len(good) == 1:
            text += f"Only {names(good)} did neither."
        elif surely_better(good[0], good[1]):
            text += f"{names(good[:1])} {'keeps people' if good[0]['people'] > 2 else 'looks better at keeping people'} apart."
        else:
            text += f"No clear difference between {names(good)}."
        said.append(f"{name}: {text}")
    return " ".join(said) or "Install a second recogniser to compare with."


# ---------------------------------------------------------------- the command ----
def load() -> list[dict]:
    """The saved takes, each without what another version of a recogniser made: two versions are two languages."""
    out = []
    for f in sorted(folder().glob("*.json")):
        try:
            d = json.loads(f.read_text()); parts = [p for k in ("models", "probes") for p in d[k].values()]; d["name"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            ui.warn(f"{f.name} cannot be read, left out. To delete it: sudo ward recogniser compare {_who(f)!r} --forget"); continue
        old = [k for k in RECOGNISERS if any(k in p for p in parts) and (d.get("stores") or {}).get(k) != recognise.store_name(k)]
        for p in parts:
            for k in old:
                p.pop(k, None)
        if old:
            ui.warn(f"{d['name']}, {d.get('date', '')}: made with another version of {', '.join(RECOGNISERS[k] for k in old)}, that part is left out")
        out.append(d)
    return out


def _who(f: Path) -> str:
    return f.name.split(".json")[0].rsplit("-", 2)[0].replace("_", " ")


def save(name: str, parts: dict) -> Path:
    d = folder(); d.mkdir(parents=True, exist_ok=True); os.chmod(d, 0o700)
    f = d / f"{name.replace(' ', '_')}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    kinds = {k for part in parts.values() for p in part.values() for k in p if k in RECOGNISERS}
    tmp = f.with_name(f.name + ".tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            json.dump({"name": name, "date": time.strftime("%Y-%m-%d %H:%M"), "stores": {k: recognise.store_name(k) for k in sorted(kinds)}, **parts}, fh)
        os.replace(tmp, f)
    finally:
        tmp.unlink(missing_ok=True)
    return f


def forget(name: str) -> int:
    n, left = 0, set()
    for f in [*folder().glob("*.json"), *folder().glob("*.json.tmp")]:
        try:
            who = json.loads(f.read_text())["name"]
        except (OSError, ValueError, KeyError, TypeError):
            who = _who(f)                                # damaged: the file name still says whose it is
        if not name or who == name:
            f.unlink(); n += 1
        else:
            left.add(who)
    if name and not n:
        ui.fail(f"nothing is saved for {name}, so nothing was deleted" + (f". Saved: {', '.join(sorted(left))}" if left else "")); return 1
    ui.ok(f"deleted {n} take{'' if n == 1 else 's'}" + (f" of {name}" if name else "")); return 0


def report(takes: list[dict], frames: int) -> None:
    rows = results(takes, frames)
    people = sorted({t["name"] for t in takes})
    ui.section(f"Results: {len(takes)} take{'' if len(takes) == 1 else 's'} of {', '.join(people) or 'nobody'}")
    pct = lambda v: "   -" if v is None else f"{v * 100:3.0f}%"
    for sp, name in SPECTRA.items():
        mine = [r for r in rows if r["camera"] == sp]
        if not mine:
            continue
        print(f"\n  {name} camera          the right person         someone else")
        print(f"  {'':<10} {'typical':>8} {'worst 5%':>9} {'missed*':>8}   {'closest':>8} {'let in*':>8} {'apart':>7}")
        for r in mine:
            c = "       -" if r["other_min"] is None else f"{r['other_min']:8.2f}"
            gap = "      -" if r["apart"] is None else f"{r['apart']:7.1f}"
            print(f"  {RECOGNISERS[r['recogniser']]:<10} {r['own_mid']:8.2f} {r['own_p95']:9.2f} {pct(r['missed_0.4']):>8}   {c} {pct(r['let_in_0.4']):>8} {gap}"
                  f"   ({r['own_n']} and {r['other_n']} tries)")
    if rows:
        print(f"\n  * per try, at {GATES[0]:.2f}, Ward's normal limit. A real unlock makes several tries: fewer misses, but more chances\n"
              "    for someone else too. Each recogniser has its own scale, so compare them by Apart (higher is better), not by distance.")
    ui.info(verdict(rows))
    if len(people) == 2:
        ui.info("Two people can show that a recogniser is bad, not how rare a wrong unlock is: more people tell more.")


def bar(done: float, counts: dict) -> None:
    n = int(done * 30)
    seen = " · ".join(f"{SPECTRA[sp].lower()} {c}" for sp, c in counts.items()) or "no face yet"
    print(f"\r\033[K  [{'█' * n}{'·' * (30 - n)}] {max(0, SECONDS * (1 - done)):3.0f} s   faces: {seen}", end="", flush=True)


def too_dark(sp: str, looks: dict, cap) -> bool:
    """Most of this camera's pictures were dark, or the capture gave colour up because the room is."""
    seen = looks.get(sp, [])
    return sum(seen) * 2 > len(seen) or (sp == "rgb" and "ir" in looks and "rgb" not in cap.spectra)


def record(name: str, kinds: list[str]) -> int:
    """Both parts for one person, then their measurements to disk."""
    from .engine import emitter as emitmod
    from .engine.auth import Engine
    from .engine.capture import Capture, CaptureError
    cfg = cfgmod.load(); rec = cfg["recognition"]
    ui.banner(f"compare recognisers · {name}", ", ".join(RECOGNISERS[k] for k in kinds) + ". About a minute, in two parts.")
    ui.info("Only measurements of the face are saved, no pictures, and only an administrator can read them. They stay on this computer.")
    ui.info(f"If {name} is someone else, ask them first. To delete them: sudo ward recogniser compare {name!r} --forget")
    embedders = {k: Models(rec["detector"], rec["max_height"], rec.get("accel", "cpu"), k) for k in kinds}
    for m in embedders.values():
        m.preload()
    hw.one_omp_thread()                              # hundreds of faces to measure
    engine = Engine(cfg, _Keep(rec["detector"], rec["max_height"], rec.get("accel", "cpu")))
    paths, notes = cfgmod.camera_paths(cfg)
    for n in notes:
        ui.warn(n)
    parts = {}
    for key, title, what in PARTS:
        ui.section(title); ui.info(what)
        if key == "probes":
            ui.info("First stand up and sit down again, and change the light if you can: a real unlock is never the same moment.")
        for attempt in range(2):
            ui.pause("Press Enter to start")
            cap = em = None; looks: dict = {}; dark: set = set()
            try:
                cap = Capture({sp: paths[sp] for sp in SPECTRA if paths.get(sp)})
                try:
                    ins = emitmod.instructions_for(cfg)
                    if ins and paths.get("ir"):
                        em = emitmod.Emitter(paths["ir"], ins)
                        if em.available:
                            em.on()
                except Exception:
                    em = None                        # no switchable light: the driver lights it by itself
                cap.warm_up(5)
                rows = take(cap, engine, SECONDS, bar, looks)
                dark = {sp for sp in SPECTRA if paths.get(sp) and too_dark(sp, looks, cap)}
            except CaptureError as e:
                print(); ui.fail(str(e)); return 1
            finally:
                if em is not None:
                    em.close()
                if cap is not None:
                    cap.close()
            print()
            few = [sp for sp in SPECTRA if paths.get(sp) and len(rows.get(sp, ())) < MIN_FACES]
            rows = {sp: r for sp, r in rows.items() if len(r) >= MIN_FACES}
            if not few:
                break
            if attempt == 0 and rows and set(few) <= dark:
                ui.warn(f"It is too dark for the {' and '.join(SPECTRA[sp].lower() for sp in few)} camera.")
                if not ui.confirm("Turn on a light and record this part again? (n = go on without that camera)", default=True):
                    break
            elif attempt == 0:
                ui.warn(f"The {' and '.join(SPECTRA[sp].lower() for sp in few)} camera did not see the face well enough. Once more, a little closer and with more light.")
        if not rows:
            ui.fail("The face was not seen well enough. Nothing was saved."); return 1
        ui.info("measuring…")
        parts[key] = measure(rows, embedders)
    both = set(parts["models"]) & set(parts["probes"])
    if not both:
        ui.fail("No camera saw the face in both parts. Nothing was saved."); return 1
    for sp in SPECTRA:
        if paths.get(sp) and sp not in both:
            ui.warn(f"{SPECTRA[sp]} camera: too few faces, left out")
    save(name, {k: {sp: v for sp, v in part.items() if sp in both} for k, part in parts.items()})
    ui.ok(f"saved {name}")
    return 0


def main(name: str = "", forget_it: bool = False, yes: bool = False) -> int:
    given, name = name, clean_name(name)
    if given and not name:
        ui.fail("a name can have letters, digits, spaces, dots and dashes"); return 1
    if forget_it:
        if not yes and not ui.confirm(f"Delete the measurements of {name or 'everyone'}?", default=False):
            return 1
        return forget(name)
    if name:
        kinds = installed()
        if len(kinds) < 2:
            ui.fail(f"{RECOGNISERS[kinds[0]] if kinds else 'No recogniser'} is installed, so there is nothing to compare")
            ui.tip(f"sudo ward recogniser install {'mbf' if kinds == ['sface'] else 'sface'}   (downloads it; it does not switch to it)"); return 1
        try:
            if record(name, kinds):
                return 1
        except KeyboardInterrupt:
            print(); ui.warn("stopped, nothing was saved"); return 1
    takes = load()
    if not takes:
        ui.info("Nothing measured yet. Start with: sudo ward recogniser compare YOUR-NAME"); return 0
    report(takes, int(cfgmod.load()["recognition"].get("fusion_frames", 4)))
    return 0
