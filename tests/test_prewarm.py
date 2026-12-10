"""Pre-warm-on-lock (roadmap R5): the holder lifecycle, the logind classifier, the engine reuse
shim, and the daemon wiring. All camera-free — the camera open is a injected fake."""
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from ward import daemon, prewarm
from ward.engine.capture import ReadyCapture


class FakeCap:
    """Stands in for engine.capture.Capture: just the surface pre-warm and the engine touch."""

    def __init__(self, spectra, lost=""):
        self.spectra = list(spectra)
        self.lost = lost
        self.notes = []
        self.closed = False

    def close(self):
        self.closed = True


class Classify(unittest.TestCase):
    def test_lock_unlock_signals(self):
        self.assertEqual(prewarm.classify("/org/.../session/_1: org.freedesktop.login1.Session.Lock ()"), "arm")
        self.assertEqual(prewarm.classify("/org/.../session/_1: org.freedesktop.login1.Session.Unlock ()"), "release")

    def test_locked_hint_property(self):
        self.assertEqual(prewarm.classify("... PropertiesChanged ... 'LockedHint': <true> ..."), "arm")
        self.assertEqual(prewarm.classify("... PropertiesChanged ... 'LockedHint': <false> ..."), "release")

    def test_prepare_for_sleep(self):
        self.assertEqual(prewarm.classify("... Manager.PrepareForSleep (true)"), "release")   # suspending: free the camera
        self.assertEqual(prewarm.classify("... Manager.PrepareForSleep (false)"), "arm")       # resumed: anticipate unlock

    def test_unrelated_lines_ignored(self):
        self.assertIsNone(prewarm.classify(""))
        self.assertIsNone(prewarm.classify("org.freedesktop.login1.Manager.SessionNew ..."))
        self.assertIsNone(prewarm.classify("some noise"))


def make_prewarm(cap=None, opener=None, idle_s=0.0, lock=None):
    calls = {"n": 0}

    def default_opener(_cfg):
        calls["n"] += 1
        return cap if cap is not None else FakeCap(["ir", "rgb"])

    pw = prewarm.Prewarm(SimpleNamespace(load=lambda: {}), lock or threading.Lock(),
                         opener=opener or default_opener, idle_s=idle_s)
    return pw, calls


class Lifecycle(unittest.TestCase):
    def test_arm_then_take_reuses_the_same_capture(self):
        cap = FakeCap(["ir", "rgb"])
        pw, calls = make_prewarm(cap=cap)
        pw.arm()
        self.assertEqual(calls["n"], 1)
        self.assertIs(pw.take(), cap)          # the attempt gets exactly what was pre-opened
        self.assertIsNone(pw.take())           # and only once — the slot is now empty
        self.assertFalse(cap.closed)           # ownership passed to the attempt; pre-warm must not close it

    def test_arm_is_idempotent_and_does_not_reopen(self):
        cap = FakeCap(["ir"])
        pw, calls = make_prewarm(cap=cap)
        pw.arm(); pw.arm(); pw.arm()
        self.assertEqual(calls["n"], 1)
        self.assertIs(pw.take(), cap)

    def test_release_closes_a_held_capture(self):
        cap = FakeCap(["ir"])
        pw, _ = make_prewarm(cap=cap)
        pw.arm()
        pw.release()
        self.assertTrue(cap.closed)
        self.assertIsNone(pw.take())

    def test_release_when_empty_is_a_noop(self):
        pw, calls = make_prewarm()
        pw.release()                            # never armed: nothing to close, no error
        self.assertEqual(calls["n"], 0)

    def test_opener_failure_leaves_it_cold(self):
        def boom(_cfg):
            raise RuntimeError("camera busy")
        pw, _ = make_prewarm(opener=boom)
        pw.arm()                                # fail-open: no exception escapes
        self.assertIsNone(pw.take())

    def test_arm_skips_when_the_camera_lock_is_held(self):
        # an attempt (or another arm) holds the camera: pre-warm must not block or double-open
        lock = threading.Lock()
        lock.acquire()
        pw, calls = make_prewarm(lock=lock)
        pw.arm()
        self.assertEqual(calls["n"], 0)
        self.assertIsNone(pw.take())
        lock.release()

    def test_open_cameras_cancels_the_pending_open_on_timeout(self):
        # finding B: result() raises on timeout but leaves the open thread running — must .cancel()
        from ward.engine import config as cfgmod
        from ward.engine import emitter as emitmod
        from ward.engine import capture as capmod
        cancelled = {"n": 0}

        class FakePending:
            def result(self, timeout):
                raise capmod.CaptureError("camera open timed out")

            def cancel(self):
                cancelled["n"] += 1

        with mock.patch.object(cfgmod, "camera_paths", return_value=({"ir": "/dev/video2"}, [])), \
             mock.patch.object(emitmod, "Emitter", side_effect=Exception("no emitter")), \
             mock.patch.object(capmod.Capture, "open_async", return_value=FakePending()):
            with self.assertRaises(capmod.CaptureError):
                prewarm.open_cameras({}, timeout=0.01)
        self.assertEqual(cancelled["n"], 1)      # the in-flight open was cancelled, not orphaned

    def test_idle_timer_releases(self):
        cap = FakeCap(["ir"])
        pw, _ = make_prewarm(cap=cap, idle_s=0.05)
        pw.arm()
        done = threading.Event()
        # the timer fires release() ~50 ms out; poll briefly
        for _ in range(40):
            if cap.closed:
                done.set(); break
            threading.Event().wait(0.01)
        self.assertTrue(done.is_set())


