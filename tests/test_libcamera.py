"""Mocked tests for the EXPERIMENTAL libcamera capture backend.

No hardware and no python3-libcamera are needed: we inject a FAKE `libcamera` module into
sys.modules that models the minimal Camera / CameraManager / Request / FrameBuffer surface
`ward.engine.libcamera_capture` drives.  These tests pin the adapter's cv2-compatible
contract and its fail-open behaviour; they cannot validate the real libcamera API (the
`# ASSUMPTION:` comments in the module list what still needs a real IPU6 machine).
"""
import os
import sys
import unittest
from contextlib import contextmanager

import cv2
import numpy as np

from ward.engine import libcamera_capture as lcc
from ward.engine.capture import CaptureError


# --------------------------------------------------------------------------- fake libcamera

class _Fmt:
    def __init__(self, name):
        self.name = name

    def __str__(self):
        return self.name


class _Formats:
    RGB888 = _Fmt("RGB888")
    BGR888 = _Fmt("BGR888")
    XRGB8888 = _Fmt("XRGB8888")
    YUYV = _Fmt("YUYV")


class _Size:
    def __init__(self, w, h):
        self.width, self.height = w, h


class _StreamRole:
    Viewfinder = "viewfinder"


class _Stream:
    pass


class _MappedFrameBuffer:
    """Context manager exposing .planes as a list of memoryviews, like the real helper."""

    def __init__(self, buffer):
        self._buffer = buffer

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def planes(self):
        return [memoryview(self._buffer.data)]


class _FakeBuffer:
    def __init__(self, data):
        self.data = data


class _Allocator:
    def __init__(self, camera):
        self._camera = camera

    def allocate(self, stream):
        return len(self._camera._buffers)

    def buffers(self, stream):
        return list(self._camera._buffers)


class _Request:
    def __init__(self):
        self.buffers = {}
        self.reused = 0

    def add_buffer(self, stream, buffer):
        self.buffers[stream] = buffer
        return 0

    def reuse(self):
        self.reused += 1


class _StreamConfig:
    def __init__(self, stream, want_fmt, w, h):
        self.stream = stream
        self.pixel_format = _Formats.RGB888
        self._want_fmt = want_fmt
        self.size = _Size(w, h)
        self.stride = 0
        self.buffer_count = 0


class _Config:
    def __init__(self, stream_cfg):
        self._cfg = stream_cfg

    def at(self, i):
        return self._cfg

    def validate(self):
        # libcamera may override the requested format with what the sensor supports:
        # force the format this fake was built for, so the matching convert branch runs.
        self._cfg.pixel_format = self._cfg._want_fmt
        return "Valid"


class _Camera:
    def __init__(self, cam_id, manager, fmt, w, h, buffers):
        self.id = cam_id
        self._manager = manager
        self._fmt = fmt
        self._w, self._h = w, h
        self._buffers = buffers
        self._stream = _Stream()

    def acquire(self):
        return 0

    def release(self):
        return 0

    def generate_configuration(self, roles):
        return _Config(_StreamConfig(self._stream, self._fmt, self._w, self._h))

    def configure(self, config):
        return 0

    def create_request(self):
        return _Request()

    def queue_request(self, req):
        self._manager._enqueue(req)

    def start(self):
        return 0

    def stop(self):
        return 0


class _Manager:
    def __init__(self, cameras):
        self.cameras = cameras
        self._ready = []
        self.event_fd, self._wfd = os.pipe()

    def get(self, cid):
        for c in self.cameras:
            if c.id == cid:
                return c
        return None

    def _enqueue(self, req):
        self._ready.append(req)
        os.write(self._wfd, b"\x01")

    def get_ready_requests(self):
        out, self._ready = self._ready, []
        return out

    def close(self):
        for fd in (self.event_fd, self._wfd):
            try:
                os.close(fd)
            except OSError:
                pass


def _make_fake(fmt="RGB888", w=4, h=2, data=None, cam_id="cam0"):
    """Build a fake `libcamera` module serving one camera with `data` as every frame."""
    if data is None:
        data = bytes(range(w * h * 3))
    buffers = [_FakeBuffer(data) for _ in range(3)]
    manager = _Manager([])
    cam = _Camera(cam_id, manager, getattr(_Formats, fmt), w, h, buffers)
    manager.cameras.append(cam)

    import types
    mod = types.ModuleType("libcamera")
    mod.CameraManager = type("CameraManager", (), {"singleton": staticmethod(lambda: manager)})
    mod.StreamRole = _StreamRole
    mod.Size = _Size
    mod.formats = _Formats
    mod.FrameBufferAllocator = _Allocator
    utils = types.ModuleType("libcamera.utils")
    utils.MappedFrameBuffer = _MappedFrameBuffer
    mod.utils = utils
    mod._manager = manager                 # so the test can close the pipe fds
    return mod


@contextmanager
def _inject(mod):
    saved = sys.modules.get("libcamera")
    saved_utils = sys.modules.get("libcamera.utils")
    sys.modules["libcamera"] = mod
    sys.modules["libcamera.utils"] = mod.utils
    try:
        yield mod
    finally:
        getattr(mod, "_manager").close()
        for k, v in (("libcamera", saved), ("libcamera.utils", saved_utils)):
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


@contextmanager
def _absent():
    """Guarantee libcamera cannot be imported (it is not installed in the test env, but be
    explicit so the test is independent of the machine)."""
    saved = sys.modules.get("libcamera")
    sys.modules["libcamera"] = None        # None in sys.modules makes `import` raise ImportError
    try:
        yield
    finally:
        if saved is None:
            sys.modules.pop("libcamera", None)
        else:
            sys.modules["libcamera"] = saved


