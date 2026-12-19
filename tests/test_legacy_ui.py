"""Offscreen import flow with temp-only data and no access to real projects."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from vvpulse.core import Project, Runtime
from vvpulse.legacy import read_legacy
from vvpulse.legacy_ui import LegacyPreview
from vvpulse.studio import MainWindow


class LegacyUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.source = Path(root.name) / "project.json"
        self.source.write_text(json.dumps({
            "version": 1, "name": "PRIVATE", "notes": "hidden",
            "devices": [{"name": "Demo", "points": [{"name": "sample", "unit": "V"}]}],
        }), encoding="utf-8")
        self.ask = self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.Yes))
        self.choose = self.enterContext(patch.object(QFileDialog, "getOpenFileName",
                                                      return_value=(str(self.source), "")))
        self.backup = self.enterContext(patch.object(QFileDialog, "getSaveFileName", return_value=("", "")))
        self.window = MainWindow(Runtime(Project("prior", (), (), ())), providers=())
        self.window._warning = Mock()
        self.addCleanup(self.window.deleteLater)

    def test_preview_toggles_and_small_desktop(self):
        dialog = LegacyPreview(self.window, read_legacy(self.source))
        dialog.resize(620, 430)
        dialog.show()
        self.app.processEvents()
        self.assertLessEqual(dialog.width(), 620)
        self.assertLessEqual(dialog.height(), 430)
        self.assertFalse(dialog.backup.isChecked())
        self.assertNotIn("PRIVATE", dialog.preview.toPlainText())
        dialog.keep_names.setChecked(True)
        dialog.keep_units.setChecked(False)
        self.assertIn("PRIVATE", dialog.preview.toPlainText())
        self.assertIn("已取消保留单位", dialog.preview.toPlainText())
        self.assertNotIn("hidden", dialog.preview.toPlainText())
        self.assertEqual(dialog.migration.project.signals[0].unit, "")
        dialog.close()

    def test_cancel_then_import_with_independent_backup(self):
        previous = self.window.runtime
        original = self.source.read_bytes()
        QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
        self.assertFalse(self.window.files.import_legacy())
        self.assertIs(self.window.runtime, previous)
        self.backup.assert_not_called()

        def submit():
            dialog = self.app.activeModalWidget()
            dialog.backup.setChecked(True)
            dialog.submit.click()

        backup = self.source.with_name("copy.json")
        self.backup.return_value = str(backup), ""
        QTimer.singleShot(0, submit)
        self.assertTrue(self.window.files.import_legacy())
        self.assertTrue(self.window.files.dirty)
        self.assertIsNone(self.window.files.path)
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(self.window.runtime.mode, "offline")
        self.assertFalse(self.window.runtime.snapshot())
        self.assertNotIn("PRIVATE", str(self.window.runtime.project))
        self.assertNotIn("hidden", str(self.window.runtime.project))
        self.window._warning.assert_not_called()
        self.ask.return_value = QMessageBox.Discard
        self.assertTrue(self.window.close())

    def test_stale_preview_is_rejected_when_permission_tightens(self):
        def submit():
            self.window.access.tighten("offline")
            self.app.activeModalWidget().accept()

        previous = self.window.runtime
        QTimer.singleShot(0, submit)
        self.assertFalse(self.window.files.import_legacy())
        self.assertIs(self.window.runtime, previous)
        self.choose.reset_mock()
        self.assertFalse(self.window.files.import_legacy())
        self.choose.assert_not_called()
        self.backup.assert_not_called()
