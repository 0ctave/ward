"""EXPERIMENTAL libcamera capture backend for MIPI/IPU6 webcams (DESIGN.md §6.2).

Recent laptops (XPS 13 Plus, ThinkPad X1 of the 2023+ generation, many Meteor/Lunar
Lake machines) wire their webcam through Intel's IPU6 image-processing unit over MIPI
CSI-2.  Such a camera exposes **no plain V4L2 capture node** — the raw sensor nodes it
does expose are not usable with `cv2.VideoCapture` — so `engine/capture.py`'s V4L2 path
cannot see it at all.  The supported way to read these sensors in userspace is
**libcamera** (with its IPU6 pipeline handler), usually fed through a running
**PipeWire** session; GStreamer's `libcamerasrc` is the common plumbing.

This module provides a thin **cv2.VideoCapture-compatible adapter**, `LibcameraVideoCapture`,
so the existing `_Reader` / `Capture` machinery in `capture.py` can drive a libcamera
camera with no changes: it exposes `isOpened()`, `read()`, `release()`, `set()`, `get()`
with the same shapes `_open_one` and `brightness.Exposure` rely on, and `read()` returns a
contiguous BGR uint8 `HxWx3` ndarray exactly like OpenCV.

IMPORTANT, read before trusting this:

* It is **EXPERIMENTAL and UNVERIFIED on real hardware** — written here with no IPU6
  device and without `python3-libcamera` installed, so every libcamera-API call below is
  reasoned from the binding's documented shape, not tested.  Each such assumption is
  flagged with an ``# ASSUMPTION:`` comment.  Treat them as the list of things to confirm
  on a real machine.
* It needs the **libcamera Python bindings** (`import libcamera`) present and, in
  practice, a **running PipeWire** / an IPU6 pipeline that libcamera can open.
* `libcamera` is imported **lazily, inside functions** — never at module top level — so a
  machine without it still imports this module fine.  `available()` reports whether the
  import works.
* It **fails open**: any init/read failure raises `ward.engine.capture.CaptureError`
  (for `__init__`, matching `_open_one`'s contract) or makes `read()` return
  `(False, None)` and `isOpened()` go `False` — it must never hang or crash the auth path.
"""
from __future__ import annotations

import os
import select
import time

import cv2
import numpy as np

from .capture import CaptureError

# cv2 property ids ward actually touches (capture._open_one + brightness.Exposure).
# We store width/height/fps/fourcc so _open_one's set() calls succeed, and report
# exposure/gain as "unsupported" (-1.0) so brightness.Exposure._probe() bails out early
# and never tries OpenCV-style manual exposure on a libcamera device (it has no meaning here).
_STORED_PROPS = {
    cv2.CAP_PROP_FRAME_WIDTH,
    cv2.CAP_PROP_FRAME_HEIGHT,
    cv2.CAP_PROP_FPS,
    cv2.CAP_PROP_FOURCC,
}
_UNSUPPORTED_PROPS = {
    cv2.CAP_PROP_AUTO_EXPOSURE,
    cv2.CAP_PROP_EXPOSURE,
    cv2.CAP_PROP_GAIN,
}

# Drivers that mean "this /dev/videoN belongs to an IPU MIPI camera, not a UVC node".
# intel-ipu6 isys/psys nodes, the older ipu3, and the generic "intel-ipu" prefix.
_IPU_DRIVERS = ("ipu6", "ipu3", "intel-ipu")

# Pixel formats we know how to turn into BGR, in order of preference when asking libcamera
# for an output format.  We ask for a packed RGB/BGR layout first (cheapest to convert) and
# fall back to a YUV the sensor is more likely to offer natively.
_PREFERRED_FORMATS = ("XRGB8888", "RGB888", "BGR888", "YUYV", "YUV420", "NV12")


