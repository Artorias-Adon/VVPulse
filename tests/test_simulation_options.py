"""Reproducible circuit options, file compatibility and Qt handoff."""

import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    import vvpulse_simulation as simulation
    from vvpulse_simulation import circuit_io as io
    from vvpulse_simulation.circuit import compile_circuit
    from vvpulse_simulation.excitation import Excitation, Wave
    from vvpulse_simulation.model import read_csv, simulate


def network():
    return {
        "schema": "vvpulse.circuit/1", "name": "RC", "ground": "g", "nodes": ["g", "u", "x"],
        "elements": [
            {"id": "V", "kind": "V", "p": "u", "n": "g", "channel": "input_v"},
            {"id": "R", "kind": "R", "p": "u", "n": "x", "value": 1000},
            {"id": "C", "kind": "C", "p": "x", "n": "g", "value": 1e-6},
        ],
        "probes": [{"id": "v", "kind": "voltage", "p": "x", "n": "g"},
                   {"id": "i", "kind": "current", "element": "R"}],
    }


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.csv = Path(temp.name) / "source.csv"
        self.trace = self.csv.with_name("trace.csv")
        self.model = self.csv.with_name("model.circuit.json")
        self.model.write_text(json.dumps(network()), "utf-8")
        self.circuit = compile_circuit(network())
        self.csv.write_text("time_s,input_v,measured_v\n0,1,0\n0.001,1,0.63\n0.0011,0,0.67\n", "utf-8")


class OptionTests(Files):
    def test_cli_and_replay_use_effective_method_and_keep_measured_grid(self):
        def run(*args, status=0):
            proc = subprocess.run(
                [sys.executable, "-S", "-B", "-m", "vvpulse_simulation", "circuit",
                 self.model, *args, "--json"], cwd=ROOT, capture_output=True, timeout=15,
                env={**os.environ, "PYTHONPATH": str(PLUGIN)},
            )
            self.assertEqual(proc.returncode, status, proc.stderr)
            return json.loads(proc.stdout) if status != 2 else None

        default = run(self.csv)
        self.assertEqual(default["method"], "be")
        chosen = run(self.csv, "--method", "trapezoidal", "--substeps", "2", "--output", self.trace)
        self.assertEqual(chosen["method"], "trapezoidal")
        self.assertEqual(chosen["substeps"], 2)
        self.assertEqual(run(self.trace), chosen)
        self.assertEqual(run(self.trace, "--method", "be", "--substeps", "1"), default)
        self.assertNotEqual(default["probes"], chosen["probes"])
        self.assertEqual(io.read_record(self.circuit, self.trace).times_ns, (0, 1_000_000, 1_100_000))
        self.assertFalse(run(self.csv, "--output", self.trace, status=1)["ok"])
        run(self.csv, "--method", "unknown", status=2)

    def test_old_and_new_large_trace_layouts_reproduce_and_reject_mixed_metadata(self):
        result = io.analyze(self.circuit, self.csv, substeps=4)
        result.export(self.trace)
        data = self.trace.read_text("utf-8")
        old = data.replace("solver:method,", "").replace(",be,", ",")
        for limit in (io.MAX_BYTES, 1):
            with self.subTest(limit=limit), patch.object(io, "MAX_BYTES", limit):
                for text in (data, old):
                    self.trace.write_text(text, "utf-8")
                    clone = io.analyze(self.circuit, self.trace)
                    self.assertEqual((clone.method, clone.substeps), ("be", 4))
                    self.assertEqual(clone.trace, result.trace)
                for before, after in (
                    (",be,", ",trapezoidal,"), (",be,", ",BE,"), (",be,", ",,"),
                    ("solver:method", "solver:future"), ("solver:method", "solver:substeps"),
                    (",4,csv", ",4,unknown"), (",4,csv", ",4,synthetic"),
                ):
                    self.assertIn(before, data)
                    self.trace.write_text(data.replace(before, after, 1), "utf-8")
                    with self.assertRaises(ValueError):
                        io.analyze(self.circuit, self.trace, method="be")
        with self.assertRaises(ValueError):
            io.analyze(self.circuit, self.csv, method="")

    def test_irregular_grid_right_hand_values_and_synthetic_reimport(self):
        source = Excitation(1_000_000, 2_000_000, {"input_v": Wave("step", 0, 1, 750_000)},
                            align_edges=True)
        result = io.analyze(self.circuit, source, method="trapezoidal")
        self.assertEqual(result.trace.times_ns, (0, 750_000, 1_000_000, 2_000_000))
        self.assertEqual(result.trace.values["v"][1], 0)
        self.assertAlmostEqual(result.trace.values["i"][1], 0.001)
        self.assertAlmostEqual(result.trace.values["v"][2], 2 / 9)
        result.export(self.trace)
        with patch.object(io, "MAX_BYTES", 1):
            repeated = io.analyze(self.circuit, self.trace)
        self.assertEqual(repeated.trace, result.trace)
        self.assertEqual(repeated.method, "trapezoidal")
        self.assertEqual(repeated.record.origin, "synthetic")
        with self.trace.open(encoding="utf-8", newline="") as source:
            for row in csv.DictReader(source):
                self.assertEqual(row["solver:method"], "trapezoidal")
                self.assertEqual(row["origin"], row["solver:origin"])
        self.assertEqual({s.quality for s in repeated.runtime_at(1).snapshot().values()},
                         {"simulation_synthetic"})

    def test_direct_frame_distinguishes_measurement_and_model(self):
        rc = simulation.runtime_at(simulate(read_csv(self.csv), 0.001))
        circuit = io.analyze(self.circuit, self.csv).runtime_at(1)
        for runtime, measured in ((rc, {"input_v", "measured_v"}),
                                  (circuit, {"value:V", "measured:v"})):
            items = runtime.snapshot()
            self.assertTrue(measured.issubset(items))
            for key, sample in items.items():
                self.assertEqual(sample.quality, "good" if key in measured else "simulation", key)


