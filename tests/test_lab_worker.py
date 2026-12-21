"""Lab live-preview embed worker (ward/engine/lab.py): the step() dispatcher's fail-open behaviour
and the _LabWorker queue handle — all camera-free, GTK-free and dlib-free.

The real spawn + dlib round-trip can only be confirmed on hardware (`sudo tools/dev.sh lab`); here we
drive the dispatcher with a stub worker and a canned evaluate(), and exercise the handle's queue logic
with stdlib queues (multiprocessing queues raise the same queue.Full/Empty)."""
from __future__ import annotations

import contextlib
import io
import os
import queue
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path

import numpy as np

os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LAB", tempfile.mkdtemp(prefix="ward-lab-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ward.engine import lab  # noqa: E402
from ward.engine.capture import Frame  # noqa: E402
from ward.engine.detect import Box  # noqa: E402


def face_sample(subject="me"):
    return lab.Sample(0.0, subject, "ir", {"ir": True}, {"ir": 0.3}, {"ir": "me"}, {"ir": None},
                      {"ir": None}, [], {"ir": "ok"}, 0.0, 0.0, kind="genuine")


def frameset():
    g = np.zeros((60, 80), np.uint8)
    return {"ir": Frame("ir", 0.0, g, np.repeat(g[..., None], 3, axis=2))}


class FakeModels:
    def __init__(self):
        self.detects = 0

    def detect(self, gray, near=None):
        self.detects += 1
        return Box(10, 10, 30, 30)


class FakeCap:
    def __init__(self):
        self.reads = 0
        self.closed = False
        self.events = []

    def read_set(self):
        self.reads += 1
        return frameset()

    def close(self):
        self.closed = True
        self.events.append("cap")


class StubWorker:
    """Stand-in for _LabWorker: alive is a plain attribute (the dispatcher reads .alive on both a
    property and an attribute), submit/drain/close mimic the real contract."""

    def __init__(self, results=None, alive=True, busy=False, events=None):
        self.alive = alive
        self.busy = busy
        self._results = list(results or [])
        self.submitted = []
        self.closed = False
        self._events = events

    def submit(self, seq, fs):
        if self.busy:
            return False
        self.submitted.append(seq)
        return True

    def drain(self):
        out, self._results = self._results, []
        return out

    def close(self, timeout=3.0):
        self.closed = True
        if self._events is not None:
            self._events.append("worker")
        return []


def make_ev(worker=None, recording=False, cap=None):
    ev = lab.LiveEvaluator.__new__(lab.LiveEvaluator)
    ev.cfg = {"recognition": {}, "liveness": {}, "cameras": {}}
    ev.cap = cap if cap is not None else FakeCap()
    ev.models = FakeModels()
    ev.devices = {"ir": "/dev/videoX"}
    ev.primary = "ir"
    ev.subject = "me"
    ev.kind = "genuine"
    ev.window = 6
    ev.obs = {}
    ev.recorder = None
    ev.recording = recording
    ev.records = deque(maxlen=100)
    ev._csv = None
    ev._writer = None
    ev.last = None
    ev.last_frames = {}
    ev.last_obs = {}
    ev.last_fused = {}
    ev._prev_box = {}
    ev._last_eval = 0.0
    ev._last_capture_ms = 0.0
    ev._fps_t = 0.0
    ev._fps_n = 0
    ev.fps = 0.0
    ev.n_steps = 0
    ev.n_face = 0
    ev._worker = worker
    ev._seq = 0
    ev._respawns = 0
    ev._worker_err_logged = False
    ev.decide = lambda s: ({}, "")     # avoid needing a store; decision math is covered by test_lab
    return ev


