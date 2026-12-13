"""Exercise the shared Qt plot using raw timestamps rather than synthetic row numbers."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "simulation"
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from vvpulse_simulation.waveform import Plot
    from vvpulse_simulation.model import Reading
    from vvpulse_simulation.preview import Preview as RC


class WaveformTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.plot = Plot()
        self.addCleanup(self.plot.deleteLater)
        self.plot.resize(800, 240)
        self.epoch = 1_700_000_000_000_000_000
        self.times = tuple(self.epoch + t for t in (0, 1, 2, 7, 1000, 1001, 2000))
        self.data = [("voltage", [0, 10, -5, 20, 4, 5, 6])]
        self.plot.bind("v", self.times, self.data, "V")
        self.plot.show()
        self.app.processEvents()

    def test_zoom_single_nanosecond_gap_hold_and_cache(self):
        p = self.plot
        left = p.area().left()
        p.zoom(left, 1e-8)
        self.assertEqual(p.time_window, (self.epoch, self.epoch + 1))
        self.assertEqual(p.curves(400)[:2], (0, 10))
        p.set_window(self.epoch + 5, 1)
        lo, hi, _ = p.curves(400)
        self.assertAlmostEqual(lo, 10)
        self.assertAlmostEqual(hi, 15)
        p.set_window(self.epoch + 99999, 1)
        self.assertEqual(p.time_window, (self.times[-1] - 1, self.times[-1]))
        p.set_window(self.epoch, 2)
        p.locate(1)
        original = p.curves(400)
        p.bind("i", self.times, [("current", [0, 1, 2, 3, 4, 5, 6])], "A", held=0)
        self.assertEqual(p.selected, 1)
        self.assertEqual(p.time_window, (self.epoch, self.epoch + 2))
        self.assertEqual(p.curves(400)[:2], (0, 2))
        p.bind("v", self.times, self.data, "V")
        self.assertIs(p.curves(400), original)
        for size in range(400, 425):
            p.curves(size)
        self.assertLessEqual(len(p.cache), 8)

    def test_mouse_cursors_pan_and_reset(self):
        p = self.plot
        p.set_window(self.epoch, 2)
        area = p.area()
        mid = area.center().toPoint()
        QTest.mouseClick(p, Qt.LeftButton, Qt.NoModifier, mid)
        QTest.mouseClick(p, Qt.RightButton, Qt.NoModifier, QPoint(int(area.right()), mid.y()))
        self.assertEqual((p.selected, p.second), (1, 2))
        self.assertIn("1e-09 s", p.readout())
        self.assertIn("-15 V", p.readout())
        p.resize(p.minimumSize())
        self.assertIn("Δt  1e-09 s", p.readout(compact=True))
        self.assertIn("Δ值  -15 V", p.readout(compact=True))
        self.assertLess(len(p.readout(compact=True)), len(p.readout()))
        self.assertFalse(p.grab().isNull())
        p.resize(800, 240)
        p.set_window(self.epoch, 1000)
        QTest.mousePress(p, Qt.LeftButton, Qt.NoModifier, mid)
        QTest.mouseMove(p, mid - QPoint(100, 0))
        QTest.mouseRelease(p, Qt.LeftButton, Qt.NoModifier, mid - QPoint(100, 0))
        self.assertGreater(p.time_window[0], self.epoch)
        QTest.mouseDClick(p, Qt.LeftButton, Qt.NoModifier, mid)
        self.assertEqual(p.time_window, (self.times[0], self.times[-1]))
        self.assertIsNone(p.second)

    def test_rc_large_record_is_visible_and_selection_uses_original_samples(self):
        rows = [Reading(i, float(i == 3201)) for i in range(6500)]
        dialog = RC(None, Path("test.csv"), rows)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.plot.isHidden())
        self.assertEqual(dialog.plot.curves(100)[:2], (0.0, 1.0))
        dialog.plot.picked.emit(3201)
        self.assertEqual(dialog.selected_index(), 3201)
        self.assertEqual(dialog.plot.selected, 3201)