class Watcher(unittest.TestCase):
    def test_watch_drives_arm_and_release_in_order(self):
        actions = []
        rec = SimpleNamespace(arm=lambda: actions.append("arm"), release=lambda: actions.append("release"))
        lines = [
            "noise\n",
            "/s/_1: org.freedesktop.login1.Session.Lock ()\n",
            "/s/_1: org.freedesktop.login1.Session.Unlock ()\n",
        ]
        prewarm.watch(rec, lines=lines)
        self.assertEqual(actions, ["arm", "release"])

    def test_watch_swallows_errors(self):
        def blow_up():
            raise RuntimeError("boom")
        rec = SimpleNamespace(arm=blow_up, release=lambda: None)
        prewarm.watch(rec, lines=["/s: org.freedesktop.login1.Session.Lock ()\n"])  # no exception


class Shim(unittest.TestCase):
    def test_ready_capture_presents_an_open_capture(self):
        cap = FakeCap(["ir", "rgb"])
        cap.notes = ["a note"]
        rc = ReadyCapture(cap)
        self.assertIsNone(rc.wait_primary(0))
        self.assertIs(rc.result_primary(1.0), cap)
        self.assertIs(rc.result(), cap)
        self.assertIsNone(rc.cancel())
        self.assertEqual(rc.primary, "ir")
        self.assertEqual(rc.notes, ["a note"])


class StubHolder:
    def __init__(self, cap):
        self._cap = cap

    def take(self):
        c, self._cap = self._cap, None
        return c


def bare_resident():
    r = daemon.Resident.__new__(daemon.Resident)
    r.cfgmod = SimpleNamespace(load=lambda: {"timing": {"hard_timeout_ms": 1000}, "recognition": {}})
    r.models, r.key = object(), None
    r.lock = threading.Lock(); r.started = 0.0; r.budget_s = 0.0
    r.warm = lambda cfg: None
    r.prewarm = None
    return r


class DaemonWiring(unittest.TestCase):
    def test_prewarmed_capture_is_handed_to_the_engine(self):
        r = bare_resident()
        cap = FakeCap(["ir", "rgb"])
        r.prewarm = StubHolder(cap)
        with mock.patch("ward.engine.auth.Engine") as Eng, mock.patch.object(daemon, "outcome_dict", lambda o: {}):
            Eng.return_value.authenticate.return_value = object()
            r.attempt({"user": "octave"}, [].append)
        Eng.return_value.authenticate.assert_called_once()
        _args, kw = Eng.return_value.authenticate.call_args
        self.assertIs(kw.get("prewarm_cap"), cap)
        self.assertIsNone(r.prewarm.take())           # consumed

    def test_prewarmed_capture_closed_on_normal_return(self):
        # finding C: authenticate has early-return paths (lockout/no-models/policy/…) that never
        # consume prewarm_cap. The daemon must close it regardless, or the exclusive camera leaks.
        r = bare_resident()
        cap = FakeCap(["ir", "rgb"])
        r.prewarm = StubHolder(cap)
        with mock.patch("ward.engine.auth.Engine") as Eng, mock.patch.object(daemon, "outcome_dict", lambda o: {}):
            Eng.return_value.authenticate.return_value = object()   # engine returns without touching pre
            r.attempt({"user": "octave"}, [].append)
        self.assertTrue(cap.closed)                                  # daemon closed it in its finally

    def test_prewarmed_capture_closed_if_engine_raises_before_use(self):
        r = bare_resident()
        cap = FakeCap(["ir"])
        r.prewarm = StubHolder(cap)
        with mock.patch("ward.engine.auth.Engine", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                r.attempt({"user": "octave"}, [].append)
        self.assertTrue(cap.closed)                   # taken but engine never ran: must not leak

    def test_no_prewarm_configured_is_fine(self):
        r = bare_resident()                           # r.prewarm is None
        with mock.patch("ward.engine.auth.Engine") as Eng, mock.patch.object(daemon, "outcome_dict", lambda o: {}):
            Eng.return_value.authenticate.return_value = object()
            r.attempt({"user": "octave"}, [].append)
        _args, kw = Eng.return_value.authenticate.call_args
        self.assertIsNone(kw.get("prewarm_cap"))


if __name__ == "__main__":
    unittest.main()