class DispatcherTests(unittest.TestCase):
    def test_preview_box_refreshes_every_frame(self):
        """last_obs carries a frame + box from the cheap parent-side detect, so the overlay tracks at
        camera rate independently of any evaluation."""
        ev = make_ev(worker=StubWorker())
        ev.step()
        self.assertIn("ir", ev.last_obs)
        obs = ev.last_obs["ir"][-1]
        self.assertIsInstance(obs.box, Box)
        self.assertIs(ev.last_frames["ir"], ev.last_obs["ir"][-1].frame)

    def test_absent_worker_runs_in_process(self):
        ev = make_ev(worker=None)
        ev.evaluate = lambda fs, cap=None: face_sample()
        s = ev.step()
        self.assertIsNotNone(s)
        self.assertEqual(len(ev.records), 1)
        self.assertEqual(ev.n_steps, 1)
        self.assertEqual(ev.n_face, 1)
        self.assertIs(ev.last, s)

    def test_worker_result_is_finished_and_recorded(self):
        canned = face_sample()
        w = StubWorker(results=[("ok", 0, canned)])
        ev = make_ev(worker=w)
        s = ev.step()
        self.assertIs(s, canned)
        self.assertEqual(w.submitted, [0])          # the frame-set was handed to the worker
        self.assertEqual(ev._seq, 1)
        self.assertEqual(len(ev.records), 1)
        self.assertEqual(ev.n_steps, 1)
        self.assertEqual(s.subject, "me")           # stamped from live parent state

    def test_empty_sample_before_first_result(self):
        """With a worker but nothing back yet, step() returns a transient no-face Sample (not recorded)
        so the preview renders from frame one."""
        ev = make_ev(worker=StubWorker(results=[]))
        s = ev.step()
        self.assertIsInstance(s, lab.Sample)
        self.assertFalse(any(s.faces.values()))
        self.assertEqual(len(ev.records), 0)
        self.assertEqual(ev.n_steps, 0)
        self.assertIsNone(ev.last)

    def test_err_result_keeps_last_and_logs_once(self):
        prior = face_sample()
        w = StubWorker(results=[("err", 0, "boom")])
        ev = make_ev(worker=w)
        ev.last = prior
        with contextlib.redirect_stderr(io.StringIO()):
            ev.step()
            self.assertIs(ev.last, prior)           # a worker error never disturbs the last good sample
            self.assertTrue(ev._worker_err_logged)
            self.assertEqual(len(ev.records), 0)
            w._results = [("err", 1, "boom again")]  # a second error must not raise and stays silenced
            ev.step()
        self.assertIs(ev.last, prior)

    def test_worker_death_respawns_twice_then_disables(self):
        made = []

        def fake_make():
            made.append(1)
            return StubWorker(alive=False)

        ev = make_ev(worker=StubWorker(alive=False))
        ev._make_worker = lambda factory=None: fake_make()
        ev.evaluate = lambda fs, cap=None: face_sample()
        with contextlib.redirect_stderr(io.StringIO()):
            for _ in range(3):                       # three dead workers -> 2 respawns, then give up
                ev.step()
        self.assertEqual(len(made), 2)
        self.assertEqual(ev._respawns, 2)
        self.assertIsNone(ev._worker)                # permanently disabled -> in-process from here
        ev.step()                                    # and the in-process path now runs and records
        self.assertEqual(len(ev.records), 1)

    def test_recording_forces_dense_in_process_and_bypasses_worker(self):
        w = StubWorker(results=[("ok", 0, face_sample())])
        ev = make_ev(worker=w, recording=True)
        ev.evaluate = lambda fs, cap=None: face_sample()
        for _ in range(4):
            ev.step()
        self.assertEqual(len(ev.records), 4)         # every frame recorded, none dropped
        self.assertEqual(w.submitted, [])            # the worker was not used while recording

    def test_no_camera_returns_none(self):
        ev = make_ev(worker=StubWorker())
        ev.cap = None
        self.assertIsNone(ev.step())


class CloseTests(unittest.TestCase):
    def test_worker_closed_before_camera(self):
        events = []
        cap = FakeCap()
        cap.events = events
        w = StubWorker(events=events)
        ev = make_ev(worker=w, cap=cap)
        ev.stop_recording = lambda: None            # no CSV in this unit
        ev.close()
        self.assertTrue(w.closed)
        self.assertTrue(cap.closed)
        self.assertEqual(events, ["worker", "cap"])  # child stopped before the camera is released
        self.assertIsNone(ev._worker)

    def test_close_survives_a_worker_that_raises(self):
        cap = FakeCap()
        w = StubWorker()
        w.close = lambda timeout=3.0: (_ for _ in ()).throw(RuntimeError("stuck"))
        ev = make_ev(worker=w, cap=cap)
        ev.stop_recording = lambda: None
        ev.close()                                   # must not propagate
        self.assertTrue(cap.closed)
        self.assertIsNone(ev._worker)