class WindowTests(Files):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        from PySide6.QtCore import QEvent
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)

    def test_minimum_viewport_keyboard_and_csv(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QFileDialog, QScrollArea
        from vvpulse_simulation.run_config import RunConfig

        dialog = RunConfig(None, self.circuit)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        dialog.resize(dialog.minimumSizeHint())
        self.app.processEvents()
        grid = dialog.tabs.widget(0).findChild(QScrollArea)
        self.assertLess(grid.geometry().bottom(), dialog.align_edges.geometry().top())
        self.assertFalse(dialog.grab().isNull())
        self.assertTrue(dialog.align_edges.isChecked())
        self.assertIsNone(dialog.method.currentData())
        dialog.align_edges.setFocus()
        QTest.keyClick(dialog.align_edges, Qt.Key_Space)
        self.assertFalse(dialog.align_edges.isChecked())
        dialog.duration.setText("1000")
        dialog.channels[0].fields[0].setText("1")
        dialog.accept()
        self.assertIsNone(dialog.source)
        self.assertIn("10 万", dialog.error.text())
        dialog.tabs.setCurrentIndex(1)
        self.assertFalse(dialog.align_edges.isVisibleTo(dialog))
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.csv), "")):
            dialog.accept()
        self.assertEqual(dialog.source, self.csv)

    def test_adjust_reruns_preserve_settings_export_and_snapshot(self):
        from PySide6.QtWidgets import QFileDialog
        from vvpulse_simulation.circuit_ui import Preview, RunConfig, run_circuit
        runs = []

        def configure(dialog):
            channel, = dialog.channels
            if not runs:
                dialog.duration.setText("0.002")
                dialog.step.setText("0.001")
                channel.mode.setCurrentIndex(channel.mode.findData("pwm"))
                for field, value in zip(channel.fields, ("0", "1", "1000", "25"), strict=True):
                    field.setText(value)
                dialog.method.setCurrentIndex(dialog.method.findData("trapezoidal"))
            else:
                self.assertEqual(dialog.method.currentData(), "trapezoidal")
                self.assertEqual(channel.fields[-1].text(), "25")
                dialog.steps.setValue(4)
            dialog.accept()
            self.assertTrue(dialog.source.align_edges)
            return dialog.result()

        def preview(dialog):
            dialog.worker.result(timeout=5)
            dialog.poll()
            dialog.show()
            self.app.processEvents()
            dialog.resize(dialog.minimumSizeHint())
            self.app.processEvents()
            runs.append(dialog.analysis)
            self.assertIn("补齐 2 点", dialog.metrics.text())
            self.assertIn("隐式梯形", dialog.metrics.text())
            self.assertFalse(dialog.grab().isNull())
            if len(runs) == 1:
                dialog.adjust.click()
            else:
                self.assertEqual(len(runs), 2)
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.trace), "")):
                    dialog.export.click()
                dialog.worker.result(timeout=5)
                dialog.poll()
                dialog.table.selectRow(1)
                dialog.open_frame.click()
            return dialog.result()

        with patch.object(RunConfig, "exec", configure), patch.object(Preview, "exec", preview):
            runtime = run_circuit(None, self.circuit)
        self.assertEqual(runtime.latest("model:v").timestamp_ns, 250_000)
        self.assertEqual([result.substeps for result in runs], [1, 4])
        self.assertEqual(io.analyze(self.circuit, self.trace).trace, runs[-1].trace)
