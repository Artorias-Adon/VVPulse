"""Real offscreen Studio windows. Never consult user profiles or plugin discovery."""

from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QRect, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from vvpulse import sdk
from vvpulse.core import Link, Node, Project, ProjectError, Runtime, Sample, Signal
from vvpulse.studio import MainWindow
from vvpulse.workspace_layouts import KEY, _target
from vvpulse.workspace_theme import DARK, LIGHT


def fixture():
    return Project("试验电源" * 25,
                   (Node("input", "输入" * 18, 0, 0), Node("converter", "变换器", 240, 0),
                    Node("sensor", "温度探头", 240, 160)),
                   (Link("input", "converter", "输入"), Link("converter", "sensor")),
                   (Signal("input.volts", "input", "电源电压", "V"),
                    Signal("out.volts", "converter", "输出电压", "V"),
                    Signal("drive", "converter", "占空比", "1")))


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)

    def host(self, runtime=None, *, size=(1024, 640), **options):
        window = MainWindow(runtime, providers=[], **options)
        window.resize(*size)
        window.show()
        window.activateWindow()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        self.app.processEvents()
        return window

    def settings(self, name="settings.ini"):
        return QSettings(str(self.root / name), QSettings.IniFormat)

    def test_welcome_recent_paths_and_close(self):
        with patch.object(sdk, "discover") as discover:
            w = self.host()
            self.assertIsNone(w.settings)
            self.assertIsNone(w.runtime)
            self.assertIs(w.content, w.home)
            self.assertTrue(w.home.empty.isVisible())
            self.assertFalse(w.node_dock.isVisible())
            self.assertFalse(w.actions_by_id["view.fit"].isEnabled())
            self.assertFalse(w.actions_by_id["project.save"].isEnabled())
            path = self.root / "我的设备 & 电源.vvp.json"
            fixture().save(path)
            self.assertTrue(w.open_project(path))
            self.app.processEvents()
            self.assertTrue(w.actions_by_id["project.save"].isEnabled())
            self.assertTrue(w.actions_by_id["project.manage"].isEnabled())
            self.assertEqual(w.project_name.full_name, fixture().name)
            self.assertLess(len(w.project_name.text()), len(fixture().name))
            self.assertTrue(w.project_strip.isVisible())
            w.actions_by_id["project.close"].trigger()
            self.app.processEvents()
            self.assertIsNone(w.runtime)
            self.assertIsNone(w.diagram)
            self.assertIsNone(w.node_dock.widget())
            self.assertTrue(w.home.isVisible())
            self.assertEqual(w.home.recent.count(), 1)
            w.home.open_recent.click()
            self.assertEqual(w.runtime.project, fixture())
            w.files.close_project()
            w.home.clear.click()
            self.assertEqual(w.home.recent.count(), 0)
            self.assertTrue(path.is_file())
            discover.assert_not_called()

    def test_unsaved_cannot_be_lost_on_close_or_replace(self):
        w = self.host()
        self.assertTrue(w.files.import_project(fixture()))
        self.assertTrue(w.unsaved.isVisible())
        self.assertTrue(w.windowTitle().startswith("* "))
        before = w.runtime
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            self.assertFalse(w.set_runtime(Runtime(Project("另一个", (), (), ()))))
            self.assertFalse(w.files.close_project())
            self.assertFalse(w.close())
            self.assertIs(w.runtime, before)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            self.assertTrue(w.files.close_project())

    def test_permission_changes_disable_actions_and_hide_history(self):
        w = self.host()
        path = self.root / "设备.vvp.json"
        fixture().save(path)
        w.open_project(path)
        w.access.tighten("view")
        w._access_state()
        for key in ("studio.plugins", "project.new", "project.save", "project.edit",
                    "project.save_as", "project.restore", "project.clear_recent"):
            self.assertFalse(w.actions_by_id[key].isEnabled(), key)
        self.assertFalse(w.recent_menu.isEnabled())
        self.assertFalse(w.plugins_button.isVisible())
        self.assertTrue(w.actions_by_id["project.open"].isEnabled())
        self.assertTrue(w.actions_by_id["view.fit"].isEnabled())
        w.files.close_project()
        self.assertFalse(w.home.new_button.isVisible())
        self.assertEqual(w.home.recent.count(), 0)

    def test_navigation_by_signal_device_and_external_selection(self):
        w = self.host(Runtime(fixture()))
        nav = w.navigation
        nav.search.setText("OUT.VOLTS")
        self.assertEqual(nav.filter.rowCount(), 1)
        self.assertEqual(w.node_id, "input")
        QTest.keyClick(nav.search, Qt.Key_Return)
        self.assertEqual(w.node_id, "converter")
        self.assertEqual(w.selector.currentData(), "converter")
        self.assertEqual(w.diagram.current.node.id, "converter")
        self.assertEqual(w.model.rowCount(), 2)
        nav.search.setText("电源电压")
        self.assertEqual(nav.filter.rowCount(), 1)
        w.select_node("sensor")
        self.assertEqual(nav.search.text(), "")
        self.assertEqual(nav.view.currentIndex().data(Qt.UserRole), "sensor")
        self.assertTrue(w.signals.empty.isVisible())
        self.assertEqual(w.model.rowCount(), 0)
        nav.search.setText("不存在")
        self.assertEqual(nav.filter.rowCount(), 0)
        self.assertEqual(w.node_id, "sensor")
        w.node_dock.close()
        w.actions_by_id["view.search"].trigger()
        self.assertTrue(w.node_dock.isVisible())
        self.assertTrue(nav.search.hasSelectedText())
        w.set_runtime(Runtime(Project("空白", (), (), ())))
        self.assertFalse(w.selector.isEnabled())
        self.assertIsNone(w.node_id)
        with self.assertRaises(ProjectError):
            w.select_node("sensor")

    def test_named_layout_dock_focus_tabs_and_close_to_home(self):
        w = self.host(Runtime(fixture()))
        w.node_dock.detach.click()
        w.signal_dock.dismiss.click()
        self.app.processEvents()
        self.assertTrue(w.node_dock.isFloating())
        self.assertTrue(w.window_count.isVisible())
        self.assertFalse(w.actions_by_id["view.signals"].isChecked())
        w.layouts.save("双屏 / 左浮动")
        w.actions_by_id["view.focus"].trigger()
        self.assertTrue(w.layouts.focus)
        self.assertTrue(w.node_dock.isHidden())
        self.assertFalse(w.actions_by_id["view.nodes"].isEnabled())
        self.assertFalse(w.actions_by_id["view.save_layout"].isEnabled())
        QTest.keyClick(w, Qt.Key_Escape)
        self.assertFalse(w.layouts.focus)
        self.assertTrue(w.node_dock.isFloating())
        self.assertTrue(w.signal_dock.isHidden())
        w.layouts.reset()
        self.assertFalse(w.node_dock.isFloating())
        self.assertTrue(w.signal_dock.isVisible())
        w.tabifyDockWidget(w.node_dock, w.signal_dock)
        self.assertTrue(w.layouts.restore("双屏 / 左浮动"))
        self.assertTrue(w.node_dock.isFloating())
        self.assertTrue(w.signal_dock.isHidden())
        w.files.close_project()
        self.assertFalse(w.node_dock.isVisible())
        w.set_runtime(Runtime(fixture()))
        self.assertTrue(w.node_dock.isFloating())
        self.assertTrue(w.signal_dock.isHidden())
        w.layouts.reset()
        w.tabifyDockWidget(w.node_dock, w.signal_dock)
        w.layouts.save("同侧")
        w.layouts.reset()
        self.assertTrue(w.layouts.restore("同侧"))
        self.assertIn(w.signal_dock, w.tabifiedDockWidgets(w.node_dock))

    def test_layout_settings_are_scoped_without_project_metadata(self):
        selected = self.settings()
        w = self.host(Runtime(fixture()), settings=selected)
        w.node_dock.close()
        w.layouts.save("巡检")
        w.layouts.set_focus(True)
        self.assertTrue(w.close())
        raw = selected.value(KEY, "")
        self.assertTrue(raw)
        self.assertNotIn("试验电源", raw)
        self.assertNotIn("input.volts", raw)
        loaded = self.host(Runtime(fixture()), settings=self.settings())
        self.assertIn("巡检", loaded.layouts.named)
        self.assertTrue(loaded.node_dock.isHidden())
        self.assertTrue(loaded.signal_dock.isVisible())
        self.assertFalse(loaded.layouts.focus)
        second = self.host(Runtime(fixture()), settings=self.settings("other.ini"))
        self.assertFalse(second.layouts.named)
        self.assertTrue(second.node_dock.isVisible())

    def test_invalid_settings_fall_back_to_accessible_layout(self):
        settings = self.settings()
        settings.setValue(KEY, '{"layouts":{"坏数据":["%^",""]}}')
        w = self.host(Runtime(fixture()), settings=settings)
        self.assertTrue(w.layouts.problem)
        self.assertTrue(w.signal_dock.isVisible())
        self.assertFalse(w.layouts.restore("坏数据"))
        for name in ("", "边界 ", "1\n2", "名" * 49):
            with self.assertRaises(ValueError):
                w.layouts.save(name)

    def test_multiscreen_recovery_tracks_the_title_bar(self):
        left, right = QRect(-1920, -100, 1920, 1080), QRect(0, 0, 1280, 720)
        panel = QRect(-1450, 120, 440, 650)
        self.assertEqual(_target(panel, [left, right], 1), panel)
        self.assertTrue(right.contains(_target(panel, [right], 0)))
        self.assertTrue(right.contains(_target(panel, [left, right], 1, force=True)))
        overlap = QRect(-180, -60, 700, 640)
        self.assertTrue(right.contains(_target(overlap, [right], 0)))
        self.assertEqual(_target(overlap, [], 0), overlap)
        w = self.host(Runtime(fixture()))
        w.node_dock.setFloating(True)
        w.node_dock.move(50000, 50000)
        w.layouts.recover()
        self.assertTrue(w.node_dock.frameGeometry().intersects(w.screen().availableGeometry()))

    def test_small_display_dark_graph_compact_rows_and_hotkeys(self):
        w = self.host(Runtime(fixture()), size=(1366, 768))
        self.assertEqual(w.diagram.theme, LIGHT)
        w.apply_samples([Sample("out.volts", 12.0034, 20_000_000, "simulation_synthetic")])
        self.assertEqual(w.diagram.cards["input"].reading, "未采样")
        w.select_node("converter")
        self.assertIn("12.0034 V", w.model.index(0).data())
        w.preferences.values = replace(w.preferences.values, theme="dark", density="compact")
        w.apply_preferences()
        self.assertEqual(w.diagram.theme, DARK)
        w.resize(670, 450)
        self.app.processEvents()
        self.assertTrue(w.width() <= 670)
        self.assertGreater(w.diagram.width(), 300)
        self.assertGreater(w.signals_view.sizeHintForRow(0), 64)
        self.assertGreater(w.menuBar().cornerWidget(Qt.TopRightCorner).x(),
                           w.menuBar().actionGeometry(w.help_menu.menuAction()).right())
        self.assertFalse(w.grab().isNull())
        QTest.keyClick(w, Qt.Key_F10)
        self.assertTrue(w.layouts.focus)
        QTest.keyClick(w, Qt.Key_F11)
        self.assertTrue(w.isFullScreen())
        QTest.keyClick(w, Qt.Key_Escape)
        self.assertFalse(w.layouts.focus)
        self.assertTrue(w.isFullScreen())
        QTest.keyClick(w, Qt.Key_Escape)
        self.assertFalse(w.isFullScreen())

    def test_manual_side_widths_and_filter_survive_sample_updates(self):
        w = self.host(Runtime(fixture()))
        w.resizeDocks([w.node_dock, w.signal_dock], [187, 238], Qt.Horizontal)
        self.app.processEvents()
        before = w.node_dock.width(), w.signal_dock.width()
        w.resize(1350, 730)
        self.app.processEvents()
        self.assertEqual((w.node_dock.width(), w.signal_dock.width()), before)
        nav = w.navigation
        nav.search.setText("电压")
        with patch.object(nav, "_query", side_effect=AssertionError), patch.object(w.model, "select",
                                                                               side_effect=AssertionError):
            for i in range(64):
                w.apply_samples([Sample("input.volts", i, i)])
        self.assertEqual(nav.filter.rowCount(), 2)
        self.assertEqual(w.diagram.cards["input"].reading, "63 V")
