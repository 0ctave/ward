"""dlib's maths must run on one OpenMP thread, on whichever thread an attempt is answered."""
import threading
import unittest
from unittest import mock

import numpy as np

from ward import hw
from ward.engine import detect


class OneThread(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(hw, "_omp", None), mock.patch.object(hw, "_here", threading.local())):
            p.start(); self.addCleanup(p.stop)

    def test_every_thread_sets_it_once(self):
        fn = mock.Mock(); hw._omp = [fn]
        hw.one_omp_thread(); hw.one_omp_thread()
        self.assertEqual(fn.call_args_list, [mock.call(1)])
        t = threading.Thread(target=hw.one_omp_thread); t.start(); t.join()
        self.assertEqual(fn.call_count, 2)                     # OpenMP keeps the number per thread

    def test_never_raises(self):
        with mock.patch("builtins.open", side_effect=OSError):
            self.assertFalse(hw.one_omp_thread())
        hw._omp = None; hw._here = threading.local()
        with mock.patch("builtins.open", mock.mock_open(read_data="7f00 r-xp 0 0 0 /x/libgomp.so.1\n")), \
             mock.patch.object(hw.ctypes, "CDLL", side_effect=OSError):
            self.assertFalse(hw.one_omp_thread())

    def test_the_dlib_recogniser_asks_for_it(self):
        m = detect.Models("yunet", 320)
        m._rec = mock.Mock(); m._rec.compute_face_descriptor.return_value = np.ones(128)
        with mock.patch.object(detect.Models, "landmarks5", lambda *a: None), mock.patch.object(hw, "one_omp_thread") as one:
            m.embed(np.zeros((9, 9, 3), np.uint8), detect.Box(0, 0, 9, 9))
        one.assert_called_once()


if __name__ == "__main__":
    unittest.main()
