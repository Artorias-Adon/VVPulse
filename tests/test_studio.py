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

    def test_card_primary_only_updates_for_changed_signals(self):
        base = project()
        runtime = Runtime(Project(base.name, base.nodes + (Node("c", "空", 150, 180),), base.links,
                                  base.signals + (Signal("z", "a", "电流", "A"),)))
        runtime.apply([Sample("x", 24, 0)])
        window = self.show(runtime)
        a, b, c = window.diagram.cards.values()
        self.assertEqual(a.primary.id, "x")
        self.assertEqual(a.reading, "24 V")
        self.assertIn("未采样", b.reading)
        self.assertIn("暂无信号", c.reading)
        with patch.object(a, "update") as first, patch.object(b, "update") as second:
            window.apply_samples([Sample("z", 7, 2)])
            first.assert_not_called()
            second.assert_not_called()
            window.apply_samples([Sample("y", 50, 3, "stale")])
            first.assert_not_called()
            second.assert_called_once()
            self.assertTrue(b.warning)
            self.assertIn("stale", b.toolTip())
            window.apply_samples([Sample("y", 50, 4)])
            self.assertFalse(b.warning)
            self.assertEqual(b.reading, "50 Hz")
            self.assertEqual(second.call_count, 2)
            window.apply_samples([Sample("y", 50, 5)])
            self.assertEqual(second.call_count, 2)

    def test_simulation_source_tags_are_not_quality_alarms(self):
        window = self.show(Runtime(project()))
        window.select_node("a")
        card = window.diagram.cards["a"]
        for t, (source, label) in enumerate((("simulation_synthetic", "合成"), ("simulation", "仿真"))):
            window.apply_samples([Sample("x", 1, t, source)])
            self.assertFalse(card.warning)
            self.assertEqual(card.tag, label)
            self.assertIn(source, card.toolTip())
            self.assertIn(label, window.model.index(0).data())
            self.assertIn(source, window.model.index(0).data(Qt.ToolTipRole))
        window.apply_samples([Sample("x", 1, 3, "bad")])
        self.assertTrue(card.warning)
        self.assertEqual(card.tag, "")

    def test_background_tiles_match_native_pixels_and_stay_anchored(self):
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QPainter, QPixmap
        from vvpulse.diagram import _dots, _draw_dots
        diagram = self.show(Runtime(project())).diagram
        rect = QRect(0, 0, 396, 308)
        for ratio in (1., 1.25, 1.5, 1.75, 2.):
            expected = QPixmap(rect.size() * ratio)
            actual = QPixmap(expected.size())
            for pix in (expected, actual):
                pix.setDevicePixelRatio(ratio)
            with QPainter(expected) as p:
                p.setRenderHint(QPainter.Antialiasing)
                _draw_dots(p, rect)
            with QPainter(actual) as p:
                p.setRenderHint(QPainter.Antialiasing)
                _dots(diagram, p, rect)
            self.assertEqual(actual.toImage(), expected.toImage())

        def draw(scale):
            image = QPixmap(diagram.viewport().size())
            with QPainter(image) as p:
                p.translate(17 * scale, 9 * scale)
                p.scale(scale, scale)
                diagram.drawBackground(p, diagram.sceneRect())
            return image.toImage()

        self.assertEqual(draw(1), draw(1.5))

    def test_dense_and_sparse_updates_are_coalesced(self):
        base = project()
        signals = tuple(Signal(f"s{i}", "a", f"测量{i}") for i in range(500))
        window = self.show(Runtime(Project(base.name, base.nodes, base.links,
                                           signals + (Signal("other", "b", "其他"),))))
        window.select_node("a")
        changes = QSignalSpy(window.model.dataChanged)
        window.apply_samples(Sample(sig.id, 10, 1) for sig in signals)
        self.assertEqual(changes.count(), 1)
        self.assertEqual([v.row() for v in changes.at(0)[:2]], [0, 499])
        window.apply_samples(Sample(s, 12, 2) for s in ("s12", "s10", "other", "s11", "s32", "s0"))
        self.assertEqual(changes.count(), 4)
        self.assertEqual([[v.row() for v in changes.at(i)[:2]] for i in range(1, 4)],
                         [[0, 0], [10, 12], [32, 32]])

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
