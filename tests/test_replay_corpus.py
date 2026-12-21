"""Replay corpus runner (roadmap L7): the labelled-corpus harness, on a synthetic faceless corpus.

Real recordings (the user's face, a night, a print) can't live in a public repo, so CI exercises
the runner on frames it generates: flat-grey sets that the engine rejects as dark / no-face. That
proves the scanning, labelling, scoring and exit-code logic without any camera or real face. The
accuracy numbers from a real corpus come from `ward benchmark replay` on the user's own machine."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-corpus-test-"))
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

from ward import replay_corpus
from ward.engine import config, replay, store


def _recording(root: Path, name: str, level: int, expect: str | None, *, label=None, user=None, n=4):
    """Write one synthetic recording (flat grey `level`, no face) with an optional expect.json."""
    d = root / name
    rec = replay.Recorder(d)
    for _ in range(n):
        g = np.full((120, 160), level, np.uint8)
        rgb = np.repeat(g[..., None], 3, axis=2)
        rec.write({"ir": replay.Frame("ir", 0.0, g, rgb), "rgb": replay.Frame("rgb", 0.0, g, rgb)})
    rec.close()
    if expect is not None or label or user:
        meta = {}
        if expect is not None:
            meta["expect"] = expect
        if label:
            meta["label"] = label
        if user:
            meta["user"] = user
        (d / "expect.json").write_text(json.dumps(meta))
    return d


def _enrol(user):
    st = store.Store(user=user, path=store.path_for(user))
    e = np.random.default_rng(0).normal(size=128); e /= np.linalg.norm(e)
    st.add("C/level", "ir", e, 0.9, None, samples=[e])
    st.add("C/level", "rgb", e, 0.9, None, samples=[e])
    st.save()


def _cfg():
    cfg = config.load()
    cfg["timing"]["window_ms"] = 300
    cfg["timing"]["hard_timeout_ms"] = 600
    return cfg


class Discover(unittest.TestCase):
    def test_finds_recordings_and_reads_labels(self):
        root = Path(tempfile.mkdtemp())
        _recording(root, "night", 110, "accept", label="night", user="someone")
        _recording(root, "nested/print", 110, "reject", label="print")
        _recording(root, "unlabelled", 110, None)
        recs = {r.directory.name: r for r in replay_corpus.discover(root)}
        self.assertEqual(set(recs), {"night", "print", "unlabelled"})
        self.assertEqual(recs["night"].expect, "accept")
        self.assertEqual(recs["night"].user, "someone")
        self.assertEqual(recs["print"].label, "print")          # from a nested subdir
        self.assertIsNone(recs["unlabelled"].expect)

    def test_bad_expect_value_is_rejected(self):
        root = Path(tempfile.mkdtemp())
        d = _recording(root, "bad", 110, None)
        (d / "expect.json").write_text(json.dumps({"expect": "maybe"}))
        with self.assertRaises(SystemExit):
            replay_corpus.discover(root)


class Scoring(unittest.TestCase):
    """The engine rejects every faceless recording. So a recording labelled 'reject' always scores
    ok (true reject), and one labelled 'accept' always scores false-reject — which lets us drive
    every branch of the classifier deterministically without a real face."""

    def test_reject_labels_pass_accept_labels_become_false_rejects(self):
        _enrol("corpususer")
        root = Path(tempfile.mkdtemp())
        _recording(root, "stranger", 110, "reject", label="stranger")   # faceless → rejected → ok
        _recording(root, "print", 110, "reject", label="print")         # faceless → rejected → ok
        _recording(root, "day", 110, "accept", label="day")             # faceless → rejected → FR
        report = replay_corpus.run_corpus(root, "corpususer", cfg=_cfg())

        by = {r.rec.label: r for r in report.rows}
        self.assertEqual(by["stranger"].status, "ok")
        self.assertEqual(by["print"].status, "ok")
        self.assertEqual(by["day"].status, "false-reject")
        # one genuine recording, it was rejected → FRR 100%; two impostors, none accepted → FAR 0%
        self.assertEqual(report.genuine, 1)
        self.assertEqual(report.impostor, 2)
        self.assertEqual(report.false_rejects, 1)
        self.assertEqual(report.false_accepts, 0)
        self.assertAlmostEqual(report.frr, 1.0)
        self.assertAlmostEqual(report.far, 0.0)
        self.assertFalse(report.clean)                      # a false-reject means the corpus is not clean

    def test_all_rejects_is_a_clean_run_with_far_zero(self):
        _enrol("cleanuser")
        root = Path(tempfile.mkdtemp())
        _recording(root, "stranger1", 110, "reject")
        _recording(root, "stranger2", 110, "reject")
        report = replay_corpus.run_corpus(root, "cleanuser", cfg=_cfg())
        self.assertTrue(report.clean)
        self.assertEqual(report.frr, None)                  # no genuine recordings → FRR undefined
        self.assertAlmostEqual(report.far, 0.0)

    def test_unlabelled_recordings_are_not_scored(self):
        _enrol("unluser")
        root = Path(tempfile.mkdtemp())
        _recording(root, "mystery", 110, None)
        report = replay_corpus.run_corpus(root, "unluser", cfg=_cfg())
        self.assertEqual(report.rows[0].status, "unlabelled")
        self.assertEqual(report.scored, [])
        self.assertTrue(report.clean)                       # nothing scored → vacuously clean

    def test_report_is_json_serialisable(self):
        _enrol("jsonuser")
        root = Path(tempfile.mkdtemp())
        _recording(root, "s", 110, "reject", label="stranger")
        report = replay_corpus.run_corpus(root, "jsonuser", cfg=_cfg())
        blob = json.dumps(report.to_dict())                 # must not raise
        back = json.loads(blob)
        self.assertEqual(back["impostor"], 1)
        self.assertEqual(back["rows"][0]["status"], "ok")


class Cli(unittest.TestCase):
    def test_main_exit_codes(self):
        _enrol(os.environ["USER"] if os.environ.get("USER") else "cliuser")
        user = os.environ.get("USER") or "cliuser"
        root = Path(tempfile.mkdtemp())
        _recording(root, "stranger", 110, "reject")
        self.assertEqual(replay_corpus.main([str(root), "--user", user, "--json"]), 0)   # clean → 0

        _recording(root, "genuine", 110, "accept")           # a faceless 'accept' → false-reject
        self.assertEqual(replay_corpus.main([str(root), "--user", user, "--json"]), 1)   # mismatch → 1

    def test_missing_dir_is_exit_2(self):
        self.assertEqual(replay_corpus.main(["/no/such/corpus", "--user", "x"]), 2)

    def test_empty_corpus_is_exit_2(self):
        empty = tempfile.mkdtemp()
        self.assertEqual(replay_corpus.main([empty, "--user", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
