"""Offline, synthetic, two-clock Simulation UI checks. No discovery or device access."""

import json
import os
import sys
import unittest
from concurrent.futures import CancelledError
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from vvpulse.core import Link, Project, Runtime, Sample
from vvpulse.studio import MainWindow

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(PLUGINS / name) for name in ("simulation", "logic", "recordings")] + sys.path):
    from vvpulse_logic import compile_graph
    from vvpulse_recordings import read_recording
    from vvpulse_simulation import loop_ui as ui, provider
    from vvpulse_simulation.binding_ui import BindingDialog
    from vvpulse_simulation.schematic import SchematicEditor
    from vvpulse_simulation.waveform import Plot, _clip


def example():
    return {
        "name": "合成回路", "schema": "vvpulse.loop/1",
        "circuit": {
            "schema": "vvpulse.circuit/1", "name": "门控测试", "ground": "g", "nodes": ["g", "p", "x"],
            "elements": [
                dict(id="V", kind="V", p="p", n="g", value=10),
                dict(id="S", kind="S", p="p", n="x", ron=1, roff=1e4, channel="gate"),
                dict(id="R", kind="R", p="x", n="g", value=4),
            ],
            "probes": [dict(id="v", kind="voltage", p="x", n="g"),
                       dict(id="i", kind="current", element="R")],
        },
        "logic": {
            "schema": "vvpulse.logic/2", "sample_ns": 100_000,
            "inputs": ["ref", "sense"], "outputs": ["duty"],
            "input_units": {"ref": "1", "sense": "V"}, "output_units": {"duty": "1"},
            "nodes": [dict(id="duty", op="clamp", args=["ref"], min=0, max=1)],
        },
        "settings": dict(duration_ns=1_000_000, step_ns=70_000, method="trapezoidal", substeps=2),
        "inputs": {"ref": dict(initial=0.2, at_ns=500_000, value=0.6), "sense": {"probe": "v"}},
        "drives": {"gate": {"pwm": "duty", "invert": False}},
    }


def workspace():
    return {
        "project": {
            "schema": "vvpulse.project/1", "name": "离线组态", "links": [],
            "nodes": [dict(id="item", name="测试", kind="device", x=0, y=0)],
            "signals": [dict(node="item", id=k, name=k, unit=u) for k, u in (
                ("load", "V"), ("readback", "V"), ("command", "1"))],
        },
        "targets": {"v": "load"}, "input_targets": {"sense": "readback"},
        "output_targets": {"duty": "command"},
    }


class LoopWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.host = MainWindow(providers=[])
        self.host.request_capability = Mock(return_value=compile_graph)
        self.win = ui.LoopDialog(self.host)
        self.qt_errors = []
        exceptions = patch.object(sys, "excepthook", lambda _type, error, tb: self.qt_errors.append(error))
        exceptions.start()
        self.addCleanup(exceptions.stop)
        self.ed = self.win.editor
        self.view = self.win.view
        self.win.show()
        self.app.processEvents()
        self.addCleanup(self.cleanup_dialog)

    def cleanup_dialog(self):
        self.win.stop()
        self.host.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(self.qt_errors)

    def load(self, doc):
        file = self.root / "session.loop.json"
        file.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(file), "")):
            self.win.open()

    def collect(self):
        self.win.worker.result(timeout=8)
        self.win.poll()
        self.app.processEvents()

    def test_provider_and_permission_cancellation_never_replace_contents(self):
        with patch("vvpulse_simulation.run_config.choose_action", return_value=4), \
                patch.object(ui.LoopDialog, "exec", return_value=0):
            self.assertIsNone(provider.open(self.host))
        self.host.request_capability.assert_not_called()
        self.host.request_capability.return_value = None
        self.load(example())
        self.host.request_capability.assert_called_once_with("logic", "compile_graph", 1)
        self.assertFalse(self.ed.doc["circuit"])
        self.host.request_capability.return_value = compile_graph
        self.load(example())
        self.assertEqual(self.ed.data(), example())
        self.ed.name.setText("编辑中")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            self.win.new()
            self.win.reject()
        self.assertTrue(self.win.isVisible())
        self.assertEqual(self.ed.name.text(), "编辑中")
        self.load({"schema": "other"})
        self.assertEqual(self.ed.name.text(), "编辑中")
        with patch.object(self.host, "show_help") as help_action:
            QTest.keyClick(self.win, Qt.Key_F1)
            help_action.assert_called_once_with("simulation", self.win)

    def test_create_from_independent_files_choose_units_edit_and_roundtrip(self):
        data = example()
        for part, action in (("circuit", self.win.pick_circuit), ("logic", self.win.pick_logic)):
            path = self.root / f"import.{part}.json"
            path.write_text(json.dumps(data[part]), encoding="utf-8")
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                action()
        self.assertIsNone(self.win.check())
        e = self.ed
        self.assertEqual(e.currentIndex(), 1)
        e.mode.setCurrentIndex(e.mode.findData("step"))
        e.number.setText("0.6")
        e.initial.setText("0.2")
        e.at.setText("0.0000001")
        self.assertIsNone(self.win.check())
        e.at.setText("0.5")
        e.ports.setCurrentRow(1)
        e.mode.setCurrentIndex(e.mode.findData("probe"))
        self.assertEqual(e.endpoint.findData("i"), -1)
        e.endpoint.setCurrentIndex(e.endpoint.findData("v"))
        e.ports.setCurrentRow(2)
        e.mode.setCurrentIndex(e.mode.findData("reverse"))
        e.endpoint.setCurrentIndex(e.endpoint.findData("duty"))
        self.assertTrue(e.data()["drives"]["gate"]["invert"])
        e.mode.setCurrentIndex(e.mode.findData("pwm"))
        e.endpoint.setCurrentIndex(e.endpoint.findData("duty"))
        e.step.setText("70")
        e.duration.setText("1")
        e.method.setCurrentIndex(e.method.findData("trapezoidal"))
        e.substeps.setValue(2)
        e.name.setText(data["name"])
        self.assertEqual(self.win.check().to_dict(), data)
        path = self.root / "copy.loop.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            self.assertTrue(self.win.save())
            before = path.read_bytes()
            e.name.setText("不覆盖")
            self.assertFalse(self.win.save())
            self.assertEqual(before, path.read_bytes())
            self.assertTrue(self.win.dirty)
        self.assertEqual(json.loads(before), data)
        e.filter_ports.setText("不存在")
        self.assertFalse(e.mode.isEnabled())
        e.filter_ports.setText("sense")
        self.assertEqual(e.ports.currentRow(), 1)
        e.filter_params.setText("电阻")
        e.param.setText("4 kΩ")
        self.assertEqual(e.data()["circuit"]["elements"][-1]["value"], 4000)
        e.param.setText("4 A")
        self.assertIsNone(self.win.check())

    def test_actual_cursor_picked_hold_inverted_pwm_and_previous_grid_comparison(self):
        self.load(example())
        self.win.run()
        self.collect()
        first = self.win.current
        self.assertTrue(self.win.frame.isEnabled())
        self.assertEqual(self.view.model.rowCount(), len(first.analysis.trace.times_ns))
        self.view.plot.picked.emit(1)
        self.assertEqual(self.view.table.currentIndex().row(), 1)
        self.assertEqual(self.view.cursor.value(), 1)
        self.assertIn("20 %", self.view.flow.cards[1][-1])
        self.assertNotIn("0 1", self.view.flow.drive)
        self.view.table.selectRow(3)
        self.assertEqual(self.view.index, 3)
        self.assertEqual(self.view.plot.selected, 3)
        self.view.cursor.setValue(2)
        self.assertEqual(self.view.index, 2)
        self.ed.number.setText("0.77")
        self.assertIsNone(self.win.current)
        self.assertFalse(self.win.frame.isEnabled())
        self.assertEqual(self.view.page.currentIndex(), 0)
        self.win.run()
        self.collect()
        self.assertNotEqual(self.view.plot.times, self.view.plot.secondary_times)
        self.assertEqual(self.view.plot.secondary_times, first.analysis.trace.times_ns)
        self.assertEqual(len(self.view.plot.curves(250)[2]), 2)
        column = next(i for i, item in enumerate(self.view.model.columns) if item[0] == "输出")
        self.view.trace.setCurrentIndex(column)
        self.assertEqual(self.view.plot.held, (0, 1))
        self.assertEqual(self.view.plot.series[0][1][-1], .77)
        self.assertEqual(self.view.plot.series[1][1][-1], .6)
        self.ed.ports.setCurrentRow(2)
        self.ed.mode.setCurrentIndex(self.ed.mode.findData("reverse"))
        self.ed.endpoint.setCurrentIndex(self.ed.endpoint.findData("duty"))
        self.win.run()
        self.collect()
        self.view.locate(0)
        self.assertIn("反相", self.view.flow.drive)
        self.assertEqual(self.win.current.analysis.record.drives["gate"][0], 0)

    def test_embedded_graph_replacement_retains_only_matching_ports_and_units(self):
        data = example() | {"workspace": workspace()}
        self.load(data)
        self.win.run()
        self.collect()
        current = self.win.current
        def cancel(parent, doc):
            doc["nodes"].clear()
            return None
        self.host.request_capability.return_value = cancel
        self.win.draw_logic()
        self.host.request_capability.assert_called_with("logic", "edit_graph", 1)
        self.assertIs(current, self.win.current)
        self.assertEqual(data, self.ed.data())
        self.host.request_capability.return_value = lambda parent, doc: doc | {"sample_ns": 90_000}
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.win.draw_logic()
        self.assertEqual(self.ed.period.text(), "90")
        self.assertEqual(self.ed.data()["drives"], data["drives"])
        self.assertEqual(self.ed.data()["workspace"], data["workspace"])
        replacement = deepcopy(data["logic"])
        replacement["input_units"]["sense"] = "A"
        replacement["output_units"]["duty"] = "V"
        self.ed.replace_part("logic", replacement)
        self.assertNotIn("sense", self.ed.doc["inputs"])
        self.assertNotIn("gate", self.ed.doc["drives"])
        self.assertNotIn("input_targets", self.ed.doc["workspace"])
        self.assertNotIn("output_targets", self.ed.doc["workspace"])

    def test_workspace_select_without_run_save_load_export_and_handoff(self):
        doc = example()
        w = workspace()
        project = Project.from_dict(w["project"])
        original = Runtime(project)
        original.apply([Sample("load", 999, 99)])
        self.host.set_runtime(original)
        self.load(doc)

        def choose(dialog):
            self.assertIs(dialog.project, project)
            dialog.boxes["v"].setCurrentIndex(dialog.boxes["v"].findData("load"))
            for port, target in (("sense", "readback"), ("duty", "command")):
                dialog.port.setCurrentIndex(next(i for i, (_, k, _, _) in enumerate(dialog.controls) if k == port))
                dialog.target.setCurrentIndex(dialog.target.findData(target))
            dialog.open_frame.click()
            return dialog.result()

        with patch.object(BindingDialog, "exec", choose):
            self.win.configure()
        self.assertEqual(self.ed.doc["workspace"], w)
        path = self.root / "mapped.loop.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.assertTrue(self.win.save())
        self.assertNotIn("999", path.read_text(encoding="utf-8"))
        self.win.new()
        self.load(json.loads(path.read_bytes()))
        self.win.run()
        self.collect()
        self.view.tabs.setCurrentIndex(2)
        self.view.locate(1)
        self.assertEqual(self.view.diagram.runtime.latest("readback").timestamp_ns, 0)
        self.assertGreater(self.view.diagram.runtime.latest("load").timestamp_ns, 0)
        snapshot = self.view.diagram.runtime.snapshot()
        for export in ("circuit", "controls", "record"):
            output = self.root / f"{export}.csv"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")), \
                    patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                self.win.export(export)
                self.collect()
            self.assertTrue(output.exists())
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.root / "devices"), "")):
            self.win.save_project()
        self.assertEqual(project, Project.load(self.root / "devices.vvp.json"))
        self.assertEqual(read_recording(project, output).frame(1), snapshot)
        self.win.open_workspace()
        self.assertEqual(self.win.runtime.snapshot(), snapshot)
        self.assertEqual(self.host.runtime.latest("load").value, 999)

    def test_editor_preserves_schematic_layout_and_rejects_inconsistent_document(self):
        doc = example()
        sheet = ui.Diagram.from_circuit(ui.compile_circuit(doc["circuit"]))
        sheet = sheet.edit("R", replace(sheet.part("R"), x=420, y=390))
        draft = self.root / "sheet.schematic.json"
        sheet.save(draft)
        self.load(doc)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(draft), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.win.pick_circuit()
        self.ed.filter_params.setText("电阻")
        self.ed.param.setText("33")
        path = self.root / "draft.loop.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            self.assertTrue(self.win.save())
        actual = json.loads(path.read_bytes())
        self.win.new()
        self.load(actual)

        def inspect(editor):
            self.assertEqual(editor.sheet.part("R"), replace(sheet.part("R"), value=33))
            self.assertEqual(editor.sheet.wires, sheet.wires)
            self.assertTrue(editor.for_loop)
            return QDialog.Rejected

        with patch.object(SchematicEditor, "exec", inspect):
            self.win.draw_circuit()
        altered = deepcopy(actual)
        altered["circuit"]["elements"][-1]["value"] = 999
        self.load(altered)
        self.assertEqual(self.ed.data(), actual)
        self.ed.replace_part("circuit", doc["circuit"])
        self.assertNotIn("schematic", self.ed.doc)
        editor = SchematicEditor(self.host, lambda *_: None, sheet=sheet)
        with patch.object(ui, "open_loop", return_value=None) as opener:
            editor.open_loop()
            opener.assert_called_once_with(editor, circuit=sheet.model(), sheet=sheet)

    def test_cancel_worker_and_scale_progress_without_overflow(self):
        self.load(example())
        started = Event()
        main = get_ident()

        def delayed(plan, *, cancel, progress):
            self.assertNotEqual(main, get_ident())
            progress(2**60, 2**61)
            started.set()
            cancel.wait(3)
            raise CancelledError()

        with patch.object(ui, "run_loop", delayed):
            self.win.run()
            self.assertTrue(started.wait(3))
            self.win.poll()
            self.assertEqual(self.win.progress.value(), 50)
            self.assertFalse(self.win.split.isEnabled())
            self.win.reject()
            with self.assertRaises(CancelledError):
                self.win.worker.result(timeout=3)
            self.win.poll()
        self.assertIsNone(self.win.current)
        self.assertTrue(self.win.isVisible())
        self.assertTrue(self.win.split.isEnabled())
        self.win.run()
        self.collect()
        self.assertIsNotNone(self.win.current)

    def test_designer_grant_via_host_only_and_explicit_project_change(self):
        self.load(example())
        supplied = Project.from_dict(workspace()["project"])
        self.host.request_capability.return_value = lambda parent, initial: supplied

        def design(dialog):
            dialog.draw()
            self.assertEqual(dialog.project, supplied)
            dialog.boxes["v"].setCurrentIndex(1)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                dialog.change_project(replace(supplied, name="other"))
            self.assertEqual(dialog.project, supplied)
            dialog.apply_frame()
            return dialog.result()

        with patch.object(BindingDialog, "exec", design):
            self.win.configure()
        self.host.request_capability.assert_called_with("designer", "edit_project", 1)
        self.assertEqual(self.ed.doc["workspace"]["targets"], {"v": "load"})

    def test_only_positions_can_change_without_resetting_all_three_mapping_groups(self):
        data = example() | {"workspace": workspace()}
        self.load(data)
        self.win.run()
        self.collect()
        result = self.win.current
        old = result.plan.workspace.project
        moved = replace(old, nodes=(replace(old.nodes[0], x=520, y=190),))
        self.host.request_capability.return_value = lambda parent, project: moved

        def apply(dialog):
            with patch.object(QMessageBox, "question", side_effect=AssertionError("unexpected reset")):
                dialog.draw()
            self.assertIn("布局已更新", dialog.status.text())
            self.assertEqual(dialog.boxes["v"].currentData(), "load")
            self.assertEqual(dialog.control_targets["input_targets"], {"sense": "readback"})
            self.assertEqual(dialog.control_targets["output_targets"], {"duty": "command"})
            dialog.apply_frame()
            return dialog.result()

        with patch.object(BindingDialog, "exec", apply):
            self.win.configure()
        self.assertEqual(self.win.current.plan.workspace.project, moved)
        self.assertIs(self.win.current.analysis, result.analysis)
        self.assertEqual(self.view.binding.runtime_at(0).snapshot(), result.workspace_binding().runtime_at(0).snapshot())
        self.assertTrue(self.win.dirty)
        for changed in (
            replace(moved, name="另一工程"),
            replace(moved, nodes=(replace(moved.nodes[0], kind="变换器"),)),
            replace(moved, nodes=(replace(moved.nodes[0], name="另一设备"),)),
            replace(moved, links=(Link("item", "item", "回环"),)),
            replace(moved, signals=tuple(reversed(moved.signals))),
            replace(moved, signals=(replace(moved.signals[0], name="另一输出"), *moved.signals[1:])),
        ):
            plan = self.win.current.plan
            dialog = BindingDialog(self.win, None, 0, circuit=plan.circuit, program=plan.program,
                                   embedded=plan.workspace)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as confirm:
                dialog.change_project(changed)
                confirm.assert_called_once()
                self.assertEqual(dialog.project, moved)
                self.assertEqual(dialog.boxes["v"].currentData(), "load")
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                dialog.change_project(changed)
                self.assertFalse(any(dialog.control_targets.values()))
                self.assertEqual(dialog.boxes["v"].currentIndex(), 0)
                self.assertFalse(dialog.open_frame.isEnabled())
            dialog.deleteLater()

    def test_minimum_and_large_viewport_long_unicode_labels_and_filter(self):
        doc = example()
        doc["logic"]["name"] = doc["name"] = doc["circuit"]["name"] = "长名称" * 40
        self.load(doc)
        self.win.run()
        self.collect()
        for size in ((780, 520), (1280, 780)):
            self.win.resize(*size)
            for page in range(3):
                self.ed.setCurrentIndex(page)
                self.app.processEvents()
                self.assertFalse(self.win.grab().isNull())
                self.assertEqual(self.win.width(), size[0])
                self.assertGreaterEqual(self.view.plot.height(), self.view.plot.minimumHeight())
                self.assertGreater(self.view.plot.area().height(), 0)
                self.assertLess(self.view.plot.geometry().bottom(), self.view.plot.parentWidget().height())
                self.assertLess(self.win.frame.mapTo(self.win, self.win.frame.rect().bottomRight()).y(), size[1])


class IndependentGridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_clipping_obeys_exact_edges_and_stops_at_last_sample(self):
        grid = (0, 4, 17, 2**60)
        signal = (0, 1, 0, 1)
        self.assertEqual(_clip(grid, signal, 3, 4, True), ((3, 4), (0, 1)))
        self.assertEqual(_clip(grid, signal, 4, 5, True), ((4, 5), (1, 1)))
        self.assertEqual(_clip(grid, signal, 6, 8, True), ((6, 8), (1, 1)))
        self.assertEqual(_clip(grid, signal, 0, 2**60-1, True)[1][-1], 0)
        self.assertEqual(_clip((1, 2), (2, 4), 2, 8, False), ((2,), (4,)))
        self.assertEqual(_clip((1, 2), (2, 4), 3, 8, False), ((), ()))
        self.assertEqual(_clip((0, 10), (0, 1), 3, 7, False), ((3, 7), (.3, .7)))

    def test_shorter_reference_and_rapid_cursor_use_only_primary_times(self):
        plot = Plot()
        self.addCleanup(plot.deleteLater)
        grid = (0, 4, 8, 19, 20, 26, 70)
        plot.bind("gate", grid, [("输出", [0, 1, 1, 0, 1, 0, 0]), ("对照", [0, 2, 0])],
                  "1", held=(0, 1), secondary_times=(2, 3, 20))
        self.assertEqual(plot.curves(50)[:2], (0, 2))
        plot.set_window(19, 1)
        self.assertEqual(plot.curves(50)[:2], (0, 2))
        self.assertEqual(plot.nearest(plot.area().left()), 3)
        self.assertEqual(plot.nearest(plot.area().right()), 4)
        for idx in (0, 4, 1, 5, 6, 2, 6):
            plot.locate(idx)
            self.assertEqual(plot.selected, idx)
            self.assertLessEqual(plot.time_window[0], grid[idx])
            self.assertGreaterEqual(plot.time_window[1], grid[idx])
        self.assertTrue(plot.curves(50)[2][1].isEmpty())
        with self.assertRaises(ValueError):
            plot.bind("bad", grid, [("主", [0]*7), ("对照", [1])], "V", secondary_times=(1, 2))
