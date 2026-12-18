"""Replay corpus runner (roadmap L7): a labelled regression set of recorded frame sets.

Each recording is a directory written by `ward lab --record-frames DIR` (or an `attempt-NN`
folder from `behaviour.record_dir`): an `index.json` plus the PNG frames. To turn a bag of
recordings into a *regression corpus*, drop an `expect.json` next to each recording's
`index.json`:

    {"expect": "accept", "user": "octave", "label": "night", "note": "IR-only, lights off"}
    {"expect": "reject", "label": "print",  "note": "A4 colour print held to the camera"}

`expect` is "accept" (a genuine unlock that MUST succeed) or "reject" (a stranger or a spoof
that MUST fail). `user` overrides the default; `label` groups rows in the report; `note` is
free text. Recordings with no `expect.json` are listed as *unlabelled* and not scored.

The runner replays each recording through the real `Engine.authenticate` (via `WARD_REPLAY`)
against the store the environment points at, compares the outcome to `expect`, and reports:

- **FRR** — genuine recordings that were rejected (false rejects), and
- **FAR** — impostor/spoof recordings that were accepted (false accepts — the dangerous ones).

Exit status is non-zero if any recording's outcome disagrees with its label, so CI (or a
pre-commit hook) can gate on it. The corpus data itself is NEVER bundled in the repo — face
frames are the user's; keep the corpus directory local and git-ignored. CI runs this harness
only on a synthetic, faceless corpus built in `tests/test_replay_corpus.py`.

Usage:
    ward benchmark replay CORPUS_DIR [--user NAME] [--json] [--realtime]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Recording:
    directory: Path
    expect: str | None            # "accept" | "reject" | None (unlabelled)
    user: str | None
    label: str
    note: str


@dataclass
class Row:
    rec: Recording
    accepted: bool
    reason: str
    frames: int
    status: str                   # "ok" | "false-reject" | "false-accept" | "unlabelled" | "error"


@dataclass
class Report:
    rows: list[Row] = field(default_factory=list)

    @property
    def scored(self) -> list[Row]:
        return [r for r in self.rows if r.status != "unlabelled"]

    def _n(self, expect: str) -> int:
        return sum(1 for r in self.scored if r.rec.expect == expect)

    @property
    def genuine(self) -> int:
        return self._n("accept")

    @property
    def impostor(self) -> int:
        return self._n("reject")

    @property
    def false_rejects(self) -> int:
        return sum(1 for r in self.rows if r.status == "false-reject")

    @property
    def false_accepts(self) -> int:
        return sum(1 for r in self.rows if r.status == "false-accept")

    @property
    def errors(self) -> int:
        return sum(1 for r in self.rows if r.status == "error")

    @property
    def frr(self) -> float | None:
        return (self.false_rejects / self.genuine) if self.genuine else None

    @property
    def far(self) -> float | None:
        return (self.false_accepts / self.impostor) if self.impostor else None

    @property
    def clean(self) -> bool:
        """True iff every labelled recording matched its expectation (no FR, no FA, no error)."""
        return all(r.status == "ok" for r in self.scored)

    def to_dict(self) -> dict:
        return {
            "genuine": self.genuine, "impostor": self.impostor,
            "false_rejects": self.false_rejects, "false_accepts": self.false_accepts,
            "errors": self.errors, "frr": self.frr, "far": self.far, "clean": self.clean,
            "rows": [
                {"dir": str(r.rec.directory), "label": r.rec.label, "expect": r.rec.expect,
                 "accepted": r.accepted, "reason": r.reason, "frames": r.frames, "status": r.status}
                for r in self.rows
            ],
        }


def discover(root: Path) -> list[Recording]:
    """Every recording (a directory holding an `index.json`) under `root`, labelled from its
    optional `expect.json`. Sorted by path for a stable report order."""
    recs: list[Recording] = []
    for index in sorted(root.rglob("index.json")):
        d = index.parent
        meta: dict = {}
        ej = d / "expect.json"
        if ej.exists():
            try:
                meta = json.loads(ej.read_text())
            except (ValueError, OSError) as e:
                raise SystemExit(f"{ej}: cannot read expect.json ({e})")
        expect = meta.get("expect")
        if expect not in (None, "accept", "reject"):
            raise SystemExit(f"{ej}: 'expect' must be \"accept\" or \"reject\", not {expect!r}")
        label = meta.get("label") or d.name
        recs.append(Recording(d, expect, meta.get("user"), label, meta.get("note", "")))
    return recs


def run_one(rec: Recording, user: str, cfg) -> Row:
    """Replay a single recording through the engine and classify the outcome against its label."""
    from ward.engine.auth import Engine
    who = rec.user or user
    os.environ["WARD_REPLAY"] = str(rec.directory)
    try:
        out = Engine(cfg).authenticate(who)
    except Exception as e:                        # the engine shouldn't raise; if it does, don't abort the run
        return Row(rec, False, f"error:{type(e).__name__}", 0, "error")
    finally:
        os.environ.pop("WARD_REPLAY", None)
    if rec.expect is None:
        status = "unlabelled"
    elif rec.expect == "accept":
        status = "ok" if out.accepted else "false-reject"
    else:                                         # expect reject
        status = "false-accept" if out.accepted else "ok"
    return Row(rec, out.accepted, out.reason, out.frames, status)


def run_corpus(root: Path, user: str, cfg=None, progress=None) -> Report:
    """Run every recording under `root`. `cfg` defaults to the live config with a short window
    (the recordings are finite, so there is no reason to wait out the full hard timeout). Replay is
    always as-fast-as-possible — the engine serves recorded sets without pacing."""
    from ward.engine import config
    if cfg is None:
        cfg = config.load()
        cfg.setdefault("timing", {})
        cfg["timing"]["window_ms"] = min(cfg["timing"].get("window_ms", 1200), 1200)
        cfg.setdefault("behaviour", {})["notify"] = False     # no desktop toasts during a batch run
    report = Report()
    recs = discover(root)
    for i, rec in enumerate(recs):
        if progress:
            progress(i + 1, len(recs), rec)
        report.rows.append(run_one(rec, user, cfg))
    return report


def format_report(report: Report, seconds: float) -> str:
    lines = ["", f"  replay corpus — {len(report.rows)} recording(s) in {seconds:.1f}s", ""]
    width = max((len(r.rec.label) for r in report.rows), default=5)
    for r in report.rows:
        mark = {"ok": "✔", "false-reject": "✘ FR", "false-accept": "✘ FA", "error": "‼ ERR",
                "unlabelled": "·"}[r.status]
        exp = r.rec.expect or "—"
        got = "accept" if r.accepted else r.reason
        lines.append(f"    {mark:<5} {r.rec.label:<{width}}  expect {exp:<6} got {got:<14} ({r.frames} frames)")
    lines.append("")
    frr = "n/a" if report.frr is None else f"{report.frr * 100:.1f}%  ({report.false_rejects}/{report.genuine})"
    far = "n/a" if report.far is None else f"{report.far * 100:.1f}%  ({report.false_accepts}/{report.impostor})"
    lines.append(f"    FRR (genuine rejected): {frr}")
    lines.append(f"    FAR (impostor/spoof accepted): {far}")
    if report.errors:
        lines.append(f"    errors: {report.errors}")
    unl = sum(1 for r in report.rows if r.status == "unlabelled")
    if unl:
        lines.append(f"    unlabelled (not scored): {unl}  — add an expect.json to each")
    lines.append("")
    lines.append("    " + ("PASS — every labelled recording matched" if report.clean
                           else "FAIL — a recording disagreed with its label (see ✘/‼ above)"))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="ward benchmark replay",
        description="Replay a labelled corpus of recorded frame sets through the engine and check "
                    "each outcome against its expect.json. FRR = genuine rejected, FAR = spoof accepted.")
    ap.add_argument("corpus", metavar="DIR", help="corpus directory (recordings from `ward lab --record-frames`)")
    ap.add_argument("-U", "--user", default=os.environ.get("USER", ""),
                    help="default enrolled user to authenticate as (expect.json may override per recording)")
    ap.add_argument("--json", action="store_true", help="emit the report as JSON")
    a = ap.parse_args(argv)

    root = Path(a.corpus)
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        return 2
    if not a.user:
        print("no --user given and $USER is empty", file=sys.stderr)
        return 2

    def progress(done, total, rec):
        if not a.json:
            print(f"  … {done}/{total}  {rec.label}", file=sys.stderr)

    t0 = time.monotonic()
    report = run_corpus(root, a.user, progress=progress)
    seconds = time.monotonic() - t0

    if not report.rows:
        print(f"no recordings (no index.json) under {root}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report, seconds))
    return 0 if report.clean else 1


if __name__ == "__main__":
    sys.exit(main())
