"""Integration checks for the Studio host. No hardware or installed plugins."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from vvpulse.core import Link, Node, Project, ProjectError, Runtime, Sample, Signal
from vvpulse.sdk import PluginError
from vvpulse.studio import MainWindow, _Plugins


def project():
    return Project(
        "图形测试",
        (Node("a", "输入", 0, 0), Node("b", "输出", 290, 0)),
        (Link("a", "b", "连接"),),
        (Signal("x", "a", "电压", "V"), Signal("y", "b", "频率", "Hz")),
    )


class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def show(self, runtime=None, providers=()):
        window = MainWindow(runtime, providers)
        window.resize(960, 600)
        window.show()
        self.app.processEvents()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_empty_and_file_chooser(self):
        with patch("vvpulse.studio.sdk.discover", return_value=()) as discover:
            window = self.show(providers=None)
            discover.assert_called_once_with()
        self.assertIsNone(window.runtime)
        with self.assertRaises(ProjectError):
            window.apply_samples([])
        dialog = _Plugins(window)
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("pip install ./plugins/" in text for text in labels))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "结构.vvp.json"
            project().save(path)
            with patch("vvpulse.studio.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                window.open_button.click()
            active = window.runtime
            self.assertEqual(active.project, project())
            self.assertEqual(active.mode, "offline")
            self.assertEqual(active.snapshot(), {})
            path.write_text('{"script":"test"}', encoding="utf-8")
            with patch.object(window, "_warning") as warning:
                window.open_project(path)
                warning.assert_called_once()
            self.assertIs(window.runtime, active)

    def test_map_click_selector_zoom_and_fit(self):
        window = self.show(Runtime(project()))
        view = window.diagram
        self.assertEqual(window.node_id, "a")
        card = view.cards["b"]
        point = view.mapFromScene(card.scenePos())
        self.assertTrue(view.viewport().rect().contains(point))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.assertEqual(window.node_id, "b")
        self.assertTrue(card.active)
        self.assertEqual(window.selector.currentData(), "b")
        self.assertIn("频率", window.model.index(0).data())
        window.selector.setCurrentIndex(0)
        self.assertEqual(window.node_id, "a")
        self.assertFalse(card.active)
        scale = view.transform().m11()
        view.zoom(1.2)
        self.assertGreater(view.transform().m11(), scale)
        view.fit()
        self.assertAlmostEqual(view.transform().m11(), scale)
        self.assertFalse(window.grab().isNull())

    def test_new_project_requires_designer_and_explicit_consent(self):
        other = Mock(id="other", title="其他")
        missing = self.show(providers=[other])
        dialog = _Plugins(missing, designer=True)
        self.assertEqual(dialog.providers, [])
        self.assertTrue(any("Designer" in label.text() for label in dialog.findChildren(QLabel)))
        self.assertFalse(any(b.text() == "信任并打开" for b in dialog.findChildren(QPushButton)))
        designer = Mock(id="designer", title="工程设计器")
        designer.open.return_value = Runtime(project())
        window = self.show(providers=[other, designer])
        button = next(b for b in window.findChildren(QPushButton) if b.text() == "新建工程")
        QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
        button.click()
        designer.open.assert_not_called()
        QTimer.singleShot(0, lambda: self.app.activeModalWidget().accept())
        button.click()
        designer.open.assert_called_once_with(window)
        self.assertEqual(window.runtime.project, project())
        other.open.assert_not_called()

    def test_incremental_updates_keep_other_nodes_cached(self):
        window = self.show(Runtime(project(), mode="live"))
        self.assertEqual(window.mode.text(), "实时")
        changes = QSignalSpy(window.model.dataChanged)
        reset = QSignalSpy(window.model.modelReset)
        self.assertEqual(window.apply_samples([Sample("y", 60, 10_000_000, "stale")]), {"y"})
        self.assertEqual(changes.count(), 0)
        sample = Sample("x", 25.25, 50)
        self.assertEqual(window.apply_samples([sample]), {"x"})
        self.assertEqual(window.apply_samples([sample, Sample("x", 99, 40)]), set())
        self.assertEqual(changes.count(), 1)
        self.assertEqual(reset.count(), 0)
        self.assertIn("25.25 V", window.model.index(0).data())
        window.select_node("b")
        for expected in ("60 Hz", "stale", "10 ms"):
            self.assertIn(expected, window.model.index(0).data())
        window.set_runtime(Runtime(Project("空白", (), (), ())))
        self.app.processEvents()
        self.assertEqual(window.model.rowCount(), 0)
        self.assertIsNone(window.node_id)
        with self.assertRaises(ProjectError):
            window.select_node("b")

    def test_provider_requires_confirmation_and_preserves_runtime_on_failure(self):
        provider = Mock(id="check", title="插件测试")
        provider.open.return_value = None
        runtime = Runtime(project())
        window = self.show(runtime, [provider])
        provider.open.assert_not_called()

        def click_trust():
            dialog = self.app.activeModalWidget()
            for button in dialog.findChildren(QPushButton):
                if button.text() == "信任并打开":
                    button.click()
                    return
            dialog.reject()

        QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
        window.open_plugins()
        provider.open.assert_not_called()
        QTimer.singleShot(0, click_trust)
        window.open_plugins()
        provider.open.assert_called_once_with(window)
        self.assertIs(window.runtime, runtime)
        provider.open.side_effect = PluginError("加载错误")
        with patch.object(window, "_warning") as warning:
            QTimer.singleShot(0, click_trust)
            window.open_plugins()
            warning.assert_called_once()
        self.assertIs(window.runtime, runtime)
        provider.open.side_effect = None
        provider.open.return_value = Runtime(project(), mode="replay")
        QTimer.singleShot(0, click_trust)
        window.open_plugins()
        self.assertIs(window.runtime, provider.open.return_value)
        self.assertEqual(window.mode.text(), "回放")
