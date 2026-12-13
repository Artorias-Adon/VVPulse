"""Synthetic simulation-to-project mappings, without stored user files."""

import json
import os
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from concurrent.futures import CancelledError
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox
from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal
from vvpulse.studio import MainWindow

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(PLUGINS / n) for n in ("simulation", "recordings", "teaching")] + sys.path):
    from vvpulse_recordings.recording import read_recording
    from vvpulse_simulation.binding import Binding
    from vvpulse_simulation.binding_ui import BindingDialog, map_to_project
    from vvpulse_simulation.circuit import compile_circuit, simulate
    from vvpulse_simulation.circuit_io import Analysis, Record
    from vvpulse_simulation.circuit_ui import Preview
    from vvpulse_simulation.schematic import SchematicEditor
    from vvpulse_teaching import export_buck


def analysis(n=3, synthetic=True):
    circuit = compile_circuit({
        "schema": "vvpulse.circuit/1", "name": "计算", "ground": "g", "nodes": ["g", "p"],
        "elements": [
            {"id": "source", "kind": "V", "p": "p", "n": "g", "channel": "input"},
            {"id": "load", "kind": "R", "p": "p", "n": "g", "value": 2},
        ],
        "probes": [
            {"id": "v", "kind": "voltage", "p": "p", "n": "g"},
            {"id": "rev", "kind": "voltage", "p": "g", "n": "p"},
            {"id": "i", "kind": "current", "element": "load"},
        ],
    })
    times = tuple(range(10, 10 + n * 3, 3))
    drives = {"input": [float(i * 2) for i in range(n)]}
    record = Record(times, drives, {"v": [999.0] * n}, 1, synthetic=synthetic)
    return Analysis(circuit, record, simulate(circuit, times, drives, measured=record.measured), 1)


def project():
    return Project("目标", (Node("a", "元件", 1, 2), Node("b", "仪表", 3, 4)), (Link("a", "b"),), (
        Signal("v", "a", "电压", "V"), Signal("current", "b", "电流", "A"),
        Signal("gain", "a", "未指定"), Signal("mv", "a", "电压", "mV"),
    ))