# --------------------------------------------------------------------------- tests

class TestAvailable(unittest.TestCase):
    def test_false_when_absent(self):
        with _absent():
            self.assertFalse(lcc.available())

    def test_true_when_present(self):
        with _inject(_make_fake()):
            self.assertTrue(lcc.available())


class TestIsLibcameraDevice(unittest.TestCase):
    def test_explicit_prefix(self):
        self.assertTrue(lcc.is_libcamera_device("libcamera:cam0"))

    def test_plain_string_is_not(self):
        with _absent():
            self.assertFalse(lcc.is_libcamera_device("not-a-camera"))

    def test_matches_known_id(self):
        with _inject(_make_fake(cam_id="/base/soc/ov01a10")):
            self.assertTrue(lcc.is_libcamera_device("/base/soc/ov01a10"))
            self.assertFalse(lcc.is_libcamera_device("/base/soc/nope"))

    def test_never_raises(self):
        # a surprising input must come back as a bool, not an exception
        self.assertIsInstance(lcc.is_libcamera_device(12345), bool)


class TestFailOpen(unittest.TestCase):
    def test_absence_raises_captureerror_not_importerror(self):
        with _absent():
            with self.assertRaises(CaptureError):
                lcc.LibcameraVideoCapture("cam0", width=4, height=2)

    def test_no_matching_camera_raises(self):
        with _inject(_make_fake(cam_id="cam0")):
            with self.assertRaises(CaptureError):
                lcc.LibcameraVideoCapture("does-not-exist", width=4, height=2)


class TestReadRGB(unittest.TestCase):
    def test_read_returns_bgr_uint8_of_configured_size(self):
        w, h = 4, 2
        # RGB888 is stored B,G,R in memory → the adapter must pass it through as BGR.
        data = bytes([10, 20, 30] * (w * h))          # every pixel: B=10 G=20 R=30
        with _inject(_make_fake(fmt="RGB888", w=w, h=h, data=data)) as mod:
            cap = lcc.LibcameraVideoCapture("cam0", width=w, height=h)
            self.assertTrue(cap.isOpened())
            ok, img = cap.read()
            self.assertTrue(ok)
            self.assertEqual(img.shape, (h, w, 3))
            self.assertEqual(img.dtype, np.uint8)
            self.assertTrue(img.flags["C_CONTIGUOUS"])
            np.testing.assert_array_equal(img[0, 0], [10, 20, 30])   # B,G,R preserved
            cap.release()
            self.assertFalse(cap.isOpened())


class TestFormatConversion(unittest.TestCase):
    def test_yuyv_converts_to_bgr(self):
        w, h = 4, 2
        data = bytes([128] * (w * h * 2))             # neutral YUYV: 2 bytes/pixel
        with _inject(_make_fake(fmt="YUYV", w=w, h=h, data=data)):
            cap = lcc.LibcameraVideoCapture("cam0", width=w, height=h)
            ok, img = cap.read()
            self.assertTrue(ok)
            self.assertEqual(img.shape, (h, w, 3))     # YUV → 3-channel BGR
            self.assertEqual(img.dtype, np.uint8)
            cap.release()

    def test_bgr_from_plane_rgb888_passthrough(self):
        # unit-level: RGB888 memory order is B,G,R → identity to BGR
        w, h = 2, 1
        data = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.uint8).reshape(-1)
        out = lcc._bgr_from_plane(data, "RGB888", w, h, 0)
        np.testing.assert_array_equal(out, [[[1, 2, 3], [4, 5, 6]]])

    def test_bgr_from_plane_bgr888_swaps(self):
        # BGR888 memory order is R,G,B → must swap to BGR
        out = lcc._bgr_from_plane(np.array([10, 20, 30], dtype=np.uint8), "BGR888", 1, 1, 0)
        np.testing.assert_array_equal(out, [[[30, 20, 10]]])

    def test_bgr_from_plane_xrgb8888_drops_alpha(self):
        # XRGB8888 memory order is B,G,R,X → take first three bytes
        out = lcc._bgr_from_plane(np.array([7, 8, 9, 255], dtype=np.uint8), "XRGB8888", 1, 1, 0)
        np.testing.assert_array_equal(out, [[[7, 8, 9]]])

    def test_bgr_from_plane_honours_stride(self):
        # 1px wide, 2 rows, stride 4 (one padding byte per row)
        data = np.array([1, 2, 3, 99, 4, 5, 6, 99], dtype=np.uint8)
        out = lcc._bgr_from_plane(data, "RGB888", 1, 2, 4)
        np.testing.assert_array_equal(out, [[[1, 2, 3]], [[4, 5, 6]]])


class TestPropSurface(unittest.TestCase):
    def test_stored_and_unsupported_props(self):
        with _inject(_make_fake(w=4, h=2)):
            cap = lcc.LibcameraVideoCapture("cam0", width=4, height=2)
            self.assertTrue(cap.set(cv2.CAP_PROP_FPS, 30))
            self.assertEqual(cap.get(cv2.CAP_PROP_FPS), 30.0)
            self.assertEqual(cap.get(cv2.CAP_PROP_FRAME_WIDTH), 4.0)
            # exposure/gain report unsupported so brightness.Exposure stays disabled
            self.assertEqual(cap.get(cv2.CAP_PROP_EXPOSURE), -1.0)
            self.assertEqual(cap.get(cv2.CAP_PROP_GAIN), -1.0)
            self.assertFalse(cap.set(cv2.CAP_PROP_EXPOSURE, 100))
            cap.release()


if __name__ == "__main__":
    unittest.main()
