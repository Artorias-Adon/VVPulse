"""Schematic graph, strict SI input, round trips and headless interaction."""

import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(ROOT / "simulation")] + sys.path):
    from vvpulse_simulation.circuit import Probe, load_circuit, simulate
    from vvpulse_simulation.schematic_model import Diagram, History, Part, parse_quantity, quantity


def pair():
    sheet = Diagram().add("V", 0, 0).add("R", 250, 0)
    sheet = sheet.connect("V1:p", "R1:p").connect("V1:n", "R1:n")
    return replace(sheet, ground="V1:n", probes=(
        Probe("u", "voltage", p="R1:p", n="R1:n"),
        Probe("i", "current", element="R1"),
    ))


class GraphTests(unittest.TestCase):
    def test_prefixes_round_trip_and_reject_ambiguous_input(self):
        for text, number in (("1u", 1e-6), ("1µ", 1e-6), ("1μ", 1e-6), (".8n", 8e-10),
                             ("+2.4k", 2400), ("-5m", -.005), ("5M", 5e6), ("1.23E-9", 1.23e-9),
                             ("  3 G ", 3e9), ("2.34567890123456p", 2.34567890123456e-12)):
            self.assertEqual(parse_quantity(text), number)
            self.assertEqual(parse_quantity(quantity(number)), number)
        self.assertEqual(quantity(1e-6, "F"), "1 µF")
        self.assertEqual(quantity(1000, "Ω"), "1 kΩ")
        for text in ("1e2k", "4mm", "1Mega", "1U", "5K", "NaN", "inf", "1e999", "1e-999",
                     "0x10", "1_2", "2*3", "1.2.3", "12 kΩ", "5 mA", "", "1+2j"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_quantity(text)

    def test_pasted_units_match_physical_quantity(self):
        for text, unit, number in (
                ("1 µF", "F", 1e-6), ("1uF", "F", 1e-6), ("1u", "F", 1e-6),
                ("10 kΩ", "Ω", 10000), ("5 mΩ", "Ω", .005), ("5 MΩ", "Ω", 5e6),
                ("-4.1e-3 A", "A", -.0041), ("100 mV", "V", .1), ("1 μH", "H", 1e-6)):
            self.assertEqual(parse_quantity(text, unit=unit), number)
            self.assertEqual(parse_quantity(quantity(number, unit), unit=unit), number)
        for text in ("10 kΩ", "1A", "3 µH", "4 µFF", "1 µF V", "1e3uF", "1mV"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "单位应为 F"):
                parse_quantity(text, unit="F")

    def test_node_membership_recomputed_after_each_cut(self):
        sheet = pair().add("R", 500, 0)
        sheet = sheet.connect("R1:n", "R2:n").connect("R1:p", "R2:p")
        sheet = sheet.label("R2:p", "sense")
        self.assertEqual(sheet.nets()["V1:p"], "sense")
        self.assertEqual(len(sheet.compile().nodes), 2)
        cut = sheet.cut(3)
        self.assertNotEqual(cut.nets()["R1:p"], cut.nets()["R2:p"])
        self.assertEqual(cut.nets()["R2:p"], "sense")
        self.assertEqual(cut.ground, "V1:n")
        with self.assertRaisesRegex(ValueError, "未接线"):
            cut.compile()
        moved = cut.edit("R2", replace(cut.part("R2"), x=0, y=0))
        self.assertEqual(cut.nets(), moved.nets())
        # Placing a part atop another never creates a wire.
        with self.assertRaisesRegex(ValueError, "未接线"):
            moved.compile()
        self.assertEqual(cut.connect("R1:p", "R2:p").compile(), sheet.compile())

    def test_rename_and_cascade_removal(self):
        sheet = pair().label("V1:p", "line")
        sheet = sheet.edit("V1", replace(sheet.part("V1"), id="source"))
        sheet = sheet.edit("R1", replace(sheet.part("R1"), id="load"))
        self.assertEqual(sheet.ground, "source:n")
        self.assertEqual(sheet.labels, (("source:p", "line"),))
        self.assertEqual(sheet.probes[0].p, "load:p")
        self.assertEqual(sheet.probes[1].element, "load")
        self.assertAlmostEqual(simulate(sheet.compile(), [0, 10]).values["i"][0], .001)
        removed = sheet.remove("load")
        self.assertEqual((removed.wires, removed.probes), ((), ()))
        self.assertIsNone(removed.remove("source").ground)

    def test_shorts_invalid_nets_and_stale_references(self):
        sheet = pair()
        with self.assertRaisesRegex(ValueError, "同一电气节点"):
            sheet.connect("V1:p", "R1:n")
        with self.assertRaises(ValueError):
            sheet.connect("R1:p", "V1:p")
        with self.assertRaises(ValueError):
            sheet.label("V1:p", "bus").label("V1:n", "bus")
        with self.assertRaises(ValueError):
            replace(sheet, probes=(Probe("v", "voltage", p="V1:p", n="R1:p"),))
        with self.assertRaises(ValueError):
            replace(sheet, probes=(Probe("i", "current", element="missing"),))
        with self.assertRaisesRegex(ValueError, "参考地"):
            replace(sheet, ground=None).compile()
        with self.assertRaisesRegex(ValueError, "探针"):
            replace(sheet, probes=()).compile()
        with self.assertRaises(ValueError):
            sheet.edit("R1", replace(sheet.part("R1"), value=-1))
        with self.assertRaises(ValueError):
            Part("S", "S", 0, 0, ron=5, roff=1, channel="gate")

    def test_history_and_drafts_can_include_unfinished_circuits(self):
        history = History(pair())
        history.apply(history.current.cut(0))
        history.undo()
        self.assertFalse(history.dirty)
        history.redo()
        self.assertTrue(history.dirty)
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "layout.schematic.json"
            sheet = history.current
            sheet.save(file)
            self.assertEqual(Diagram.load(file), sheet)
            with self.assertRaises(FileExistsError):
                sheet.save(file)
            with self.assertRaises(ValueError):
                sheet.save(file, runnable=True)
            for update in ({"script": "text"}, {"ground": "unknown:n"}, {"parts": [42]},
                           {"wires": [["ghost:p", "ghost:n"]]}, {"labels": [[]]}):
                file.write_text(json.dumps({**self._draft(sheet), **update}), "utf-8")
                with self.assertRaises(ValueError):
                    Diagram.load(file)
            file.write_text('{"schema":1,"schema":2}', "utf-8")
            with self.assertRaises(ValueError):
                Diagram.load(file)

    def _draft(self, sheet):
        from dataclasses import asdict
        from vvpulse_simulation.schematic_model import SCHEMA
        return {"schema": SCHEMA, **asdict(sheet)}

    def test_import_layout_export_and_compare_waveforms(self):
        with patch.object(sys, "path", [str(ROOT / "teaching")] + sys.path):
            from vvpulse_teaching import export_buck, export_circuit, export_synthetic
        from vvpulse_simulation.circuit_io import read_record

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            export_circuit(root / "rc.circuit.json")
            export_synthetic(root / "rc.csv")
            export_buck(root / "step")
            for base in (root / "rc", root / "step" / "buck"):
                path = base.with_suffix(".circuit.json")
                source = load_circuit(path)
                sheet = Diagram.load(path)
                self.assertEqual(len({(p.x, p.y) for p in sheet.parts}), len(source.elements))
                model = base.with_suffix(".second.circuit.json")
                sheet.save(model, runnable=True)
                result = load_circuit(model)
                self.assertEqual(result.elements, source.elements)
                self.assertEqual(result.probes, source.probes)
                self.assertEqual(result.ground, source.ground)
                self.assertEqual(result.nodes, source.nodes)
                drive = read_record(result, base.with_suffix(".csv"))
                before = simulate(source, drive.times_ns[:80], {k: v[:80] for k, v in drive.drives.items()})
                after = simulate(result, drive.times_ns[:80], {k: v[:80] for k, v in drive.drives.items()})
                for key, values in before.values.items():
                    for a, b in zip(values, after.values[key], strict=True):
                        self.assertAlmostEqual(a, b, places=8)


class SurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from vvpulse_simulation.schematic import SchematicEditor
        self.callback = Mock(return_value=None)
        self.editor = SchematicEditor(None, self.callback)
        self.editor.resize(960, 550)
        self.editor.show()
        self.app.processEvents()
        self.addCleanup(self.editor.deleteLater)
        self.addCleanup(self.editor.hide)

    def click(self, point):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        canvas = self.editor.canvas
        QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, canvas.screen(point))
        self.app.processEvents()

    def test_draw_connect_probe_cut_and_run_again(self):
        from PySide6.QtCore import QPointF
        e = self.editor

        def pin(name):
            self.click(e.canvas.terminals[name][0])

        for key, x in (("V", -140), ("R", 140)):
            e.tools[key].click()
            self.click(QPointF(x, 0))
            e.rotate_button.click()
        for side in ("p", "n"):
            pin("V1:" + side)
            pin("R1:" + side)
        e.tools["ground"].click()
        pin("V1:n")
        e.tools["voltage"].click()
        pin("R1:p")
        pin("R1:n")
        e.tools["current"].click()
        self.click(QPointF(140, 0))
        self.assertEqual(len(e.sheet.probes), 2)
        self.assertEqual(len(e.sheet.wires), 2)
        self.assertEqual(e.sheet.ground, "V1:n")
        self.assertIn("检查通过", e.diagnostics.text())
        e.run()
        self.assertTrue(e.isVisible())
        first = e.sheet
        self.callback.assert_called_once_with(e, first.compile())
        e.select(("wire", 1))
        e.delete_button.click()
        self.assertIn("未接线", e.diagnostics.text())
        e.undo_button.click()
        self.assertEqual(e.sheet, first)
        e.run()
        self.assertEqual(self.callback.call_count, 2)
        e.canvas.fit()
        self.assertFalse(e.grab().isNull())

    def test_close_preview_edit_and_solve_again(self):
        from vvpulse_simulation.circuit_ui import Preview, RunConfig, run_circuit
        e = self.editor
        e.run_callback = run_circuit
        e._change(pair(), ("part", "R1"))
        currents = []

        def start(settings):
            settings.accept()
            return settings.result()

        def finish(preview):
            preview.worker.result(timeout=5)
            preview.poll()
            currents.append(preview.analysis.trace.values["i"][0])
            preview.reject()
            return preview.result()

        with patch.object(RunConfig, "exec", start), patch.object(Preview, "exec", finish):
            e.run()
            self.assertTrue(e.isVisible())
            e._change(e.sheet.edit("R1", replace(e.sheet.part("R1"), value=2000)), ("part", "R1"))
            e.run()
            self.assertTrue(e.isVisible())
        self.assertAlmostEqual(currents[0], .001)
        self.assertAlmostEqual(currents[1], .0005)

    def test_device_fields_rotation_and_loss_guard(self):
        from PySide6.QtCore import QTimer
        e = self.editor
        e._change(e.sheet.add("C", 0, 0), ("part", "C1"))

        def complete():
            dialog = self.app.activeModalWidget()
            dialog.fields["value"].setText("1 µF")
            dialog.fields["initial"].setText("250mV")
            dialog.accept()

        QTimer.singleShot(0, complete)
        e.edit_button.click()
        self.assertEqual(e.sheet.part("C1").initial, .25)
        self.assertEqual(e.sheet.part("C1").value, 1e-6)
        e.rotate_button.click()
        self.assertEqual(e.sheet.part("C1").turns, 1)
        with patch("vvpulse_simulation.schematic._ask", return_value=None):
            e.reject()
            e.new()
        self.assertTrue(e.isVisible())
        self.assertEqual(len(e.sheet.parts), 1)
