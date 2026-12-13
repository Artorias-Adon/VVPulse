"""Check Teaching's standalone exports against the actual reader contracts."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vvpulse.core import Project

ROOT = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(ROOT / name) for name in (
    "teaching", "simulation", "logic", "recordings",
)] + sys.path):
    import vvpulse_teaching as teaching


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_exports_never_replace_files(self):
        for _, filename, export, _ in teaching.EXPORTS:
            with self.subTest(filename=filename):
                path = self.folder / filename
                path.write_bytes(b"existing")
                with self.assertRaises(FileExistsError):
                    export(path)
                self.assertEqual(path.read_bytes(), b"existing")

    def test_waveform_drives_circuit(self):
        with patch.object(sys, "path", [str(ROOT / "simulation")] + sys.path):
            from vvpulse_simulation.circuit import load_circuit, simulate
            from vvpulse_simulation.circuit_io import read_record

        data = self.folder / "wave.csv"
        model = self.folder / "circuit.json"
        teaching.export_synthetic(data)
        teaching.export_circuit(model)
        circuit = load_circuit(model)
        self.assertEqual(circuit.channels, ("input_v",))
        record = read_record(circuit, data)
        trace = simulate(circuit, record.times_ns, record.drives, measured=record.measured)
        self.assertEqual(len(trace.times_ns), 81)
        self.assertEqual(set(trace.values), {"v", "i"})
        self.assertTrue(1.7 < trace.values["v"][10] < 2)
        self.assertAlmostEqual(trace.values["i"][10], (3 - trace.values["v"][10]) / 1000)
        self.assertIn("v", trace.rmse)

    def test_recording_matches_all_signals_and_snapshot(self):
        with patch.object(sys, "path", [str(ROOT / "recordings")] + sys.path):
            from vvpulse_recordings.recording import read_recording

        path = self.folder / "saved.vvp.json"
        rows = self.folder / "rows.csv"
        teaching.export_project(path)
        teaching.export_recording(rows)
        project = Project.load(path)
        source = teaching.bench()
        self.assertEqual(source.project, project)
        recording = read_recording(project, rows)
        self.assertEqual(recording.times, tuple(ms * 1_000_000 for ms in range(81)))
        self.assertEqual(recording.frame(10), source.snapshot())
        self.assertEqual(
            {sample.quality for channel in recording.samples.values() for sample in channel},
            {"simulation_synthetic"},
        )
        self.assertEqual(recording.frame(80)["elapsed_ms"].value, 80)
        self.assertEqual(sum(map(len, recording.samples.values())), 81 * len(project.signals))

    def test_logic_inputs_match_bench(self):
        with patch.object(sys, "path", [str(ROOT / "logic")] + sys.path):
            from vvpulse_logic.compiler import compile_graph, read_json

        graph = self.folder / "pulse.logic.json"
        inputs = self.folder / "inputs.json"
        teaching.export_logic(graph)
        teaching.export_inputs(inputs)
        result = compile_graph(read_json(graph)).run(read_json(inputs))
        expected = 3 - teaching.bench().latest("output_v").value
        self.assertAlmostEqual(result["drop_v"], expected)
        self.assertAlmostEqual(result["current_a"], expected / 1000)

    def test_export_picker_and_cancel(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QFileDialog, QPushButton

        app = QApplication.instance() or QApplication([])
        paths = []

        def choose(dialog):
            formats = dialog.findChild(QComboBox)
            button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "保存到新文件…")
            self.assertEqual(formats.count(), 6)
            for index, (_, name, _, _) in enumerate(teaching.EXPORTS):
                formats.setCurrentIndex(index)
                path = self.folder / name
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                    button.click()
                self.assertTrue(path.is_file())
                paths.append(path)
            with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
                button.click()
            return QDialog.Rejected

        with patch.object(QDialog, "exec", choose):
            self.assertIsNone(teaching.provider.open(None))
        app.processEvents()
        self.assertEqual(set(paths), set(self.folder.iterdir()))
