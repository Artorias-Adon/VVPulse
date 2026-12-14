"""Synthetic layout, routing, Designer capability and recording readouts."""

from dataclasses import replace
from itertools import combinations
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal
from vvpulse.diagram import Diagram
from vvpulse.routing import label_position, routes
from vvpulse.sdk import Plugin, PluginError
from vvpulse.studio import MainWindow

ROOT = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(ROOT / p) for p in ("designer", "recordings", "simulation", "logic")] + sys.path):
    from vvpulse_designer import edit_project, provider
    from vvpulse_designer.model import Design, layout_positions
    from vvpulse_designer.preview import Editor
    from vvpulse_logic import provider as logic
    from vvpulse_recordings.preview import Preview
    from vvpulse_recordings.recording import Recording
    from vvpulse_simulation.binding_ui import BindingDialog
    from vvpulse_simulation.loop_ui import LoopDialog


def graph():
    return Project(
        "多个连通分量", tuple(Node(k, "设备" + k, 55, 55) for k in "abcdefghijk"),
        tuple(Link(a, b, a+b) for a, b in ("ab", "bc", "cd", "de", "eb", "bb", "fg", "gf", "fh", "fi")),
        (Signal("duty", "b", "占空比", "1"), Signal("v", "a", "电压", "V")),
    )


class LayoutTests(unittest.TestCase):
    def test_deterministic_disjoint_components_isolated_devices_and_single_undo_step(self):
        source = graph()
        design = Design(source)
        self.assertEqual(design.project, source)
        design.arrange()
        placed = design.project
        self.assertTrue(design.dirty)
        for a, b in combinations(placed.nodes, 2):
            self.assertTrue(abs(a.x-b.x) > 170 or abs(a.y-b.y) > 80)
        self.assertEqual(placed.links, source.links)
        self.assertEqual(placed.signals, source.signals)
        self.assertEqual([n.id for n in placed.nodes], [n.id for n in source.nodes])
        self.assertEqual(layout_positions(placed), layout_positions(source))
        design.arrange()
        self.assertEqual(len(design.undo_stack), 1)
        design.undo()
        self.assertEqual(design.project, source)
        design.redo()
        self.assertEqual(design.project, placed)
        self.assertEqual(graph(), source)
        self.assertEqual(layout_positions(Project("空", (), (), ())), {})

    def test_large_cycle_and_fan_out_are_iterative_and_fold_to_bounded_rows(self):
        n = 4096
        nodes = tuple(Node(str(i), str(i), 0, 0) for i in range(n))
        chain = Project("闭环", nodes, tuple(Link(str(i), str((i+1) % n)) for i in range(n)), ())
        fan = replace(chain, links=tuple(Link("0", str(i)) for i in range(1, n)))
        for project in (chain, fan):
            design = Design(project)
            design.arrange()
            positions = {(item.x, item.y) for item in design.project.nodes}
            self.assertEqual(len(positions), n)
            self.assertLess(max(x for x, _ in positions), 300*70)
            self.assertLess(max(y for _, y in positions), 180*70)
        self.assertEqual(sum(1 for _ in routes(replace(chain, nodes=tuple(
            replace(node, x=i*300) for i, node in enumerate(nodes)
        )))), n)

    def test_collinear_obstacle_parallel_and_self_links(self):
        nodes = tuple(Node(k, k, 300*i, 0) for i, k in enumerate("abc"))
        graph = Project("三台设备", nodes, tuple(Link(a, b, a+b) for a, b in
                        ("ac", "ca", "ab", "ab", "ba", "cc", "cc")), ())
        first, second, forward, parallel, reverse, self_a, self_b = list(routes(graph))
        self.assertNotEqual(first, second[::-1])
        self.assertEqual(len({forward, parallel, reverse[::-1]}), 3)
        self.assertNotEqual(self_a, self_b)
        for path in (first, second):
            self.assertGreater(len(path), 2)
            for a, b in zip(path, path[1:]):
                self.assertTrue(a[0] == b[0] or a[1] == b[1])
                self.assertTrue(max(a[0], b[0]) < 215 or min(a[0], b[0]) > 385 or
                                max(a[1], b[1]) < -40 or min(a[1], b[1]) > 40)
            pos, width = label_position(path)
            self.assertGreater(width, 0)
            self.assertGreater(abs(pos[1]), 40)
        self.assertEqual(list(routes(graph)), list(routes(graph)))


class EditorIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.load = Mock(return_value=provider)
        self.runtime = Runtime(graph())
        self.runtime.apply([Sample("duty", .25, 0)])
        self.host = MainWindow(self.runtime, providers=[
            Plugin("designer", "Designer", self.load), Plugin("logic", "Logic", lambda: logic)])
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.addCleanup(self.host.deleteLater)

    def test_sdk_denial_and_cancel_edit_save_then_apply_preserve_original_runtime(self):
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            self.assertIsNone(self.host.request_capability("designer", "edit_project", 1))
        self.load.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            edit = self.host.request_capability("designer", "edit_project", 1)
        self.load.assert_called_once_with()

        def cancel(dialog):
            self.assertTrue(dialog.embedded)
            self.assertEqual(dialog.design.project, graph())
            self.assertIsNot(dialog.design.project, self.runtime.project)
            dialog.layout_button.click()
            with patch("vvpulse_designer.preview._message", return_value="放弃修改"):
                dialog.reject()
            return dialog.result()

        with patch.object(Editor, "exec", cancel):
            self.assertIsNone(edit(self.host, graph()))
        with TemporaryDirectory() as folder:
            target = Path(folder) / "copy.vvp.json"

            def apply(dialog):
                dialog.design.rename("副本")
                dialog.arrange()
                dialog.resize(750, 460)
                dialog.show()
                self.app.processEvents()
                self.assertLessEqual(dialog.minimumSizeHint().width(), 750)
                self.assertFalse(dialog.grab().isNull())
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                    self.assertTrue(dialog.save_as())
                dialog.apply_button.click()
                return dialog.result()

            with patch.object(Editor, "exec", apply):
                changed = edit(self.host, graph())
                self.assertEqual(changed, Project.load(target))
                self.assertEqual(changed.name, "副本")
        self.assertIs(self.host.runtime, self.runtime)
        self.assertEqual(self.runtime.project, graph())
        self.assertEqual(self.runtime.latest("duty").value, .25)
        self.host.access.tighten("view")
        with self.assertRaises(PluginError):
            edit(self.host, None)

    def test_no_implicit_application_even_if_dialog_result_was_injected(self):
        with patch.object(Editor, "exec", return_value=1):
            self.assertIsNone(edit_project(self.host))

    def test_dragging_unrelated_obstacle_reroutes_wires_and_undo_restores_path(self):
        nodes = tuple(Node(k, k, i*300, 0) for i, k in enumerate("abc"))
        editor = Editor(self.host, Project("中间设备", nodes, (Link("a", "c", "信号"),), ()))
        original = editor.canvas.wires[0].path.path()
        self.assertGreater(original.elementCount(), 2)
        editor.canvas.cards["b"].setPos(300, 180)
        editor._move("b", 300, 180)
        self.assertEqual(editor.canvas.wires[0].path.path().elementCount(), 2)
        editor.undo()
        self.assertEqual(editor.canvas.wires[0].path.path(), original)
        editor.redo()
        self.assertEqual(editor.canvas.wires[0].path.path().elementCount(), 2)

    def test_simulation_uses_actual_sdk_and_applies_mapped_frame(self):
        win = LoopDialog(self.host)
        model = dict(schema="vvpulse.circuit/1", name="直流源", ground="g", nodes=["g", "n"],
                     elements=[dict(id="V", kind="V", p="n", n="g", channel="u")],
                     probes=[dict(id="probe", kind="voltage", p="n", n="g")])
        program = dict(schema="vvpulse.logic/2", sample_ns=100_000, inputs=["ref"], outputs=["command"],
                       input_units={"ref": "V"}, output_units={"command": "V"},
                       nodes=[dict(id="command", op="clamp", args=["ref"], min=0, max=10)])
        win.editor.replace_part("circuit", model)
        win.editor.replace_part("logic", program)
        win.editor.doc["inputs"]["ref"] = {"value": 3}
        win.editor.doc["drives"]["u"] = {"output": "command"}

        def arrange(editor):
            editor.layout_button.click()
            editor.apply_button.click()
            return editor.result()

        def configure(dialog):
            dialog.draw()
            self.assertNotEqual(dialog.project.nodes, graph().nodes)
            box = dialog.boxes["probe"]
            box.setCurrentIndex(box.findData("v"))
            dialog.open_frame.click()
            return dialog.result()

        with patch.object(Editor, "exec", arrange), patch.object(BindingDialog, "exec", configure), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            win.configure()
            win.run()
            win.worker.result(timeout=8)
            win.poll()
        self.assertEqual(win.view.binding.runtime_at(0).latest("v").value, 3)
        self.assertEqual(self.runtime.snapshot(), {"duty": Sample("duty", .25, 0)})

    def test_unit_one_kept_in_project_and_csv_model_but_hidden_in_readings(self):
        view = Diagram(self.runtime, self.host)
        self.assertEqual(view.cards["b"].reading, "0.25")
        self.assertNotIn("0.25 1", view.cards["b"].toolTip())
        self.assertIn("未采样", view.cards["a"].reading)
        recording = Recording(graph(), (0,), {"duty": [Sample("duty", .25, 0)]})
        dialog = Preview(self.host, recording)
        dialog.tracks.select("b")
        self.assertNotIn("0.25 1", dialog.tracks.data(dialog.tracks.index(0, 0)))
        self.assertEqual(dialog.diagram.cards["b"].reading, "0.25")
        self.assertEqual(recording.project.signals[0].unit, "1")
