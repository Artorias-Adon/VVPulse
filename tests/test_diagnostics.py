"""Diagnostics use synthetic names, isolated paths and an offscreen widget tree."""

from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from vvpulse import sdk
from vvpulse.core import Node, Project, ProjectError, Runtime, Sample, Signal
from vvpulse.diagnostics import CAPACITY, SCHEMA, SUFFIX
from vvpulse.diagnostics_ui import DiagnosticsDialog
from vvpulse.studio import MainWindow


class DiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.loader = Mock(side_effect=AssertionError("no plugin loading"))
        self.host = MainWindow(providers=[sdk.Plugin("secret-component", "secret-vendor", self.loader)])
        self.addCleanup(self.host.deleteLater)
        self.addCleanup(self.host.close)
        self.host.show()
        self.app.processEvents()
        self.metrics = self.host.diagnostics
        self.runtime = Runtime(Project("secret-project", (Node("secret-id", "secret-device", 0, 0),), (),
                                       (Signal("secret-key", "secret-id", "secret-signal", "V"),)))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / ("secret-profile" + SUFFIX)

    def dialog(self):
        dialog = DiagnosticsDialog(self.host)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.reject)
        dialog.show()
        self.app.processEvents()
        return dialog

    def test_blank_then_batch_error_and_dense_success(self):
        first = self.metrics.snapshot(self.host)
        self.assertIsNotNone(first.first_paint_ns)
        self.assertEqual(first.nodes, 0)
        self.assertEqual(first.components, 1)
        self.assertEqual(first.recent_batch_ns, ())
        self.assertIsNone(first.last_changed_signals)
        self.assertIsNone(first.median_ns)
        self.assertIsNone(first.p95_ns)
        self.host.set_runtime(self.runtime)
        self.assertEqual(self.metrics.processed_batches, 0)
        with self.assertRaises(ProjectError):
            self.host.apply_samples([Sample("secret-missing", 0, 0)])
        self.host.apply_samples([Sample("secret-key", 9123.457884, 8391391391, "secret-quality")])
        with patch.object(QMessageBox, "exec", return_value=0):
            self.host._warning("secret-title", "secret-profile")
        self.host.access.audit("plugin", self.host.providers[0], cancelled=True)
        self.host.access.tighten("offline")
        self.host.access.audit("plugin", self.host.providers[0])
        snap = self.metrics.snapshot(self.host)
        self.assertEqual(snap.nodes, 1)
        self.assertEqual(snap.signals, 1)
        self.assertEqual(snap.last_changed_signals, 1)
        self.assertEqual(snap.recent_denials, 1)
        self.assertEqual(snap.rejected_batches, 1)
        self.assertEqual(snap.warnings, 1)
        self.assertEqual(snap.processed_batches, 1)
        self.assertIsNotNone(snap.last_node_selection_ns)
        self.assertEqual(snap.first_paint_ns, first.first_paint_ns)
        report = snap.json_text()
        for leak in ("secret", str(self.path.parent), "9123.457884", "8391391391"):
            self.assertNotIn(leak, report)
        values = json.loads(report)
        self.assertEqual(values.pop("schema"), SCHEMA)
        self.assertTrue(all(type(value) is int for value in values.pop("recent_batch_ns")))
        self.assertTrue(all(type(value) is int for value in values.values()))
        self.loader.assert_not_called()

    def test_ring_median_percentile_and_frozen_preview(self):
        for ns in range(1, 2 * CAPACITY + 1):
            self.metrics.batch(ns, ns % 5)
        snap = self.metrics.snapshot(self.host)
        self.metrics.batch(500000, 500)
        self.assertEqual(snap.recent_batch_ns, tuple(range(121, 241)))
        self.assertEqual(snap.median_ns, 181)
        self.assertEqual(snap.p95_ns, 234)
        self.assertEqual(snap.processed_batches, 240)
        for invalid in (replace(snap, nodes="not a count"),
                        replace(snap, recent_batch_ns=(123, "secret"))):
            with self.assertRaises(ValueError):
                invalid.json_text()

    def test_manual_refresh_and_export_exact_preview_no_replace(self):
        dialog = self.dialog()
        self.assertFalse(dialog.findChildren(QTimer))
        self.assertEqual(dialog.trend.series, ())
        self.metrics.batch(50_000, 2)
        self.assertEqual(dialog.trend.series, ())
        dialog.refresh_button.click()
        self.assertEqual(dialog.trend.series, (50_000,))
        self.assertFalse(dialog.grab().isNull())
        with patch.object(QFileDialog, "getSaveFileName") as choose:
            dialog.export()
            choose.assert_not_called()
            dialog.toggle.click()
            self.assertTrue(dialog.preview.isReadOnly())
            expected = dialog.preview.toPlainText()
            self.metrics.batch(180_000, 3)
            choose.return_value = ("", "")
            dialog.export_button.click()
            self.assertFalse(self.path.exists())
            choose.return_value = (str(self.path)[:-len(SUFFIX)], "")
            dialog.export_button.click()
            self.assertEqual(self.path.read_bytes(), expected.encode("utf-8"))
            dialog.refresh_button.click()
            self.assertNotEqual(dialog.preview.toPlainText(), expected)
            dialog.export_button.click()
            self.assertIn("存在", dialog.notice.text())
            self.assertEqual(self.path.read_bytes(), expected.encode("utf-8"))
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_tightening_inside_picker_disables_every_export(self):
        dialog = self.dialog()
        dialog.switch()
        self.assertTrue(dialog.export_button.isVisible())

        def restrict(*args, **kwargs):
            self.host.access.tighten("offline")
            return str(self.path), ""

        with patch.object(QFileDialog, "getSaveFileName", side_effect=restrict):
            dialog.export()
        self.assertFalse(self.path.exists())
        self.assertTrue(dialog.toggle.isHidden())
        self.assertTrue(dialog.export_button.isHidden())
        self.assertEqual(dialog.preview.toPlainText(), "")
        with self.assertRaises(PermissionError):
            dialog.snapshot.export(self.path, self.host.access)
        self.host.access.tighten("view")
        another = self.dialog()
        with patch.object(QFileDialog, "getSaveFileName") as choose:
            another.switch()
            another.export()
            choose.assert_not_called()
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_action_opens_local_dialog_without_discovery(self):
        with patch.object(DiagnosticsDialog, "exec", return_value=0) as show:
            self.host.actions_by_id["studio.diagnostics"].trigger()
            show.assert_called_once()
        self.loader.assert_not_called()

    def test_invalid_file_name_and_untrusted_location_rejected(self):
        snap = self.metrics.snapshot(self.host)
        for bad in ("https://example.invalid/log.vvdiag.json", r"\\server\share\log.vvdiag.json",
                    str(self.path.with_suffix(".txt"))):
            with self.assertRaises(ValueError):
                snap.export(bad, self.host.access)
        self.assertFalse(self.path.exists())
