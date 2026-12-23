"""Regression tests for the Starry Night preflight, run from the skill root."""
import unittest
import numpy as np
from scripts.frame_probe import maps, probe


class FrameTests(unittest.TestCase):
    def test_remap(self):
        import cv2
        y, x = np.indices((4, 6), dtype=np.float64)
        src = np.arange(24, dtype=np.uint8).reshape(4, 6)
        result = cv2.remap(src, *maps(x, y), cv2.INTER_LINEAR)
        np.testing.assert_array_equal(src, result)
        with self.assertRaises(ValueError):
            maps(x, y[:2])

    def test_timeline(self):
        calls = []
        def render(i):
            calls.append(i)
            return np.zeros((4, 6, 3), np.uint8)
        probe(render, 480, 6, 4, peaks=[360, 360])
        self.assertEqual(calls, [0, 360, 479])
        self.assertEqual(probe(render, 1, 6, 4), [0])
        with self.assertRaises(ValueError):
            probe(render, 480, 6, 4, [480])

    def test_bad_peak(self):
        def render(i):
            return np.zeros((4, 6, 3), float if i == 240 else np.uint8)
        with self.assertRaisesRegex(ValueError, 'frame 240'):
            probe(render, 480, 6, 4)