def available() -> bool:
    """True iff the libcamera Python module can be imported.  Never raises."""
    try:
        import libcamera  # noqa: F401  (lazy; absence is the normal case on most machines)

        return True
    except Exception:
        return False


def is_libcamera_device(path_or_id: str) -> bool:
    """Best-effort: is this a MIPI/IPU6 camera that only libcamera can open?

    Conservative by design — we return True only when we have positive evidence, so a plain
    UVC webcam is never mis-routed away from the fast V4L2 path:

    * an explicit ``libcamera:`` prefix (how cameras.py can force this backend);
    * a ``/dev/videoN`` whose kernel driver is an IPU one (ipu6/ipu3/intel-ipu) — the sensor
      is behind the ISP, so OpenCV's V4L2 open on that node will not yield frames;
    * a string that matches a libcamera camera **id** (only checked when libcamera is
      importable, so this costs nothing on machines without it).

    Anything else returns False.  Never raises.
    """
    try:
        s = str(path_or_id)
    except Exception:
        return False
    if s.startswith("libcamera:"):
        return True
    if s.startswith("/dev/video"):
        try:
            from .capture import driver_name

            drv = driver_name(s).lower()
            return any(x in drv for x in _IPU_DRIVERS)
        except Exception:
            return False
    # A bare id (e.g. "/base/soc/i2c0mux/.../ov01a10") — only trust it if libcamera agrees.
    try:
        import libcamera

        # ASSUMPTION: CameraManager.singleton() exists and .cameras lists Camera objects with
        # a .id string (both are in the documented binding surface).
        cm = libcamera.CameraManager.singleton()
        return any(getattr(c, "id", None) == s for c in getattr(cm, "cameras", []))
    except Exception:
        return False


def _first_attr(obj, *names):
    """Return the first present attribute among `names` (methods renamed across binding
    versions: generate_configuration vs generateConfiguration, etc.).  Raises AttributeError
    if none exist, naming all tried."""
    for n in names:
        if hasattr(obj, n):
            return getattr(obj, n)
    raise AttributeError(f"{type(obj).__name__} has none of {names!r}")


def _config_first(config):
    """First StreamConfiguration of a CameraConfiguration (.at(0) or indexing)."""
    at = getattr(config, "at", None)
    if callable(at):
        return at(0)
    return config[0]  # ASSUMPTION: CameraConfiguration is subscriptable if .at is absent.


def _set_pixel_format(stream_cfg, fmt_obj) -> None:
    """Assign the output pixel format, whichever attribute name the binding uses."""
    for n in ("pixel_format", "pixelFormat"):
        if hasattr(stream_cfg, n):
            setattr(stream_cfg, n, fmt_obj)
            return
    raise AttributeError("StreamConfiguration exposes no pixel_format attribute")


def _get_pixel_format_name(stream_cfg) -> str:
    for n in ("pixel_format", "pixelFormat"):
        if hasattr(stream_cfg, n):
            return str(getattr(stream_cfg, n)).upper()
    return ""