class BindingTests(unittest.TestCase):
    def test_saved_mapping_requires_unchanged_structure_not_identical_drive(self):
        data = analysis()
        target = project()
        mapping = Binding.create(data, target, {"v": "v", "i": "current"})
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pair.binding.json"
            mapping.save(path)
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                mapping.save(path)
            self.assertEqual(path.read_bytes(), before)
            doc = json.loads(before)
            self.assertEqual(set(doc), {"schema", "project_sha256", "circuit_sha256", "targets"})
            self.assertEqual(doc["targets"], dict(mapping.pairs))
            self.assertNotIn(target.name, before.decode())
            reloaded = Binding.load(path, analysis(5, synthetic=False), target)
            self.assertEqual(reloaded.pairs, mapping.pairs)
            self.assertEqual(reloaded.runtime_at(4).latest("v"), Sample("v", 8, 22, "simulation"))
            for changed in (replace(target, links=()), replace(target, name="另一个工程"),
                            replace(target, signals=(replace(target.signals[0], node="b"), *target.signals[1:]))):
                with self.assertRaisesRegex(ValueError, "目标工程"):
                    Binding.load(path, data, changed)
            circuit = data.circuit
            probes = (replace(circuit.probes[0], p="g", n="p"), *circuit.probes[1:])
            parts = (circuit.elements[0], replace(circuit.elements[1], value=3))
            for changed in (replace(circuit, probes=probes), replace(circuit, elements=parts)):
                with self.assertRaisesRegex(ValueError, "电路或探针"):
                    Binding.load(path, replace(data, circuit=changed), target)

    def test_mapping_file_rejects_malformed_or_ambiguous_assignments(self):
        data = analysis()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.binding.json"
            mapping = Binding.create(data, project(), {"v": "v"})
            mapping.save(path)
            doc = json.loads(path.read_bytes())
            for targets in ([], {}, {"v": "current"}, {"v": "v", "rev": "v"}, {"v": 1},
                            {"v": "x" * 257}, {"v": "a/b"}, {"v": "a\\b"}, {"z": "v"},
                            {str(n): "v" for n in range(17)}):
                path.write_text(json.dumps(dict(doc, targets=targets)), encoding="utf-8")
                with self.subTest(targets=targets), self.assertRaises(ValueError):
                    Binding.load(path, data, project())
            for bad in (json.dumps(dict(doc, schema="vvpulse.binding/2")), json.dumps(dict(doc, path="ignored")),
                        json.dumps(doc).replace('"v": "v"', '"v": "v", "v": "v"'),
                        "[" * 2000, " " * 32769 + json.dumps(doc), "[]"):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    Binding.load(path, data, project())
            with self.assertRaises(ValueError):
                mapping.save(path.with_name("project.vvp.json"))

    def test_formula_prefix_blocks_only_export(self):
        data = analysis()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "simulation.csv"
            for prefix in ("=", "+", "-", "@", "\t", "\r", "\n", "  =", "\ufeff＋", "＠", "－", "＝"):
                with self.subTest(prefix=prefix):
                    key = prefix + "volts"
                    target = replace(project(), signals=(Signal(key, "a", "电压", "V"),))
                    binding = Binding.create(data, target, {"v": key})
                    self.assertEqual(binding.runtime_at(1).latest(key).signal, key)
                    with self.assertRaisesRegex(ValueError, "电子表格"):
                        binding.export(path)
                    self.assertFalse(path.exists())
            target = replace(project(), signals=(Signal("V+", "a", "电压", "V"),))
            Binding.create(data, target, {"v": "V+"}).export(path)
            self.assertEqual(read_recording(target, path).frame(1)["V+"].value, 2)

    def test_selection_and_units(self):
        data = analysis()
        for assignments in ({}, {"bad": "v"}, {"v": "unknown"}, {"v": "gain"}, {"i": "v"},
                            {"v": "mv"}, {"i": "mv"}, {"v": "v", "rev": "v"}):
            with self.subTest(selection=assignments), self.assertRaises(ValueError):
                Binding.create(data, project(), assignments)
        binding = Binding.create(data, project(), {"v": "v", "i": "current"})
        for index in (-1, 3, True):
            with self.assertRaises(ValueError):
                binding.runtime_at(index)
        result = binding.runtime_at(1)
        self.assertEqual(result.mode, "simulation")
        self.assertEqual(result.project, project())
        self.assertEqual(result.latest("v"), Sample("v", 2, 13, "simulation_synthetic"))
        self.assertEqual(result.latest("current").value, 1)
        self.assertIsNone(result.latest("gain"))
        self.assertEqual(Binding.create(analysis(synthetic=False), project(), {"v": "v"}).quality, "simulation")

    def test_roundtrip_all_instants_and_no_overwrite(self):
        binding = Binding.create(analysis(), project(), {"v": "v", "i": "current"})
        with TemporaryDirectory() as directory:
            path = Path(directory) / "result.csv"
            binding.export(path)
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                binding.export(path)
            self.assertEqual(before, path.read_bytes())
            result = read_recording(binding.project, path)
            self.assertEqual(result.times, binding.analysis.trace.times_ns)
            for index in range(3):
                self.assertEqual(result.frame(index), binding.runtime_at(index).snapshot())

    def test_recording_limit_preserves_full_frame_and_cancel(self):
        binding = Binding.create(analysis(50_001), project(), {"v": "v", "i": "current"})
        with TemporaryDirectory() as directory:
            path = Path(directory) / "result.csv"
            with self.assertRaisesRegex(ValueError, "100000"):
                binding.export(path)
            self.assertFalse(path.exists())
            self.assertEqual(binding.runtime_at(50_000).latest("current").value, 50_000)
            small = Binding.create(analysis(), project(), {"i": "current"})
            cancel = Event()
            with patch.object(cancel, "is_set", side_effect=path.exists):
                with self.assertRaises(CancelledError):
                    small.export(path, cancel=cancel)
            self.assertFalse(path.exists())


class BindingDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.current = Runtime(project())
        self.current.apply([Sample("gain", True, 99), Sample("v", 999, 99)])
        self.host = MainWindow(self.current, providers=[])
        self.addCleanup(self.dispose)

    def dispose(self):
        self.host.close()
        self.host.deleteLater()
        QCoreApplication.sendPostedEvents(self.host, QEvent.DeferredDelete)

    def test_nested_parent_chain_and_explicit_targets(self):
        editor = QDialog(self.host)
        editor.runtime = Runtime(Project("不能使用", (), (), ()))
        preview = QDialog(editor)
        window = BindingDialog(preview, analysis(), 1)
        self.assertIs(window.workspace, self.current.project)
        self.assertFalse(window.open_frame.isEnabled())
        self.assertEqual(window.boxes["v"].count(), 2)
        window.boxes["v"].setCurrentIndex(1)
        self.assertTrue(window.open_frame.isEnabled())
        window.boxes["rev"].setCurrentIndex(1)
        self.assertFalse(window.open_frame.isEnabled())
        window.boxes["v"].setCurrentIndex(0)
        window.open_frame.click()
        self.assertEqual(window.mapped.latest("v").value, -2)
        self.assertIsNone(window.mapped.latest("gain"))
        self.assertEqual(self.current.latest("v").value, 999)
        self.assertIs(self.host.runtime, self.current)

    def test_formula_prefix_keeps_frame_available(self):
        window = BindingDialog(self.host, analysis(), 1)
        window.set_project(replace(project(), signals=(Signal("=v", "a", "电压", "V"),)))
        window.boxes["v"].setCurrentIndex(1)
        self.assertFalse(window.export.isEnabled())
        self.assertIn("电子表格", window.status.text())
        window.open_frame.click()
        self.assertEqual(window.mapped.latest("=v").value, 2)

    def test_mapping_confirm_or_preserve_existing_selection(self):
        window = BindingDialog(self.host, analysis(), 1)
        self.assertFalse(window.save_button.isEnabled())
        window.boxes["i"].setCurrentIndex(1)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "plan.binding.json"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                window.save_mapping()
            self.assertTrue(path.is_file())
            window.boxes["i"].setCurrentIndex(0)
            window.boxes["v"].setCurrentIndex(1)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                with patch.object(QMessageBox, "exec", return_value=QMessageBox.No):
                    window.load_mapping()
                self.assertEqual(window.selection().pairs, (("v", "v"),))
                with patch.object(QMessageBox, "exec", return_value=QMessageBox.Yes):
                    window.load_mapping()
                self.assertEqual(window.selection().pairs, (("i", "current"),))
                path.write_bytes(b"{}")
                with patch.object(QMessageBox, "exec") as confirm:
                    window.load_mapping()
                    confirm.assert_not_called()
                self.assertEqual(window.selection().pairs, (("i", "current"),))
            self.assertIsNone(window.mapped)
            self.assertEqual(self.current.latest("v").value, 999)

    def test_buck_schematic_to_studio_and_recording(self):
        index = 19_990
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "buck-lab"
            export_buck(folder)
            record = Path(directory) / "mapped.csv"

            def assign(dialog):
                self.assertIs(dialog.workspace, self.current.project)
                self.assertEqual(dialog.index, index)
                for key, target in (("v", "v"), ("i", "current")):
                    box = dialog.boxes[key]
                    box.setCurrentIndex(box.findData(target))
                with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
                        patch.object(QFileDialog, "getSaveFileName", return_value=(str(record), "")):
                    dialog.save()
                dialog.future.result(timeout=30)
                dialog.collect()
                dialog.apply_frame()
                return dialog.result()

            def run(parent, circuit):
                preview = Preview(parent, circuit, folder / "buck.csv", substeps=8)
                try:
                    preview.worker.result(timeout=30)
                    preview.poll()
                    self.assertEqual(preview.analysis.substeps, 8)
                    self.assertEqual(preview.table.model().rowCount(), 20_001)
                    preview.table.selectRow(index)
                    with patch.object(BindingDialog, "exec", new=assign):
                        preview.map_frame()
                    self.assertEqual(preview.result(), QDialog.Accepted)
                    return preview.snapshot()
                finally:
                    preview.stop_work()

            editor = SchematicEditor(self.host, run)
            with patch.object(QMessageBox, "exec", side_effect=AssertionError("Unexpected modal prompt")):
                path = folder / "buck.circuit.json"
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                    editor.load()
                editor.run()
            mapped = editor.runtime
            self.assertIs(mapped.project, self.current.project)
            self.assertEqual(mapped.mode, "simulation")
            self.assertEqual(set(mapped.snapshot()), {"v", "current"})
            self.assertEqual(mapped.latest("v").timestamp_ns, index * 1000)
            self.assertEqual(mapped.latest("v").quality, "simulation_synthetic")
            self.assertEqual(self.current.latest("v").value, 999)
            replay = read_recording(self.current.project, record)
            self.assertEqual(len(replay.times), 20_001)
            self.assertEqual(sum(map(len, replay.samples.values())), 40_002)
            self.assertEqual(replay.frame(index), mapped.snapshot())

    def test_change_project_forgets_choices_and_cancel(self):
        window = BindingDialog(self.host, analysis(), 0)
        window.boxes["i"].setCurrentIndex(1)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "model.vvp.json"
            project().save(path)
            before = path.read_bytes()
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                window.choose()
            self.assertFalse(window.open_frame.isEnabled())
            self.assertEqual(path.read_bytes(), before)
        with patch.object(QDialog, "exec", return_value=QDialog.Rejected):
            self.assertIsNone(map_to_project(self.host, analysis(), 1))
        self.assertIs(self.host.runtime, self.current)
