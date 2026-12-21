"""Pre-warm the cameras on screen lock (roadmap R5).

The resident daemon (ward/daemon.py) already keeps Python, OpenCV, dlib and the face models warm,
so an attempt pays only the camera open and the recognition. The camera open is now the biggest
remaining cost at the lock screen: a V4L2 open blocks ~0.4–2 s in the driver, the IR LED ramps for
~0.4 s, and auto-exposure takes a second or two to settle. All of that happens *after* the user
lifts the lid.

R5 moves it earlier. The daemon watches logind for the screen locking; while it is locked it opens
the cameras and lights the IR emitter, so exposure has already settled by the time the unlock
attempt arrives. The attempt then reuses that open Capture (see engine/auth.py + ReadyCapture) and
starts recognising on the first frame. If no attempt comes, the cameras are released after IDLE_S
so a video call or the browser can use them.

Fail-open, like everything on the auth path (golden rule 3): if logind can't be watched, if the
open fails, or if the pre-opened Capture is stale when the attempt runs, the attempt simply opens
the cameras itself exactly as it does without the daemon. Pre-warm is a speed-up, never a
dependency. The exclusive camera is shared with attempts through the daemon's one attempt-lock
(`camera_lock`): the pre-open takes it the same way an attempt does, so the two never open the
device at once.
"""
from __future__ import annotations

import subprocess
import threading
import time

IDLE_S = 20.0            # release the cameras this long after a lock with no attempt (calls/browser get them back)
OPEN_TIMEOUT_S = 4.0     # bound the pre-open so a wedged driver can never hold camera_lock forever


def _log(msg: str) -> None:
    """One line to the daemon's stdout → the journal. Pre-warm had no visibility at all, so a lock
    that failed to pre-open looked identical to one that worked; these lines make it diagnosable."""
    print(f"wardd: {msg}", flush=True)


def open_cameras(cfg: dict, timeout: float = OPEN_TIMEOUT_S):
    """Open every configured camera and light the IR emitter, returning a streaming Capture.

    This is the generic, user-independent open: it opens whatever cameras the config resolves (the
    attempt later uses the subset the enrolled user needs). The IR LEDs are turned on and the
    transient emitter handle is closed — the LED state persists in hardware, so the attempt's own
    emitter handle re-asserts an already-lit LED (its ~0.4 s ramp has overlapped the lock)."""
    from .engine import config as cfgmod
    from .engine import emitter as emitmod
    from .engine.capture import Capture, CaptureError

    paths, _notes = cfgmod.camera_paths(cfg)
    devices = {s: paths[s] for s in ("ir", "rgb") if paths.get(s)}
    if not devices:
        raise CaptureError("no camera configured to pre-warm")
    if "ir" in devices:
        try:
            em = emitmod.Emitter(devices["ir"])
            if em.available:
                em.on()
            em.close()                       # leave the LED lit; close() only drops the handle
        except Exception:
            pass                             # emitter is best-effort; the shadow voter abstains if dark
    pending = Capture.open_async(devices)
    try:
        return pending.result(timeout)
    except BaseException:
        pending.cancel()                     # result() raises on timeout WITHOUT stopping the open thread;
        raise                                # cancel it so a wedged/slow driver never orphans an open /dev handle



