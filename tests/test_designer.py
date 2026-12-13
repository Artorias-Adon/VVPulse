"""Standalone project-editing, persistence and Qt interaction checks."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vvpulse.core import Link, Node, Project, ProjectError, Runtime, Sample, Signal

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "designer"
with patch.object(sys, "path", [str(ROOT)] + sys.path):
    from vvpulse_designer import provider
    from vvpulse_designer.model import Design


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.design = Design()
        self.assertEqual(self.design.project.nodes, ())
        self.design.add_node(Node("a", "设备甲", 0, 0))
        self.design.add_node(Node("b", "设备乙", 250, 0))
        self.design.set_link(None, Link("a", "b", "输入"))
        self.design.set_signal(None, Signal("v", "a", "电压", "V"))

    def test_rename_references_delete_and_undo(self):
        d = self.design
        d.set_link(None, Link("a", "a", "回环"))
        original = d.project
        d.edit_node("a", Node("new", "重命名", 2, 3))
        self.assertEqual(d.project.links, (Link("new", "b", "输入"), Link("new", "new", "回环")))
        self.assertEqual(d.project.signals[0].node, "new")
        d.remove_node("new")
        self.assertEqual(d.project.links, ())
        self.assertEqual(d.project.signals, ())
        d.undo()
        d.undo()
        self.assertEqual(d.project, original)
        d.redo()
        d.move("new", 10, 20)
        self.assertEqual(d.redo_stack, [])

    def test_primary_rotation_preserves_other_device_slots(self):
        d = self.design
        for row in (Signal("f", "b", "频率"), Signal("i", "a", "电流"), Signal("p", "a", "功率")):
            d.set_signal(None, row)
        original = d.project
        d.set_primary(3)
        self.assertEqual([s.id for s in d.project.signals], ["p", "f", "v", "i"])
        d.undo()
        self.assertEqual(d.project, original)
        d.redo()
        with tempfile.TemporaryDirectory() as temp:
            path = d.save_as(Path(temp) / "test")
            runtime = Runtime(Project.load(path))
            self.assertEqual(runtime.signals_for("a")[0].id, "p")
        with self.assertRaises(ProjectError):
            d.set_primary(-1)

    def test_failed_operation_leaves_redo_intact(self):
        d = self.design
        d.rename("新标题")
        d.undo()
        unchanged = d.project
        for operation in (
            lambda: d.rename("  "),
            lambda: d.set_link(None, Link("a", "missing")),
            lambda: d.set_signal(None, Signal("v", "b", "重复")),
            lambda: d.move("a", float("nan"), 0),
            lambda: d.edit_node("a", Node("b", "重复", 20, 40)),
            lambda: d.set_link(-1, None),
        ):
            with self.assertRaises(ProjectError):
                operation()
            self.assertIs(unchanged, d.project)
        d.redo()
        self.assertEqual(d.project.name, "新标题")

    def test_round_trip_preserves_source_and_saved_state(self):
        d = self.design
        with tempfile.TemporaryDirectory() as directory:
            path = d.save_as(Path(directory) / "图.json")
            self.assertEqual(path.name, "图.vvp.json")
            self.assertFalse(d.dirty)
            before = d.project
            d.set_signal(0, Signal("power", "a", "功率", "W"))
            self.assertTrue(d.dirty)
            with self.assertRaises(FileExistsError):
                d.save_as(path)
            self.assertEqual(Project.load(path), before)
            d.undo()
            self.assertFalse(d.dirty)
            d.redo()
            d.save_as(path, overwrite=True)
            self.assertEqual(Project.load(path), d.project)


class InteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            raise unittest.SkipTest("Qt unavailable")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from vvpulse_designer.preview import Editor
        self.window = Editor()
        self.window.resize(820, 490)
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)

    def form(self, action, **values):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QComboBox

        errors = []

        def complete():
            modal = self.app.activeModalWidget()
            try:
                for key, value in values.items():
                    field = modal.fields[key]
                    if isinstance(field, QComboBox) and field.isEditable():
                        field.setEditText(value)
                    elif isinstance(field, QComboBox):
                        field.setCurrentIndex(field.findData(value))
                    else:
                        field.setText(value)
                modal.accept()
                if modal.isVisible():
                    errors.append(modal.error.text())
            except Exception as exc:
                errors.append(str(exc))
            finally:
                if modal.isVisible():
                    modal.reject()

        QTimer.singleShot(0, complete)
        action()
        self.assertEqual(errors, [])

    def test_author_from_blank_and_drag(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QFileDialog
        w = self.window
        self.form(w.rename, name="<b>纯文本</b>")
        self.assertEqual(w.title.textFormat(), Qt.PlainText)
        self.form(w.add_node, name="测量端", identifier="a")
        self.form(w.add_node, name="输出端", identifier="b")
        self.form(w.connect_button.click, source="a", target="b", label="输入")
        self.form(w.actions[1][1].click, label="电压")
        self.form(w.actions[0][0].click, name="输入电压", identifier="u", unit="V")
        self.form(w.actions[0][1].click, name="电流", identifier="i", unit="A")
        self.assertEqual(w.design.project.signals, (Signal("i", "a", "电流", "A"),))
        self.assertEqual(w.design.project.links, (Link("a", "b", "电压"),))
        w.actions[0][2].click()
        self.assertEqual(w.design.project.signals, ())
        w.undo_button.click()
        canvas = w.canvas
        canvas.fit()
        initial = w.design.project
        start = canvas.mapFromScene(canvas.cards["a"].pos())
        end = start + QPoint(15, 35)
        QTest.mousePress(canvas.viewport(), Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(canvas.viewport(), end)
        QTest.mouseRelease(canvas.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        moved = w.design.project
        self.assertNotEqual(initial.nodes[0].y, moved.nodes[0].y)
        w.undo_button.click()
        self.assertEqual(w.design.project, initial)
        w.redo_button.click()
        self.assertEqual(w.design.project, moved)
        canvas.zoom(1.2)
        canvas.fit()
        self.assertFalse(w.grab().isNull())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "工程.vvp.json"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                self.assertTrue(w.save_as())
                w.design.rename("变更")
                with patch("vvpulse_designer.preview._message", return_value=None):
                    self.assertFalse(w.save_as())
                    w.new()
                    w.reject()
                self.assertTrue(w.isVisible())
                self.assertTrue(w.design.dirty)
                self.assertEqual(Project.load(path), moved)
                with patch("vvpulse_designer.preview._message", return_value="覆盖文件"):
                    self.assertTrue(w.save_as())
            w.new()
            self.assertEqual(w.design.project.nodes, ())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                w.load()
            self.assertEqual(w.design.project, Project.load(path))

    def test_choose_primary_and_free_device_type(self):
        w = self.window
        self.form(w.add_node, name="输入", identifier="a", kind="交流")
        self.assertEqual(w.design.node("a").kind, "交流")
        self.form(w.edit_device.click, kind="自定义类型")
        self.assertEqual(w.design.node("a").kind, "自定义类型")
        self.form(w.actions[0][0].click, name="电压", identifier="u", unit="V")
        self.assertFalse(w.primary.isEnabled())
        self.form(w.actions[0][0].click, name="频率", identifier="f", unit="Hz")
        self.assertTrue(w.primary.isEnabled())
        w.primary.click()
        self.assertIn("主读数", w.rows[0].item(0).text())
        self.assertEqual(w.design.project.signals[0].id, "f")
        w.undo_button.click()
        self.assertEqual(w.design.project.signals[0].id, "u")
        w.redo_button.click()
        self.assertEqual(w.design.project.signals[0].id, "f")

    def test_provider_cancel_and_open_do_not_mutate_source(self):
        from PySide6.QtCore import QTimer
        runtime = Runtime(Project("活动工程", (Node("n", "设备", 0, 0),), (),
                                  (Signal("s", "n", "状态"),)), mode="live")
        runtime.apply([Sample("s", True, 5)])
        self.window.runtime = runtime
        with patch("vvpulse_designer.preview._message", return_value="放弃修改"):
            def cancel():
                editor = self.app.activeModalWidget()
                editor.design.rename("草稿")
                editor.reject()

            QTimer.singleShot(0, cancel)
            self.assertIsNone(provider.open(self.window))
        with patch("vvpulse_designer.preview._message", return_value="仅在工作台打开"):
            def accept():
                editor = self.app.activeModalWidget()
                editor.design.rename("新名称")
                editor.accept()

            QTimer.singleShot(0, accept)
            result = provider.open(self.window)
        self.assertEqual(runtime.project.name, "活动工程")
        self.assertEqual(runtime.latest("s").value, True)
        self.assertEqual(result.mode, "offline")
        self.assertEqual(result.project.name, "新名称")
        self.assertEqual(result.snapshot(), {})
