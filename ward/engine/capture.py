"""Synchronized capture from the IR and/or RGB camera (DESIGN.md §6.2).

Frames are delivered as `Frame` objects carrying both a greyscale and an RGB view,
because dlib's detector wants grey/RGB and its recogniser wants RGB.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

from . import ambient, brightness

CAPTURE_WIDTH = 640   # RGB cameras are asked for this size; IR streams are usually already small
TARGET_FPS = 30       # ask every camera for its fastest common mode (IR modules default to 15)
SYNC_TOLERANCE_MS = 40
LOOPBACK_DRIVERS = ("v4l2 loopback", "v4l2loopback", "vivid")


@dataclass
class Frame:
    spectrum: str        # "ir" | "rgb"
    t: float             # monotonic seconds
    gray: np.ndarray     # HxW uint8
    rgb: np.ndarray      # HxWx3 uint8 (grey replicated for IR)


class CaptureError(Exception):
    pass


def driver_name(device: str) -> str:
    """Kernel driver behind /dev/videoN, to refuse virtual devices (§2)."""
    n = os.path.basename(device)
    try:
        real = os.path.realpath(f"/sys/class/video4linux/{n}/device")
        # USB: .../usb1/1-1/1-1:1.0 ; the 'driver' symlink names the driver (uvcvideo)
        drv = os.path.basename(os.path.realpath(os.path.join(real, "driver")))
        name = open(f"/sys/class/video4linux/{n}/name").read().strip()
        return f"{drv}:{name}"
    except OSError:
        return "?"


def is_physical(device: str) -> bool:
    d = driver_name(device).lower()
    return not any(x in d for x in LOOPBACK_DRIVERS)


def _to_frame(spectrum: str, img: np.ndarray) -> Frame:
    if img.dtype != np.uint8:                      # Y16 / 10-bit IR nodes: scale to 8 bits for the detector
        img = cv2.convertScaleAbs(img, alpha=255.0 / max(1.0, float(img.max())))
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if spectrum == "ir":
        rgb = cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
    else:
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB) if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2RGB)
    return Frame(spectrum, time.monotonic(), gray, rgb)


class _Reader(threading.Thread):
    """Drains one camera continuously so callers always get the newest frame without blocking
    on the driver. Decoding happens here too, off the processing thread."""

    def __init__(self, spectrum: str, cap: cv2.VideoCapture):
        super().__init__(daemon=True, name=f"ward-{spectrum}")
        self.spectrum, self.cap = spectrum, cap
        self.cond = threading.Condition()
        self.frame: Frame | None = None
        self.seq = 0
        self.stop = False

    def run(self) -> None:
        while not self.stop:
            ok, img = self.cap.read()
            if not ok or img is None:
                time.sleep(0.005)
                continue
            fr = _to_frame(self.spectrum, img)
            with self.cond:
                self.frame, self.seq = fr, self.seq + 1
                self.cond.notify_all()

    def latest(self, after_seq: int = -1, timeout: float = 0.2) -> tuple[Frame | None, int]:
        """Newest frame; if after_seq is given, wait (bounded) for a frame newer than it."""
        with self.cond:
            if (after_seq >= 0 and self.seq <= after_seq) or self.frame is None:
                self.cond.wait_for(lambda: (self.seq > after_seq and self.frame is not None) or self.stop, timeout)   # also: no frame yet
            return self.frame, self.seq


def _open_one(spectrum: str, path: str, retries: int = 2, retry_ms: int = 150) -> cv2.VideoCapture:
    """Open one camera. A busy V4L2 device is retried briefly: the most common cause is the previous
    attempt (or a preview) still releasing it (roadmap R3). An IPU6/MIPI sensor (no V4L2 node) is
    routed to the experimental libcamera backend."""
    from .libcamera_capture import LibcameraVideoCapture, is_libcamera_device
    if is_libcamera_device(path):
        # IPU6/MIPI: no /dev/videoN capture node — open via libcamera (experimental, fails open)
        return LibcameraVideoCapture(path, width=CAPTURE_WIDTH, height=CAPTURE_WIDTH * 9 // 16)
    if not os.path.exists(path):
        raise CaptureError(f"{spectrum} camera {path} does not exist")
    if not is_physical(path):
        raise CaptureError(f"{path} is a virtual video device; refusing")
    idx = int(path.replace("/dev/video", ""))
    for attempt in range(retries + 1):
        cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
        if cap.isOpened():
            break
        cap.release()
        if attempt < retries:
            time.sleep(retry_ms / 1000)
    else:
        raise CaptureError(f"cannot open {spectrum} camera {path} (busy?)")
    if spectrum == "rgb":
        # MJPG keeps 30 fps at any size; raw YUYV drops to 5–10 fps above VGA on USB 2
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_WIDTH * 9 // 16)
    # NOTE: never set CAP_PROP_BUFFERSIZE=1 here — on UVC IR modules it halves the
    # frame rate (measured 29.7 → 15.3 fps). The reader thread keeps frames fresh instead.
    cap.set(cv2.CAP_PROP_FPS, TARGET_FPS)
    return cap


class Capture:
    def __init__(self, devices: dict[str, str], _opened: dict[str, cv2.VideoCapture] | None = None):
        """devices: {"ir": "/dev/video2", "rgb": "/dev/video0"} — missing/empty entries are skipped.
        The devices are opened in parallel (each V4L2 open blocks ~150–500 ms in the driver and
        releases the GIL, roadmap R1); `Capture.open_async` starts that while the caller loads models."""
        self.caps: dict[str, cv2.VideoCapture] = {}
        self.readers: dict[str, _Reader] = {}
        self._seen: dict[str, int] = {}
        wanted = {s: p for s, p in devices.items() if p}
        if not wanted:
            raise CaptureError("no camera configured")
        self.notes: list[str] = []
        if _opened is None:
            _opened = _open_all(wanted, decide=_light_filter(wanted, self.notes))
        self.devices = {s: p for s, p in wanted.items() if s in _opened}
        self._starved = 0
        self._dropped_rgb = False
        self.lost = ""                     # set when the watchdog could not reopen IR
        self.caps = {}
        self.exposure: dict[str, brightness.Exposure] = {}
        self._late = None                  # a PendingCapture still opening the secondary camera
        for spectrum, cap in _opened.items():
            self._attach(spectrum, wanted[spectrum], cap)

    def _attach(self, spectrum: str, path: str, cap) -> None:
        self.caps[spectrum] = cap; self.devices[spectrum] = path
        self.exposure[spectrum] = brightness.Exposure(cap, spectrum)
        r = _Reader(spectrum, cap)
        r.start()
        self.readers[spectrum] = r
        self._seen[spectrum] = -1

    def _absorb_late(self) -> None:
        """Attach the secondary camera once its background open finished (main thread only, so
        the reader dict never changes under an iteration). After a starvation fallback it is
        released instead: the room is dark and RGB would starve IR again."""
        late = self._late
        if late is None or late._thread.is_alive():
            return
        self._late = None
        self.notes.extend(late.notes)
        for s, c in late.late.items():
            if s in self.caps or self._dropped_rgb:
                c.release()
            else:
                self._attach(s, late.devices[s], c)

    @classmethod
    def open_async(cls, devices: dict[str, str]) -> "PendingCapture":
        return PendingCapture(devices)

    @property
    def spectra(self) -> list[str]:
        return list(self.caps)

    def read_set(self, sync: bool = True, pair_drop: bool = True) -> dict[str, Frame]:
        """The newest frame of every camera.

        sync=True (DEFAULT): wait for one fresh frame of the first (IR) camera and pair the
        others to it (the loop is paced by IR, which stays at full rate). With pair_drop=True
        any companion frame more than SYNC_TOLERANCE_MS older is dropped so the returned pair is
        simultaneous. Only ONE consumer needs that simultaneity — cross_spectrum (it compares the
        IR and RGB face boxes geometrically). shadow self-reads its own IR pair (`read_one`),
        motion uses a single spectrum, and antispoof_cnn needs only recent RGB — none need the
        pair. So the auth loop passes pair_drop=False: it keeps IR at full rate AND stops throwing
        the RGB frame away, which on a shared-USB IR+RGB module (RGB structurally ~0.4 fps against
        ~30 fps IR) otherwise discards nearly every RGB frame — starving RGB recognition and the
        anti-spoof/cross-spectrum voters of a perfectly good camera. cross_spectrum re-checks the
        timestamps itself and ABSTAINs on a stale pair, so correctness is preserved.

        sync=False (opt-in, non-auth callers only — emitter probe, enrollment pose sampling):
        return the newest not-yet-returned frame of EACH camera independently, with no
        IR-synced dropping, so a per-spectrum sampler sees RGB at its real rate."""
        if self.lost:
            raise CaptureError(self.lost)      # no camera left: the caller ends the attempt (fail open)
        self._absorb_late()
        out: dict[str, Frame] = {}
        first = True
        for spectrum, r in self.readers.items():
            if sync:
                fr, seq = r.latest(self._seen[spectrum] if first else -1)
                first = False
            else:
                # independent per camera: the newest frame this caller has not seen yet, no pairing
                fr, seq = r.latest(self._seen[spectrum])
            if fr is None:
                continue
            self._seen[spectrum] = seq
            out[spectrum] = fr
        if "ir" in out and self._watch(out["ir"]):
            return {}
        if sync and pair_drop and len(out) == 2:
            ts = [f.t for f in out.values()]
            if (max(ts) - min(ts)) * 1000 > SYNC_TOLERANCE_MS:
                # keep the newer one only; the pair is not simultaneous
                older = min(out, key=lambda s: out[s].t)
                del out[older]
        return out

    def read_one(self, spectrum: str, flush: int = 1) -> Frame | None:
        """One camera. flush=0: newest frame not yet returned to this caller (waits for it);
        flush>=1: wait for a frame captured from now on (fresh, e.g. after a pause)."""
        r = self.readers.get(spectrum)
        if r is None:
            return None
        if flush:
            _, seq = r.latest()
            fr, seq = r.latest(seq)
        else:
            fr, seq = r.latest(self._seen[spectrum])
        self._seen[spectrum] = seq
        if spectrum == "ir" and fr is not None and self._watch(fr):
            return None
        return fr

    STARVED_FRAMES = 6                 # ~200 ms: the first frame after open can be flat on a healthy stream

    def _watch(self, ir: Frame) -> bool:
        """IR starvation watchdog (see ambient.py): with RGB open in a dark room the IR node
        delivers flat frames and the LED goes out. After a few of them, drop RGB and reopen IR
        (closing RGB alone does not revive it). True when the fallback just happened — the
        caller's frame is stale and should be skipped."""
        if "rgb" not in self.caps:
            return False
        # only when RGB is dark too: a flat IR frame beside a usable RGB picture is an IR camera
        # with its LED off (or covered) — dropping RGB there would throw away the working camera
        rgb = self.readers["rgb"].frame if "rgb" in self.readers else None
        rgb_dark = rgb is None or float(rgb.gray.mean()) < brightness.FACE_DARK["rgb"]
        self._starved = self._starved + 1 if (ambient.starved(ir.gray) and rgb_dark) else 0
        if self._starved < self.STARVED_FRAMES:
            return False
        self._starved = 0
        self._dropped_rgb = True
        try:
            self._release("rgb")
            self._release("ir")
            cap = _open_one("ir", self.devices["ir"])
        except Exception as e:                       # never throw from a read: record it instead
            self.lost = f"IR starved and could not be reopened: {e}"
            self.notes.append(self.lost)
            return True
        self.caps["ir"] = cap
        self.exposure["ir"] = brightness.Exposure(cap, "ir")
        r = _Reader("ir", cap); r.start()
        self.readers["ir"] = r; self._seen["ir"] = -1
        self.devices.pop("rgb", None)
        self.notes.append("IR starved while RGB was open (dark room): continuing IR only")
        return True

    def _release(self, spectrum: str) -> None:
        r = self.readers.pop(spectrum, None)
        if r is not None:
            r.stop = True; r.join(timeout=1.0)
        ctl = self.exposure.pop(spectrum, None)
        if ctl is not None:
            ctl.restore()
        cap = self.caps.pop(spectrum, None)
        if cap is not None:
            cap.release()
        self._seen.pop(spectrum, None)

    def meter(self, spectrum: str, gray: np.ndarray, box) -> brightness.FaceLight:
        """Meter the face and, if this camera accepts manual exposure, steer it toward the target."""
        light = brightness.meter(gray, box)
        ctl = self.exposure.get(spectrum)
        if ctl is not None:
            ctl.steer(light)
        return light

    def warm_up(self, n: int = 3) -> None:
        """Wait until every camera has delivered n frames."""
        for spectrum, r in self.readers.items():
            deadline = time.monotonic() + 2.0
            while r.seq < n and time.monotonic() < deadline:
                r.latest(r.seq, 0.1)

    def close(self) -> None:
        if getattr(self, "_closed", False):    # idempotent: a pre-warmed Capture may be closed by the
            return                             # engine (reuse path) AND by the daemon's finally (safety net)
        self._closed = True
        late, self._late = self._late, None
        if late is not None:                   # still opening the secondary camera: whatever it opens is released
            late.cancel(caps=False)
        for r in self.readers.values():
            r.stop = True
        for r in self.readers.values():
            r.join(timeout=1.0)
        for ctl in self.exposure.values():
            ctl.restore()                      # leave the camera as we found it
        for cap in self.caps.values():
            cap.release()
        self.caps.clear(); self.readers.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class ReadyCapture:
    """A Capture that is ALREADY open, presented through the PendingCapture interface (roadmap R5
    pre-warm on lock). The daemon opens the cameras while the screen is locked; when the unlock
    attempt arrives the engine's open path finds this instead of calling open_async(), so there is
    no V4L2 open (~0.4–2 s) on the critical path. The engine owns the wrapped Capture from then on
    and closes it in its own `finally`, exactly as it would a freshly opened one — so ownership is
    unambiguous and nothing leaks (golden rule 3)."""

    def __init__(self, cap: "Capture"):
        self.cap = cap
        self.notes: list[str] = list(cap.notes)
        self.primary = cap.spectra[0] if cap.spectra else ""

    def wait_primary(self, timeout: float) -> None:
        return None                              # already streaming

    def result_primary(self, timeout: float | None = None) -> "Capture":
        return self.cap

    def result(self, timeout: float | None = None) -> "Capture":
        return self.cap

    def cancel(self) -> None:
        return None                              # the engine closes the Capture; nothing half-open here