class FakeProc:
    """Stand-in for a multiprocessing.Process so _LabWorker.close() can be driven without a spawn."""

    def __init__(self, alive=True, dies_on_join=True):
        self._alive = alive
        self._dies_on_join = dies_on_join
        self.joined = False
        self.terminated = False

    def is_alive(self):
        return self._alive

    def join(self, timeout=None):
        self.joined = True
        if self._dies_on_join:
            self._alive = False

    def terminate(self):
        self.terminated = True
        self._alive = False


class PicklabilityTests(unittest.TestCase):
    """Everything crossing the spawn boundary must pickle. The handle tests use stdlib queues (which
    never serialize), so assert it directly — a future unpicklable Sample field would otherwise fail
    silently in mp.Queue's feeder thread (dropped result, live box but no numbers, no error)."""

    def test_sample_round_trips(self):
        import pickle
        s = face_sample()
        s.recognised = {"ir": True, "rgb": False}
        s.timings = {"capture": 1.0, "observe": 80.0, "recognise": 2.0, "liveness": 3.0, "pose": 4.0}
        s.decisions = {"convenience": True, "balanced": True, "strict": False}
        s.votes = [("cross", "PASS", "agree"), ("motion", "ABSTAIN", "still")]
        s2 = pickle.loads(pickle.dumps(s))
        self.assertEqual(s2.raw, s.raw)
        self.assertEqual(s2.votes, s.votes)
        self.assertEqual(s2.recognised, s.recognised)
        self.assertEqual(s2.timings, s.timings)
        self.assertEqual(s2.decisions, s.decisions)

    def test_frameset_round_trips(self):
        import pickle
        fs2 = pickle.loads(pickle.dumps(frameset()))
        self.assertEqual(set(fs2), {"ir"})
        self.assertEqual(fs2["ir"].spectrum, "ir")
        self.assertEqual(fs2["ir"].gray.shape, (60, 80))


class WorkerHandleTests(unittest.TestCase):
    """_LabWorker.submit/drain/pending with stdlib queues (no process): multiprocessing.Queue raises
    the same queue.Full/queue.Empty, so the accounting logic is exercised faithfully."""

    def _handle(self, proc=None):
        w = lab._LabWorker.__new__(lab._LabWorker)
        w.req = queue.Queue(maxsize=1)
        w.res = queue.Queue()
        w.pending = 0
        w.proc = proc
        return w

    def test_close_drains_in_flight_then_sentinels_and_joins(self):
        w = self._handle(FakeProc(alive=True))
        w.pending = 1
        w.res.put(("ok", 0, face_sample()))          # a result still in flight at shutdown
        drained = w.close(timeout=1.0)
        self.assertEqual(len(drained), 1)            # absorbed before stopping
        self.assertEqual(w.pending, 0)
        self.assertIsNone(w.req.get_nowait())        # None sentinel enqueued for a clean child exit
        self.assertTrue(w.proc.joined)
        self.assertFalse(w.proc.terminated)          # it exited on join, no need to terminate

    def test_close_terminates_a_stuck_child(self):
        w = self._handle(FakeProc(alive=True, dies_on_join=False))
        drained = w.close(timeout=0.2)
        self.assertEqual(drained, [])
        self.assertTrue(w.proc.terminated)           # still alive after join -> terminated

    def test_submit_backpressure_and_drain(self):
        w = self._handle()
        self.assertTrue(w.submit(0, frameset()))     # first set accepted
        self.assertEqual(w.pending, 1)
        self.assertFalse(w.submit(1, frameset()))    # queue full -> dropped, never blocks
        self.assertEqual(w.pending, 1)
        w.res.put(("ok", 0, face_sample()))          # a result comes back
        got = w.drain()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "ok")
        self.assertEqual(w.pending, 0)               # pending reconciled
        self.assertEqual(w.drain(), [])              # draining empty is fine


if __name__ == "__main__":
    unittest.main()