def _bgr_from_plane(buf: np.ndarray, fmt: str, w: int, h: int, stride: int) -> np.ndarray:
    """Turn one mapped plane (a flat uint8 view) into a contiguous BGR uint8 HxWx3 image.

    libcamera's format *names* describe the 32-/24-bit word, so the in-memory byte order is
    the reverse on little-endian — the well-known Picamera2 gotcha:
      * ``RGB888`` is stored **B, G, R** in memory  → already BGR, no conversion.
      * ``BGR888`` is stored **R, G, B** in memory  → convert RGB→BGR.
      * ``XRGB8888`` is stored **B, G, R, X**        → drop the 4th byte → BGR.
    YUV formats go through cv2's dedicated converters.  `stride` is the row length in bytes
    (padding beyond ``w*bpp`` is cropped off before reshaping).
    """
    fmt = fmt.upper()
    a = np.asarray(buf, dtype=np.uint8).reshape(-1)

    def rows(bpp: int) -> np.ndarray:
        row = stride if stride and stride >= w * bpp else w * bpp
        need = row * h
        if a.size < need:
            raise CaptureError(f"libcamera plane too small: {a.size} < {need} for {fmt}")
        return a[:need].reshape(h, row)[:, : w * bpp].reshape(h, w, bpp)

    if fmt in ("XRGB8888", "ARGB8888"):          # memory B,G,R,X → take B,G,R
        return np.ascontiguousarray(rows(4)[:, :, :3])
    if fmt in ("XBGR8888", "ABGR8888"):          # memory R,G,B,X → RGB → BGR
        return cv2.cvtColor(np.ascontiguousarray(rows(4)[:, :, :3]), cv2.COLOR_RGB2BGR)
    if fmt in ("BGRX8888", "BGRA8888", "RGBX8888", "RGBA8888"):
        # ASSUMPTION: leading 3 bytes are the colour; unverified ordering, treated as BGR.
        return np.ascontiguousarray(rows(4)[:, :, :3])
    if fmt == "RGB888":                          # memory B,G,R → already BGR
        return np.ascontiguousarray(rows(3))
    if fmt == "BGR888":                          # memory R,G,B → RGB → BGR
        return cv2.cvtColor(rows(3), cv2.COLOR_RGB2BGR)
    if fmt in ("YUYV", "YUYV8888"):
        return cv2.cvtColor(rows(2), cv2.COLOR_YUV2BGR_YUYV)
    if fmt == "UYVY":
        return cv2.cvtColor(rows(2), cv2.COLOR_YUV2BGR_UYVY)
    if fmt == "YVYU":
        return cv2.cvtColor(rows(2), cv2.COLOR_YUV2BGR_YVYU)
    if fmt in ("NV12",):
        return cv2.cvtColor(a[: w * h * 3 // 2].reshape(h * 3 // 2, w), cv2.COLOR_YUV2BGR_NV12)
    if fmt in ("NV21",):
        return cv2.cvtColor(a[: w * h * 3 // 2].reshape(h * 3 // 2, w), cv2.COLOR_YUV2BGR_NV21)
    if fmt in ("YUV420", "I420"):
        return cv2.cvtColor(a[: w * h * 3 // 2].reshape(h * 3 // 2, w), cv2.COLOR_YUV2BGR_I420)
    if fmt in ("YVU420", "YV12"):
        return cv2.cvtColor(a[: w * h * 3 // 2].reshape(h * 3 // 2, w), cv2.COLOR_YUV2BGR_YV12)
    # Unknown format: best-effort greyscale so the auth path still gets *a* frame (fail soft).
    g = a[: w * h].reshape(h, w)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


class LibcameraVideoCapture:
    """A cv2.VideoCapture work-alike backed by libcamera.

    Construction acquires + configures + starts the camera and queues every buffer; `read()`
    waits (bounded) for a completed Request, converts its buffer to BGR, recycles the Request
    and returns the newest frame.  On any construction failure it cleans up and raises
    `CaptureError` — matching `_open_one`, whose caller treats that as "camera unavailable"
    and falls through to the password (fail open).
    """

    def __init__(self, camera_id, *, width: int = 640, height: int = 360):
        self._opened = False
        self._props = {
            cv2.CAP_PROP_FRAME_WIDTH: float(width),
            cv2.CAP_PROP_FRAME_HEIGHT: float(height),
        }
        self._cam = None
        self._cm = None
        self._allocator = None
        self._stream = None
        self._requests: list = []
        self._mapped: list = []           # entered MappedFrameBuffer objects, unmapped on release()
        self._arrays: dict[int, np.ndarray] = {}  # id(buffer) -> flat uint8 view
        self._event_fd = None
        self._w, self._h = int(width), int(height)
        self._stride = 0
        self._fmt = ""
        self._acquired = False
        self._started = False
        try:
            self._open(str(camera_id))
            self._opened = True
        except CaptureError:
            self._teardown()
            raise
        except Exception as e:                        # any libcamera-side error → fail open
            self._teardown()
            raise CaptureError(f"libcamera open failed: {e}") from e

    # ---- construction helpers -------------------------------------------------------

    def _open(self, camera_id: str) -> None:
        try:
            import libcamera
        except Exception as e:
            raise CaptureError(f"libcamera not available: {e}") from e
        self._lc = libcamera

        # ASSUMPTION: CameraManager is a process singleton via .singleton(); older bindings
        # construct CameraManager() and call .start() — we support both.
        cm = self._acquire_manager(libcamera)
        self._cm = cm

        cam = self._select_camera(cm, camera_id)
        if cam is None:
            raise CaptureError(f"libcamera: no camera matching {camera_id!r}")
        self._cam = cam

        # ASSUMPTION: Camera.acquire() returns 0 on success (negative errno otherwise) or raises.
        if _first_attr(cam, "acquire")():
            raise CaptureError("libcamera: camera.acquire() failed")
        self._acquired = True

        stream_cfg = self._configure(libcamera, cam)
        self._allocate_and_queue(libcamera, cam, stream_cfg)

        # ASSUMPTION: Camera.start(controls=None) begins streaming; 0/None on success.
        if _first_attr(cam, "start")():
            raise CaptureError("libcamera: camera.start() failed")
        self._started = True
        self._queue_all()

        # ASSUMPTION: CameraManager exposes an eventfd (event_fd/efd) that becomes readable when
        # a Request completes, plus get_ready_requests() to drain them.  If neither fd name is
        # present read() falls back to polling get_ready_requests() with a short sleep.
        self._event_fd = getattr(cm, "event_fd", None)
        if self._event_fd is None:
            self._event_fd = getattr(cm, "efd", None)

    def _acquire_manager(self, libcamera):
        singleton = getattr(libcamera.CameraManager, "singleton", None)
        if callable(singleton):
            return singleton()
        cm = libcamera.CameraManager()
        start = getattr(cm, "start", None)
        if callable(start):
            start()
        return cm

    def _select_camera(self, cm, camera_id: str):
        cid = camera_id[len("libcamera:"):] if camera_id.startswith("libcamera:") else camera_id
        get = getattr(cm, "get", None)
        if cid and callable(get):
            cam = get(cid)
            if cam is not None:
                return cam
        cams = list(getattr(cm, "cameras", []))
        for c in cams:                                 # exact id match
            if getattr(c, "id", None) == cid:
                return c
        if cid.isdigit():                              # numeric index into the camera list
            i = int(cid)
            if 0 <= i < len(cams):
                return cams[i]
        if not cid and cams:                           # empty id → first camera
            return cams[0]
        return None

    def _configure(self, libcamera, cam):
        # ASSUMPTION: generate_configuration([StreamRole.Viewfinder]) returns a
        # CameraConfiguration; Viewfinder is the right role for a steady preview stream.
        gen = _first_attr(cam, "generate_configuration", "generateConfiguration")
        config = gen([libcamera.StreamRole.Viewfinder])
        if config is None:
            raise CaptureError("libcamera: generate_configuration returned None")
        stream_cfg = _config_first(config)

        # Request our size and the first colour format libcamera advertises from our list.
        try:
            stream_cfg.size = libcamera.Size(self._w, self._h)
        except Exception:
            pass  # ASSUMPTION: Size(w,h) exists; if not, keep the driver default size.
        fmt_obj = self._pick_format(libcamera)
        if fmt_obj is not None:
            _set_pixel_format(stream_cfg, fmt_obj)
        for n in ("buffer_count", "bufferCount"):      # a few buffers so the pipeline stays fed
            if hasattr(stream_cfg, n):
                setattr(stream_cfg, n, 4)
                break

        # ASSUMPTION: validate() may adjust fields; it returns an enum whose name contains
        # "Invalid" only when the config is unusable (Valid / Adjusted are fine).
        validate = getattr(config, "validate", None)
        if callable(validate):
            status = validate()
            if "invalid" in str(status).lower():
                raise CaptureError(f"libcamera: configuration invalid ({status})")
            stream_cfg = _config_first(config)         # re-read: validate() may have swapped it

        if _first_attr(cam, "configure")(config):
            raise CaptureError("libcamera: camera.configure() failed")

        self._stream = _first_attr(stream_cfg, "stream")
        self._fmt = _get_pixel_format_name(stream_cfg)
        self._stride = int(getattr(stream_cfg, "stride", 0) or 0)
        size = getattr(stream_cfg, "size", None)
        if size is not None:                           # trust the size libcamera actually set
            self._w = int(getattr(size, "width", self._w))
            self._h = int(getattr(size, "height", self._h))
        self._props[cv2.CAP_PROP_FRAME_WIDTH] = float(self._w)
        self._props[cv2.CAP_PROP_FRAME_HEIGHT] = float(self._h)
        return stream_cfg

    def _pick_format(self, libcamera):
        formats = getattr(libcamera, "formats", None)
        if formats is None:
            return None
        for name in _PREFERRED_FORMATS:
            fmt = getattr(formats, name, None)
            if fmt is not None:
                return fmt
        return None

    def _allocate_and_queue(self, libcamera, cam, stream_cfg) -> None:
        # ASSUMPTION: FrameBufferAllocator(camera).allocate(stream) >= 0 and .buffers(stream)
        # lists the FrameBuffers; the allocator must outlive the stream, so we keep a ref.
        allocator = libcamera.FrameBufferAllocator(cam)
        if _first_attr(allocator, "allocate")(self._stream) < 0:
            raise CaptureError("libcamera: buffer allocation failed")
        self._allocator = allocator
        buffers = list(_first_attr(allocator, "buffers")(self._stream))
        if not buffers:
            raise CaptureError("libcamera: allocator returned no buffers")

        # Map every buffer once and cache a flat uint8 view keyed by the buffer's identity, so
        # read() just looks it up.  ASSUMPTION: libcamera.utils.MappedFrameBuffer(buffer) is a
        # context manager exposing .planes as a list of memoryviews (one per plane).
        mfb_cls = self._mapped_frame_buffer_cls(libcamera)
        for buf in buffers:
            arr = self._map_buffer(mfb_cls, buf)
            self._arrays[id(buf)] = arr
            req = _first_attr(cam, "create_request", "createRequest")()
            if req is None:
                raise CaptureError("libcamera: create_request returned None")
            # ASSUMPTION: Request.add_buffer(stream, buffer) returns 0 on success.
            if _first_attr(req, "add_buffer", "addBuffer")(self._stream, buf):
                raise CaptureError("libcamera: request.add_buffer() failed")
            self._requests.append(req)

    def _mapped_frame_buffer_cls(self, libcamera):
        utils = getattr(libcamera, "utils", None)
        mfb = getattr(utils, "MappedFrameBuffer", None) if utils is not None else None
        if mfb is None:
            raise CaptureError("libcamera.utils.MappedFrameBuffer is unavailable")
        return mfb

    def _map_buffer(self, mfb_cls, buf) -> np.ndarray:
        mapped = mfb_cls(buf)
        # Enter the context now and keep it open for the capture's lifetime (unmapped in
        # release()); the mapped memory stays valid as long as the fds do.
        enter = getattr(mapped, "__enter__", None)
        obj = enter() if callable(enter) else mapped
        self._mapped.append(mapped if callable(getattr(mapped, "__exit__", None)) else None)
        planes = list(getattr(obj, "planes"))
        if not planes:
            raise CaptureError("libcamera: mapped buffer has no planes")
        return np.frombuffer(planes[0], dtype=np.uint8)

    def _queue_all(self) -> None:
        q = _first_attr(self._cam, "queue_request", "queueRequest")
        for req in self._requests:
            q(req)

    # ---- the cv2.VideoCapture surface -----------------------------------------------

    def isOpened(self) -> bool:
        return bool(self._opened and self._cam is not None)

    def read(self):
        """(ok, BGR image) like cv2.  A transient (no frame within the poll window, a bad
        buffer) returns (False, None); the _Reader thread just retries, so the auth loop never
        blocks.  Never raises."""
        if not self.isOpened():
            return False, None
        try:
            reqs = self._wait_requests(timeout=0.2)
        except Exception:
            return False, None
        if not reqs:
            return False, None
        img = None
        q = _first_attr(self._cam, "queue_request", "queueRequest")
        for req in reqs:
            try:
                buf = self._request_buffer(req)
                if buf is not None:
                    img = self._convert(buf)           # keep the newest convertible frame
            except Exception:
                img = img  # a bad frame is skipped, not fatal
            finally:
                try:                                   # recycle so the pipeline keeps flowing
                    reuse = getattr(req, "reuse", None)
                    if callable(reuse):
                        reuse()
                    q(req)
                except Exception:
                    pass
        if img is None:
            return False, None
        return True, img

    def _wait_requests(self, timeout: float):
        """Wait (bounded) for completed Requests and return them."""
        if self._event_fd is not None:
            r, _, _ = select.select([self._event_fd], [], [], timeout)
            if not r:
                return []
            try:
                os.read(self._event_fd, 8)             # drain the eventfd counter
            except OSError:
                pass
        else:
            time.sleep(min(timeout, 0.02))             # no fd to wait on: poll politely
        grr = getattr(self._cm, "get_ready_requests", None)
        if not callable(grr):
            return []
        return list(grr())

    def _request_buffer(self, req):
        # ASSUMPTION: Request.buffers is a dict {Stream: FrameBuffer}.
        bufs = getattr(req, "buffers", None)
        if bufs is None:
            return None
        if hasattr(bufs, "get"):
            return bufs.get(self._stream)
        for s, b in dict(bufs).items():
            if s == self._stream:
                return b
        return None

    def _convert(self, buf) -> np.ndarray:
        arr = self._arrays.get(id(buf))
        if arr is None:                                # unmapped buffer (shouldn't happen) — skip
            raise CaptureError("libcamera: completed buffer was never mapped")
        return _bgr_from_plane(arr, self._fmt, self._w, self._h, self._stride)

    def set(self, prop_id, value) -> bool:
        """Store the props _open_one sets (width/height/fps/fourcc); report everything else as
        unsettable.  Returns bool like cv2."""
        if prop_id in _STORED_PROPS:
            self._props[prop_id] = float(value)
            return True
        return False

    def get(self, prop_id) -> float:
        """Report stored props; -1.0 for exposure/gain so brightness.Exposure stays disabled."""
        if prop_id in _UNSUPPORTED_PROPS:
            return -1.0
        return float(self._props.get(prop_id, -1.0))

    def release(self) -> None:
        self._opened = False
        self._teardown()

    def _teardown(self) -> None:
        cam = self._cam
        if cam is not None and self._started:
            try:
                _first_attr(cam, "stop")()
            except Exception:
                pass
        self._started = False
        for mapped in self._mapped:                    # unmap buffers
            if mapped is None:
                continue
            try:
                mapped.__exit__(None, None, None)
            except Exception:
                pass
        self._mapped.clear()
        self._arrays.clear()
        self._requests.clear()
        self._allocator = None                         # frees the buffers
        self._stream = None
        if cam is not None and self._acquired:
            try:
                _first_attr(cam, "release")()
            except Exception:
                pass
        self._acquired = False
        self._cam = None

    def __del__(self):
        try:
            self.release()
        except Exception:
            pass
