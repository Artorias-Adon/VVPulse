"""Exercise Logic through offscreen dialogs using only disposable synthetic data."""

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLineEdit, QMessageBox

from vvpulse.studio import MainWindow

SOURCE = Path(__file__).resolve().parents[1] / "plugins" / "logic"
with patch.object(sys, "path", [str(SOURCE), *sys.path]):
    from vvpulse_logic import compile_graph, edit_graph, provider
    from vvpulse_logic.editor import LogicEditor, NodeForm
    from vvpulse_logic.preview import Preview


def discrete():
    return {
        "schema": "vvpulse.logic/2", "sample_ns": 50000, "name": "离散控制器",
        "inputs": ["target", "sense"], "input_units": {"target": "V", "sense": "V"},
        "nodes": [
            {"id": "error", "op": "sub", "args": ["target", "sense"]},
            {"id": "gain", "op": "const", "value": 0.01},
            {"id": "p", "op": "mul", "args": ["gain", "error"]},
            {"id": "z", "op": "delay", "args": ["u"], "initial": 0},
            {"id": "sum", "op": "add", "args": ["p", "z"]},
            {"id": "u", "op": "clamp", "args": ["sum"], "min": 0, "max": 1},
        ],
        "outputs": ["u"], "output_units": {"u": "1"},
    }


def legacy():
    return {"schema": "vvpulse.logic/1", "inputs": ["x"], "outputs": ["y"],
            "nodes": [{"id": "y", "op": "add", "args": ["x", "x"]}]}


class EditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.DeferredDelete)

    def editor(self, graph=None, **kwargs):
        window = LogicEditor(None, graph, **kwargs)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.hide)
        window.resize(740, 470)
        window.show()
        window.activateWindow()
        self.app.processEvents()
        return window

    def file(self, data, name="graph.logic.json"):
        path = self.folder / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def change(self, editor, name, op, args=(), *, edit=None, output=False, unit="V", **numbers):
        def configure(form):
            form.show()
            self.app.processEvents()
            form.identifier.setText(name)
            form.op.setCurrentIndex(form.op.findData(op))
            form.unit.setCurrentIndex(form.unit.findData(unit))
            form.output.setChecked(output)
            form.output_unit.setCurrentIndex(form.output_unit.findData(unit))
            for item, identifier in zip(form.args, args):
                item.setCurrentText(identifier)
            for field, number in numbers.items():
                form.numbers[field].setText(str(number))
            form.accept()
            self.assertEqual(form.result(), QDialog.Accepted, form.error.text())
            return form.result()

        with patch.object(NodeForm, "exec", configure):
            if edit:
                editor.edit(edit)
            else:
                editor.edit(op="input" if op == "input" else "const")

    def test_create_feedback_graph_from_blank_then_save_and_export(self):
        w = self.editor()
        self.assertFalse(w.submit.isEnabled())
        w.step()
        self.assertIn("输入", w.message.text())
        self.change(w, "x", "input")
        self.change(w, "k", "const", value=0.5)
        self.change(w, "p", "mul", ["x", "k"])
        self.change(w, "z", "delay", ["x"], initial=0.125)
        self.change(w, "sum", "add", ["p", "z"])
        self.change(w, "out", "clamp", ["sum"], min=-1, max=1, output=True, unit="1")
        self.change(w, "z", "delay", ["out"], edit="z", initial=0.125)
        w.name.setText("离散累加器")
        w.period.setText("10000")
        w.inputs.item(0, 1).setText("1")
        w.step()
        self.assertEqual(w.snapshot["out"], .625)
        w.step()
        self.assertEqual(w.snapshot["out"], 1)
        self.assertEqual(w.diagram.cards["out"].reading, "1")
        self.assertEqual(w.results.item(0, 2).text(), "1")
        self.assertTrue(w.dirty)
        path = self.folder / "new"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            w.save()
            self.assertFalse(w.dirty)
            saved = path.with_suffix(".logic.json")
            original = saved.read_bytes()
            self.assertEqual(json.loads(original), w.graph)
            self.assertEqual(compile_graph(w.graph).sample_ns, 10000)
            w.save()
            self.assertIn("已存在", w.message.text())
            self.assertEqual(saved.read_bytes(), original)
            w.export()
            self.assertEqual(path.with_suffix(".c").read_text("ascii"), compile_graph(w.graph).c99())
        w.new()
        self.assertFalse(w.entries)
        self.assertFalse(w.snapshot)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(saved), "")):
            w.open_file()
        self.assertEqual(w.graph, json.loads(original))
        self.assertFalse(w.undo_button.isEnabled())
        self.assertEqual(w.inputs.item(0, 1).text(), "0")

    def test_immediate_edit_undo_redo_and_references(self):
        original = discrete()
        w = self.editor(original)
        w.inputs.item(0, 1).setText("8")
        w.step()
        self.assertEqual(w.snapshot["u"], 0.08)
        self.change(w, "目标", "input", edit="target")
        self.assertEqual(w.graph["nodes"][0]["args"], ["目标", "sense"])
        self.assertEqual(w.inputs.item(0, 1).text(), "8")
        self.assertFalse(w.submit.isEnabled())
        self.assertEqual(w.snapshot, {})
        w.remove()
        self.assertIn("引用", w.message.text())
        self.change(w, "占空比", "clamp", ["sum"], edit="u", output=True, unit="1", min=0, max=0.5)
        self.assertEqual(w.graph["outputs"], ["占空比"])
        self.assertEqual(w.graph["output_units"], {"占空比": "1"})
        self.assertEqual(w.graph["nodes"][3]["args"], ["占空比"])
        w.step()
        w.step()
        self.assertEqual(w.snapshot["占空比"], 0.16)
        w.undo_button.click()
        self.assertFalse(w.snapshot)
        self.assertIsNone(w.session)
        w.undo_button.click()
        self.assertEqual(w.graph, original)
        self.assertFalse(w.dirty)
        w.redo_button.click()
        self.assertFalse(w.snapshot)
        w.step()
        self.assertEqual(w.snapshot["u"], 0.08)
        self.change(w, "unused", "const", value=-1)
        self.assertFalse(w.redo_button.isEnabled())
        w.remove()
        self.assertNotIn("unused", w.entries)
        w.undo_button.click()
        self.assertIn("unused", w.entries)
        self.assertEqual(original, discrete())

    def test_keyboard_step_commits_pending_cell_before_calculation(self):
        w = self.editor(discrete())
        table = w.inputs
        rect = table.visualItemRect(table.item(0, 1))
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=rect.center())
        self.app.processEvents()
        field = w.focusWidget()
        self.assertIsInstance(field, QLineEdit)
        field.selectAll()
        QTest.keyClicks(field, "8")
        QTest.keyClick(field, Qt.Key_Return, Qt.ControlModifier)
        self.assertEqual(w.snapshot["u"], .08)
        QTest.keyClick(table, Qt.Key_Enter, Qt.ControlModifier)
        self.assertEqual(w.snapshot["u"], .16)
        self.assertEqual(w.ticks, 2)

    def test_failed_step_load_and_cancel_keep_last_good_state(self):
        w = self.editor(discrete())
        values = self.file({"target": 8, "sense": 0}, "inputs.json")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(values, "")):
            w.load_inputs()
        w.step()
        old = w.session
        self.assertEqual(w.snapshot["u"], 0.08)
        self.assertEqual(w.diagram.cards["target"].reading, "8 V")
        w.inputs.item(1, 1).setText("false")
        w.step()
        self.assertIn("sense", w.message.text())
        self.assertEqual(w.ticks, 1)
        self.assertEqual(w.snapshot["u"], 0.08)
        for path in ("", self.file({"wrong": 5}), self.file({"target": 1, "sense": "2"})):
            with patch.object(QFileDialog, "getOpenFileName", return_value=(path, "")):
                w.load_inputs()
                w.open_file()
            self.assertIs(w.session, old)
            self.assertEqual(w.inputs.item(0, 1).text(), "8.0")
            self.assertEqual(w.inputs.item(1, 1).text(), "false")
        w.inputs.item(1, 1).setText("0")
        w.step()
        self.assertIs(old, w.session)
        self.assertEqual(w.snapshot["u"], 0.16)
        w.reset()
        self.assertEqual(w.session.snapshot(), {})
        self.assertEqual(w.ticks, 0)
        self.assertFalse(w.submit.isEnabled())
        w.step()
        self.assertEqual(w.snapshot["u"], 0.08)
        w.period.setText("-1")
        w.step()
        self.assertFalse(w.snapshot)
        self.assertIn("采样周期", w.message.text())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            w.new()
            w.reject()
        self.assertTrue(w.isVisible())
        self.assertEqual(w.graph, discrete())

    def test_invalid_form_rules_and_no_change_on_cancel(self):
        w = self.editor(discrete())
        form = NodeForm(w, w.graph, w.entries["u"])
        self.addCleanup(form.deleteLater)
        form.show()
        for key, minimum, maximum in [("error", "0", "1"), ("u", "false", "1"), ("u", "2", "1")]:
            form.identifier.setText(key)
            form.numbers["min"].setText(minimum)
            form.numbers["max"].setText(maximum)
            form.accept()
            self.assertTrue(form.error.text())
            self.assertEqual(form.result(), QDialog.Rejected)
        form.reject()
        self.assertEqual(w.graph, discrete())
        with patch.object(NodeForm, "exec", return_value=0):
            w.edit("u")
        self.assertFalse(w.dirty)
        self.assertFalse(w.undo_button.isEnabled())

    def test_diagram_selection_resizing_and_large_graph(self):
        w = self.editor(discrete())
        self.assertLessEqual(w.width(), 740)
        self.assertFalse(w.grab().isNull())
        item = w.diagram.cards["gain"]
        point = w.diagram.mapFromScene(item.sceneBoundingRect().center())
        QTest.mouseClick(w.diagram.viewport(), Qt.LeftButton, pos=point)
        self.assertEqual(w.selected, "gain")
        with patch.object(NodeForm, "exec", return_value=0) as edit:
            QTest.mouseDClick(w.diagram.viewport(), Qt.LeftButton, pos=point)
        edit.assert_called_once()
        scale = w.diagram.transform().m11()
        w.diagram.zoom(1.2)
        self.assertGreater(w.diagram.transform().m11(), scale)
        w.diagram.fit()
        self.assertAlmostEqual(w.diagram.transform().m11(), scale)
        w.step()
        self.assertIs(w.diagram.cards["gain"], item)
        data = discrete()
        key = "控制器" * 42
        data["nodes"].extend({"id": "k" + str(i), "op": "const", "value": i} for i in range(200))
        data["nodes"].append({"id": key, "op": "add", "args": ["target", "k199"]})
        other = self.editor(data)
        other.select(key)
        self.assertLessEqual(len(other.diagram.cards), 32)
        self.assertIn("k199", other.diagram.cards)
        self.assertEqual(other.results.rowCount(), len(data["nodes"]) + 2)
        self.assertFalse(other.grab().isNull())
        self.assertIn(key, other.detail.toolTip())
        other.step()
        self.assertEqual(other.snapshot[key], 199)

    def test_embedded_applies_only_validated_copy_and_cannot_load_legacy_graph(self):
        data = discrete()
        self.assertIs(provider.capabilities["edit_graph", 1], edit_graph)

        def run(editor):
            self.assertEqual(editor.submit.text(), "应用到实验")
            self.assertTrue(editor.submit.isEnabled())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(self.file(legacy()), "")), \
                    patch.object(Preview, "exec", side_effect=AssertionError()):
                editor.open_file()
            self.assertEqual(editor.graph, data)
            self.assertIn("闭环实验", editor.message.text())
            editor.period.setText("0")
            editor.submit.click()
            self.assertIsNone(editor.applied_graph)
            editor.period.setText("2000")
            self.change(editor, "gain", "const", edit="gain", value=0.33)
            editor.submit.click()
            self.assertIsNone(editor.runtime)
            return editor.result()

        with patch.object(LogicEditor, "exec", run):
            result = edit_graph(None, data)
        self.assertEqual(result["sample_ns"], 2000)
        self.assertEqual(result["nodes"][1]["value"], 0.33)
        self.assertEqual(data, discrete())
        with patch.object(LogicEditor, "exec", return_value=QDialog.Rejected):
            self.assertIsNone(edit_graph(None, None))
        with patch.object(LogicEditor, "exec", return_value=QDialog.Accepted):
            self.assertIsNone(edit_graph(None, data))

    def test_provider_publishes_current_snapshot_without_advancing(self):
        path = self.file(discrete())

        def run(editor):
            editor.open_file()
            editor.inputs.item(0, 1).setText("8")
            editor.step()
            editor.step()
            editor.inputs.item(0, 1).setText("12")
            editor.submit.click()
            return editor.result()

        with patch.object(LogicEditor, "exec", run), \
                patch.object(QFileDialog, "getOpenFileName", return_value=(path, "")):
            runtime = provider.open(None)
        self.assertEqual(runtime.latest("out_0").value, 0.16)
        self.assertEqual(runtime.latest("out_0").timestamp_ns, 50000)
        self.assertEqual(runtime.latest("in_0").value, 8)
        self.assertEqual(runtime.signals_for("out")[0].unit, "1")

    def test_legacy_preview_from_editor(self):
        w = self.editor()
        path = self.file(legacy())

        def calculate(preview):
            preview.editor.setPlainText('{"x": 3}')
            preview.calculate()
            return QDialog.Accepted

        with patch.object(QFileDialog, "getOpenFileName", return_value=(path, "")), \
                patch.object(Preview, "exec", calculate):
            w.open_file()
        self.assertEqual(w.result(), QDialog.Accepted)
        self.assertEqual(w.runtime.latest("out_0").value, 6)

    def test_host_f1_and_cancel_preserve_studio(self):
        host = MainWindow(providers=[])
        self.addCleanup(host.deleteLater)
        host.show()
        opened = []

        def send_f1():
            editor = self.app.activeModalWidget()
            try:
                if isinstance(editor, LogicEditor):
                    QTest.keyClick(editor.period, Qt.Key_F1)
            finally:
                if editor:
                    editor.reject()

        with patch.object(host, "show_help", side_effect=lambda key, *_: opened.append(key)):
            QTimer.singleShot(20, send_f1)
            host._open_provider(provider)
        self.assertEqual(opened, ["logic"])
        self.assertIsNone(host.runtime)
        host.close()