class Prewarm:
    """Holds a pre-opened Capture ready for the next attempt (roadmap R5).

    Lifecycle, all fail-open:
      arm()     — called on lock. Opens the cameras (under camera_lock, so it never collides with a
                  running attempt) and starts the idle timer. A no-op if already warm.
      take()    — called by the daemon at the START of an attempt, while it holds camera_lock. Hands
                  the open Capture to the attempt (which now owns and closes it) and returns it, or
                  None if nothing is warm. Cancels the idle timer.
      release() — called on unlock, on suspend, or by the idle timer. Closes any held Capture.

    camera_lock is the daemon's single attempt-lock (Resident.lock): acquiring it before opening
    guarantees the pre-open and an attempt never touch the exclusive camera at the same time."""

    def __init__(self, cfgmod, camera_lock: threading.Lock, opener=open_cameras, idle_s: float = IDLE_S):
        self._cfgmod = cfgmod
        self._camera_lock = camera_lock
        self._opener = opener
        self._idle_s = idle_s
        self._lock = threading.Lock()        # guards the cap slot and the timer
        self._cap = None
        self._timer: threading.Timer | None = None

    def arm(self) -> None:
        """Open the cameras ahead of an attempt. Returns at once (and skips) if an attempt or
        another pre-open holds the camera — never blocks the caller or an attempt. The open AND the
        store happen under camera_lock, so take()/release() can never collide with an in-flight open."""
        with self._lock:
            if self._cap is not None:        # already warm: just restart the idle countdown
                self._rearm_timer()
                return
        if not self._camera_lock.acquire(blocking=False):
            _log("prewarm: lock, but an attempt holds the camera — leaving it to the attempt")
            return                           # an attempt holds the camera: leave it to them
        try:
            t0 = time.monotonic()
            try:
                cap = self._opener(self._cfgmod.load())
            except Exception as e:
                cap = None                   # driver busy / no camera / timeout: stay cold, the attempt opens its own
                _log(f"prewarm: lock, but pre-open failed ({e}) — the attempt will open its own cameras")
            if cap is not None:
                with self._lock:
                    self._cap = cap          # stored while still holding camera_lock
                    self._rearm_timer()
                _log(f"prewarm: cameras warm in {int((time.monotonic() - t0) * 1000)} ms "
                     f"(held up to {int(self._idle_s)} s for the unlock)")
        finally:
            self._camera_lock.release()

    def take(self):
        """Hand the warm Capture to an attempt. The daemon calls this holding camera_lock, so no
        pre-open or release is in flight. The attempt owns and closes whatever it gets."""
        with self._lock:
            cap, self._cap = self._cap, None
            self._cancel_timer()
            if cap is not None:
                _log("prewarm: unlock reused the pre-opened cameras (camera-open cost skipped)")
            return cap

    def release(self) -> None:
        """Drop and close any warm Capture (unlock / suspend / idle timer). Closes under camera_lock
        so the device is never closed while an attempt or a pre-open is touching it. Callers (the
        idle Timer and the logind watcher) never hold camera_lock, so this cannot self-deadlock."""
        with self._camera_lock:
            with self._lock:
                cap, self._cap = self._cap, None
                self._cancel_timer()
            if cap is not None:
                _log("prewarm: released the pre-opened cameras (unlock, suspend, or idle timeout)")
                _close(cap)

    # -- timer helpers, called under self._lock --------------------------------------------------
    def _rearm_timer(self) -> None:
        self._cancel_timer()
        if self._idle_s and self._idle_s > 0:
            self._timer = threading.Timer(self._idle_s, self.release)
            self._timer.daemon = True
            self._timer.start()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


def _close(cap) -> None:
    try:
        cap.close()
    except Exception:
        pass


# --- logind signal watcher ----------------------------------------------------------------------
# We watch the SYSTEM bus (org.freedesktop.login1) because the daemon runs as root and the session
# bus is per-user. logind is the portable, greeter-independent source of lock state. GNOME, KDE and
# the lockers set the session's LockedHint and/or emit Session.Lock/Unlock; PrepareForSleep frames
# suspend/resume. gdbus (from glib, always present where a GTK desktop runs) monitors it without a
# D-Bus library, keeping the daemon dependency-free. This wiring is UNVERIFIED on real desktops
# (which exact signal each greeter emits varies) — hence it is best-effort and strictly fail-open:
# a mis-parse or a missing gdbus just means no pre-warm, never a broken auth.

_MONITOR_CMD = ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1"]


def classify(line: str):
    """Map one gdbus-monitor line to 'arm', 'release', or None. Pure, so it is unit-tested."""
    s = line.strip()
    low = s.lower()
    if "lockedhint" in low:                                  # PropertiesChanged on a Session
        if "true" in low:
            return "arm"
        if "false" in low:
            return "release"
        return None
    if ".session.unlock" in low:
        return "release"
    if ".session.lock" in low:
        return "arm"
    if "prepareforsleep" in low:                             # suspend starts → free the camera; resume → anticipate unlock
        return "release" if "true" in low else "arm"
    return None


def watch(prewarm: Prewarm, lines=None) -> None:
    """Drive `prewarm` from a stream of gdbus-monitor lines. `lines` is injectable for tests;
    by default it spawns `gdbus monitor`. Any error ends the watch quietly (fail-open)."""
    owns_proc = lines is None
    proc = None
    try:
        if lines is None:
            proc = subprocess.Popen(_MONITOR_CMD, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            lines = proc.stdout
            _log("prewarm: watching logind for screen lock/unlock (gdbus, system bus)")
        for line in lines:
            action = classify(line)
            if action == "arm":
                prewarm.arm()
            elif action == "release":
                prewarm.release()
        _log("prewarm: logind monitor stream ended — pre-warm is off until the daemon restarts")
    except Exception as e:
        _log(f"prewarm: logind watch stopped ({e}) — pre-warm is off until the daemon restarts")
    finally:
        if owns_proc and proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass


def start(prewarm: Prewarm) -> threading.Thread:
    """Start the logind watcher on a daemon thread and return it."""
    t = threading.Thread(target=watch, args=(prewarm,), name="ward-prewarm", daemon=True)
    t.start()
    return t