LUX_WAIT_S = 2.5          # the ambient-light read may wake a sleeping sensor hub (~2 s measured)


def _light_filter(wanted: dict[str, str], notes: list[str]):
    """Start the ambient-light decision (ambient.for_light) in the background and return a
    function that, given the devices still to open, drops RGB when the room is dark. The light
    read can take ~2 s on a cold sensor hub, so IR opens meanwhile instead of waiting for it; an
    answer that does not come in time keeps RGB (the starvation watchdog still covers the dark)."""
    if not (wanted.get("ir") and wanted.get("rgb")):
        return None
    box: dict = {}
    t = threading.Thread(target=lambda: box.update(r=ambient.for_light(dict(wanted))), name="ward-lux", daemon=True)
    t.start()

    def decide(rest: dict[str, str]) -> dict[str, str]:
        t.join(LUX_WAIT_S)
        if "r" not in box:
            return rest
        keep, note = box["r"]
        if note:
            notes.append(note)
        return {s: p for s, p in rest.items() if s in keep}
    return decide


def _open_all(wanted: dict[str, str], primary_open: threading.Event | None = None, decide=None) -> dict[str, cv2.VideoCapture]:
    """Open the devices. IR opens FIRST and alone: both nodes of a Windows-Hello module sit behind
    one USB device whose driver serialises the opens, and a racing RGB open delayed the IR stream —
    the one that lights the LEDs — by ~0.4 s (measured: IR's first frame 0.6 s alone, 1.0 s racing
    RGB). If the preferred camera is busy/unopenable but another is configured, that one becomes the
    primary (fall back rather than fail the whole capture). A SECONDARY that fails to open is skipped,
    not fatal — the primary carries it (fail soft). Only when NOTHING opens do we raise. `primary_open`
    is set as soon as the primary streams; `decide` (see _light_filter) may drop devices from the rest."""
    results: dict[str, cv2.VideoCapture] = {}

    def work(spectrum: str, path: str) -> None:
        try:
            results[spectrum] = _open_one(spectrum, path)
        except CaptureError:
            pass                                      # a secondary that fails is simply absent

    order = sorted(wanted, key=lambda s: s != "ir")
    primary: str | None = None
    first_err: CaptureError | None = None
    for s in order:                                   # preferred first, else the first that opens
        try:
            results[s] = _open_one(s, wanted[s])
            primary = s
            break
        except CaptureError as e:
            first_err = first_err or e
    if primary_open is not None:
        primary_open.set()
    if primary is None:
        raise first_err or CaptureError("no camera opened")
    rest = {s: wanted[s] for s in order if s != primary}
    if decide is not None:
        rest = decide(rest)
    threads = [threading.Thread(target=work, args=(s, p), name=f"ward-open-{s}", daemon=True) for s, p in rest.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


class PendingCapture:
    """A Capture being opened in the background. `.result()` blocks until every device is open;
    `.result_primary()` returns as soon as the first (IR) camera streams and the Capture picks the
    secondary up on a later read — so recognition starts ~2 s earlier when the light read is slow.
    A secondary that fails to open is only noted: the primary carries the attempt (fail soft)."""

    def __init__(self, devices: dict[str, str]):
        self.devices = {s: p for s, p in devices.items() if p}
        self.notes: list[str] = []
        self.primary = ""
        self._caps: dict[str, cv2.VideoCapture] = {}
        self.late: dict[str, cv2.VideoCapture] = {}
        self._error: CaptureError | None = None
        self.primary_open = threading.Event()        # the first (IR) device is streaming, or failed
        self._lock = threading.Lock()
        self._cancelled = False                      # nobody will use what opens from now on: release it
        self._thread = threading.Thread(target=self._run, name="ward-open", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            if not self.devices:
                raise CaptureError("no camera configured")
            order = sorted(self.devices, key=lambda s: s != "ir")
            decide = _light_filter(self.devices, self.notes)
            # Open the preferred (IR-first) camera. If it is busy or unopenable but another camera is
            # configured, fall back to that one as the primary instead of failing the whole attempt: a
            # profile-A machine whose IR is momentarily grabbed by another process still face-unlocks on
            # RGB (fail soft) rather than dropping straight to the password.
            first_err: CaptureError | None = None
            for i, s in enumerate(order):
                try:
                    cap = _open_one(s, self.devices[s])
                except CaptureError as e:
                    first_err = first_err or e
                    continue
                if not self._keep(self._caps, s, cap):
                    return                            # cancelled: _keep released the cap
                self.primary = s
                if i:
                    self.notes.append(f"{order[0]} camera unavailable — {s} carries this attempt")
                break
            if not self.primary:
                raise first_err or CaptureError("no camera opened")
        except CaptureError as e:
            self._error = e
            return
        finally:
            self.primary_open.set()
        rest = {s: self.devices[s] for s in order if s != self.primary}   # a failed IR is retried here as a late secondary
        if decide is not None:
            rest = decide(rest)
        for s, p in rest.items():
            if self._cancelled:
                return
            try:
                self._keep(self.late, s, _open_one(s, p))
            except CaptureError as e:
                self.notes.append(f"{e} — continuing with {self.primary.upper()} alone")

    def _keep(self, into: dict, spectrum: str, cap) -> bool:
        with self._lock:
            if self._cancelled:
                cap.release()
                return False
            into[spectrum] = cap
            return True

    def wait_primary(self, timeout: float) -> None:
        """Block until the first device streams (or failed), at most `timeout` s."""
        self.primary_open.wait(timeout)

    def result_primary(self, timeout: float | None = None) -> Capture:
        if not self.primary_open.wait(timeout):
            raise CaptureError("camera open timed out")
        if self._error is not None:
            raise self._error
        cap = Capture(self.devices, _opened=dict(self._caps))
        cap._late = self
        return cap

    def result(self, timeout: float | None = None) -> Capture:
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise CaptureError("camera open timed out")
        if self._error is not None:
            raise self._error
        cap = Capture(self.devices, _opened={**self._caps, **self.late})
        cap.notes[:0] = self.notes
        return cap

    def cancel(self, caps: bool = True) -> None:
        """Release the devices if nobody will use them — never blocks: a device the open thread is
        still opening is released by that thread as soon as it opens. caps=False keeps the
        primary (already handed to a Capture) and gives up only the secondary."""
        with self._lock:
            self._cancelled = True
            held = list(self.late.values()) + (list(self._caps.values()) if caps else [])
            self.late.clear()
            if caps:
                self._caps.clear()
        for cap in held:
            cap.release()
