"""Local synthetic circuits, CSV, CLI and Qt handoff. No instruments required."""

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation import provider
    from vvpulse_simulation.circuit import compile_circuit
    from vvpulse_simulation.circuit_io import analyze, read_record


def divider():
    return {
        "schema": "vvpulse.circuit/1", "name": "分压", "ground": "0",
        "nodes": ["0", "in", "out"],
        "elements": [
            {"id": "src", "kind": "V", "p": "in", "n": "0", "channel": "input_v"},
            {"id": "a", "kind": "R", "p": "in", "n": "out", "value": 1000},
            {"id": "b", "kind": "R", "p": "out", "n": "0", "value": 1000},
        ],
        "probes": [
            {"id": "v", "kind": "voltage", "p": "out", "n": "0"},
            {"id": "i", "kind": "current", "element": "a"},
        ],
    }


class CircuitIOTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "record.csv"
        self.output = self.path.with_name("trace.csv")
        self.model = self.path.with_name("divider.circuit.json")
        self.model.write_text(json.dumps(divider()), encoding="utf-8")
        self.circuit = compile_circuit(divider())
        self.path.write_text(
            "input_v,time_s,origin,measured_v\n"
            "2,1700000000,synthetic,1\n4,1700000000.000000001,synthetic,2.2\n",
            encoding="utf-8-sig",
        )

    def test_export_roundtrip_and_snapshot(self):
        result = analyze(self.circuit, self.path)
        self.assertAlmostEqual(result.trace.errors["v"][1], -0.2)
        self.assertAlmostEqual(result.trace.rmse["v"], 0.2 / 2 ** 0.5)
        self.assertNotIn("i", result.trace.rmse)
        result.export(self.output)
        with self.output.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[1]["time_s"], "1700000000.000000001")
        self.assertAlmostEqual(float(rows[1]["model:i"]), 0.002)
        self.assertEqual(analyze(self.circuit, self.output).trace, result.trace)
        with self.assertRaises(FileExistsError):
            result.export(self.path)
        runtime = result.runtime_at(1, "i")
        self.assertEqual(runtime.mode, "simulation")
        self.assertEqual(runtime.project.nodes[0].id, "element:a")
        self.assertEqual(len(runtime.project.links), 6)
        self.assertAlmostEqual(runtime.latest("model:i").value, 0.002)
        self.assertEqual(runtime.latest("model:i").timestamp_ns, 1700000000000000001)
        self.assertEqual(runtime.latest("value:src").value, 4)
        self.assertAlmostEqual(runtime.latest("error:v").value, -0.2)

    def test_analytic_reference_survives_circuit_export_and_rc_import(self):
        from vvpulse_simulation.model import read_csv
        self.path.write_text(
            "time_s,input_v,measured_v,origin\n0,1,0,synthetic_analytic\n"
            "1,3,1.5,synthetic_analytic\n", encoding="utf-8",
        )
        result = analyze(self.circuit, self.path)
        result.export(self.output)
        self.assertEqual(read_record(self.circuit, self.output), result.record)
        self.assertEqual({row.origin for row in read_csv(self.output)}, {"synthetic_analytic"})
        runtime = result.runtime_at(1)
        self.assertEqual(runtime.latest("measured:v").quality, "simulation_synthetic")
        self.assertIn("合成数据", runtime.project.name)

    def test_static_sources_only_need_a_clock(self):
        data = divider()
        source = data["elements"][0]
        del source["channel"]
        source["value"] = 6
        self.path.write_text("time_s\n0\n0.25\n1\n", encoding="utf-8")
        result = analyze(compile_circuit(data), self.path)
        self.assertEqual(result.trace.values["v"], (3, 3, 3))

    def test_multiple_channels_measured_subset(self):
        data = divider()
        data["elements"].append({"id": "load", "kind": "I", "p": "out", "n": "0",
                                 "channel": "load_a"})
        self.path.write_text(
            "time_s,input_v,load_a,measured_i\n0,4,0.001,0.0025\n1,4,0,0.002\n",
            encoding="utf-8",
        )
        result = analyze(compile_circuit(data), self.path)
        self.assertAlmostEqual(result.trace.values["v"][0], 1.5)
        self.assertAlmostEqual(result.trace.rmse["i"], 0)
        self.assertNotIn("v", result.trace.rmse)

    def test_malformed_csv_and_cancellation(self):
        event = Event()
        event.set()
        with self.assertRaises(CancelledError):
            analyze(self.circuit, self.path, cancel=event)
        result = analyze(self.circuit, self.path)
        with self.assertRaises(CancelledError):
            result.export(self.output, cancel=event)
        self.assertFalse(self.output.exists())
        for bad in (
            "time_s\n0\n1", "time_s,input_v\n0,2\n0,3",
            "time_s,input_v,input_v\n0,1,1\n1,1,1",
            "time_s,input_v,measured_z\n0,1,0\n1,1,0",
            "time_s,input_v\n0,NaN\n1,2", "time_s,input_v\n0,1\n1e-10,2",
            "time_s,input_v,measured_i\n0,1,2\n1,2,", "time_s,input_v\n0,1\n1,2,3",
        ):
            self.path.write_text(bad, encoding="utf-8")
            with self.subTest(body=bad), self.assertRaises(ValueError):
                read_record(self.circuit, self.path)

    def test_circuit_command_json_export_and_rejection(self):
        def run(code):
            proc = subprocess.run(
                [sys.executable, "-B", "-S", "-m", "vvpulse_simulation", "circuit",
                 self.model, self.path, "--json", "--output", self.output],
                env={**os.environ, "PYTHONPATH": str(PLUGIN)}, cwd=ROOT,
                capture_output=True, timeout=15,
            )
            self.assertEqual(proc.returncode, code, proc.stderr)
            return json.loads(proc.stdout)

        report = run(0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["rows"], 2)
        self.assertEqual(report["probes"][1]["unit"], "A")
        self.assertIsNone(report["probes"][1]["rmse"])
        before = self.output.read_bytes()
        self.assertFalse(run(1)["ok"])
        self.assertEqual(self.output.read_bytes(), before)
        self.model.write_text(json.dumps({**divider(), "script": "forbidden"}), encoding="utf-8")
        self.assertFalse(run(1)["ok"])

    def test_interactive_probe_switch_export_and_cancel(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog
        from vvpulse_simulation.circuit_ui import Preview, RunConfig

        app = QApplication.instance() or QApplication([])

        def open_dialog(dialog):
            dialog.worker.result(timeout=10)
            dialog.poll()
            self.assertEqual(dialog.table.currentIndex().row(), 1)
            self.assertEqual(dialog.model.columnCount(), 4)
            self.assertFalse(dialog.plot.grab().isNull())
            dialog.table.selectRow(0)
            dialog.probes.setCurrentIndex(1)
            self.assertEqual(dialog.model.columnCount(), 2)
            self.assertEqual(dialog.table.currentIndex().row(), 0)
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.output), "")):
                dialog.save()
            dialog.worker.result(timeout=10)
            dialog.poll()
            self.assertTrue(dialog.open_frame.isEnabled())
            self.assertTrue(self.output.is_file())
            with patch("vvpulse_simulation.binding_ui.map_to_project", return_value=None) as choose:
                dialog.map_button.click()
                choose.assert_called_once_with(dialog, dialog.analysis, 0)
            self.assertIsNone(dialog.mapped)
            self.assertEqual(dialog.table.currentIndex().row(), 0)
            return 1

        choices = [(str(self.model), ""), (str(self.path), ""), (str(self.model), ""), ("", "")]
        def pick_csv(dialog):
            dialog.accept()
            return dialog.result()

        with patch.object(QFileDialog, "getOpenFileName", side_effect=choices), \
                patch("vvpulse_simulation.run_config.choose_action", return_value=1), \
                patch.object(RunConfig, "exec", pick_csv), \
                patch.object(Preview, "exec", open_dialog):
            runtime = provider.open(None)
            self.assertEqual(runtime.project.nodes[0].id, "element:a")
            self.assertAlmostEqual(runtime.latest("model:i").value, 0.001)
            self.assertIsNone(provider.open(None))
        dialog = Preview(None, self.circuit, self.path)
        dialog.reject()
        self.assertTrue(dialog.cancel.is_set())
        self.assertFalse(dialog.timer.isActive())
        dialog.deleteLater()
        app.processEvents()

    def test_hundred_thousand_samples_keep_extrema_and_original_order(self):
        from vvpulse_simulation.waveform import visible_indices
        times = [1_700_000_000_000_000_000 + i for i in range(100_000)]
        values = [1.0] * len(times)
        values[4203], values[4210] = 10.0, -8.0
        indices = visible_indices(times, values, 100)
        self.assertEqual(indices, sorted(set(indices)))
        self.assertLessEqual(len(indices), 400)
        self.assertTrue({0, 4000, 4203, 4210, 4999, 99999} <= set(indices))
        self.assertEqual(list(visible_indices([0, 2, 3, 5, 6, 7, 1000],
                                             [0, 3, 0, -1, 1, 7, 0], 1)), [0, 3, 5, 6])
