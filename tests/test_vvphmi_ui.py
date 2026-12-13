"""Local synthetic recordings only, no application or equipment connections."""

from concurrent.futures import CancelledError
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation import vvphmi, vvphmi_ui


class VisualImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.source = Path(work.name) / "secret.csv"
        self.dest = Path(work.name) / "new.csv"
        self.source.write_text(
            "时间,私有（V）,无关（A）,私有（V）\n"
            "2025-03-04 00:00:00.123,1.2,不展示,3.25\n"
            "2025-03-04 00:00:00.125,2.7,0,3.5\n", encoding="utf-8-sig")

    def dialog(self):
        self.window = vvphmi_ui.ImportDialog()
        self.addCleanup(self.dispose)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.source), "")):
            self.window.choose.click()
        self.wait()
        return self.window

    def dispose(self):
        self.window.shutdown()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(self.window, QEvent.DeferredDelete)

    def wait(self):
        deadline = time.monotonic() + 4
        while self.window.future and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertIsNone(self.window.future)

    def test_masked_preview_and_handoff(self):
        with patch.object(vvphmi_ui, "inspect_columns", wraps=vvphmi.inspect_columns) as read:
            window = self.dialog()
        read.assert_called_once()
        self.assertEqual(window.preview.columns, (2, 4))
        self.assertEqual(window.table.item(1, 1).text(), "3.25")
        for secret in ("私有", "secret", "2025", "不展示"):
            self.assertNotIn(secret, str(window.preview))
            self.assertNotIn(secret, window.status.text())
        self.assertFalse(window.run.isEnabled())
        window.drive.setCurrentIndex(1)
        window.measured.setCurrentIndex(1)
        self.assertFalse(window.run.isEnabled())
        window.measured.setCurrentIndex(0)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.dest), "")), \
                patch.object(QMessageBox, "question", side_effect=[QMessageBox.No, QMessageBox.Yes]):
            window.run.click()
            self.assertFalse(self.dest.exists())
            window.run.click()
            self.wait()
        self.assertEqual(window.analysis_path, self.dest)
        self.assertEqual(self.dest.read_text("utf-8").splitlines()[1], "0.000,3.25,1.2")

    def test_save_without_analysis_and_no_replace(self):
        window = self.dialog()
        window.drive.setCurrentIndex(0)
        window.measured.setCurrentIndex(1)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.dest), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            window.save.click()
            self.wait()
            self.assertIsNone(window.analysis_path)
            self.dest.write_bytes(b"keep")
            window.run.click()
            self.wait()
        self.assertIn("已存在", window.status.text())
        self.assertNotIn(str(self.dest), window.status.text())
        self.assertEqual(self.dest.read_bytes(), b"keep")

    def test_source_changed_and_size_limit(self):
        preview = vvphmi.inspect_columns(self.source)
        with self.source.open("a", encoding="utf-8") as f:
            f.write("invalid")
        with self.assertRaisesRegex(vvphmi.ConversionError, "源文件已变化"):
            vvphmi.convert(self.source, self.dest, 2, 4, preview=preview)
        with patch.object(vvphmi, "MAX_BYTES", 1):
            with self.assertRaises(vvphmi.ConversionError):
                vvphmi.inspect_columns(self.source)
            with self.assertRaises(vvphmi.ConversionError):
                vvphmi.convert(self.source, self.dest, 2, 4)
        self.assertFalse(self.dest.exists())

    def test_cancel_during_write_removes_only_new_file(self):
        event = Event()
        with patch.object(event, "is_set", side_effect=self.dest.exists):
            with self.assertRaises(CancelledError):
                vvphmi.convert(self.source, self.dest, 2, 4, cancel=event)
        self.assertFalse(self.dest.exists())
        self.assertTrue(self.source.exists())

    def test_close_during_conversion(self):
        def slow(*args, cancel, **kwargs):
            cancel.wait(2)
            raise CancelledError()

        window = self.dialog()
        window.drive.setCurrentIndex(0)
        window.measured.setCurrentIndex(1)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.dest), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
                patch.object(vvphmi_ui, "convert", side_effect=slow):
            window.run.click()
            window.reject()
            self.wait()
        self.assertTrue(window.cancel.is_set())
        self.assertIsNone(window.analysis_path)
        self.assertFalse(self.dest.exists())
