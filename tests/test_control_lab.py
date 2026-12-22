"""A standalone Teaching export, checked against the optional plugin readers."""

import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from vvpulse.core import Project
from vvpulse.handoff import inspect_files

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins"
with patch.object(sys, "path", [str(PLUGIN / p) for p in ("teaching", "simulation", "recordings", "logic")]
                  + sys.path):
    import vvpulse_teaching as teaching
    from vvpulse_logic import compile_graph
    from vvpulse_recordings import read_recording
    from vvpulse_simulation.circuit import load_circuit
    from vvpulse_simulation.circuit_io import analyze
    from vvpulse_simulation.loop import compile_loop, load_loop, run_loop


class ControlLab(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "buck-control"

    def data(self, filename):
        return json.loads((self.folder / filename).read_text(encoding="utf-8"))

    def test_standalone_export_requires_only_the_main_package(self):
        script = (
            "import sys; from pathlib import Path; import vvpulse_teaching as teaching; "
            "teaching.export_control(Path(sys.argv[1])); "
            "assert not any(n.startswith(('vvpulse_simulation', 'vvpulse_logic', 'vvpulse_recordings', "
            "'vvpulse_designer', 'PySide6')) for n in sys.modules)"
        )
        subprocess.run([sys.executable, "-B", "-S", "-c", script, str(self.folder)],
                       env=dict(os.environ, PYTHONPATH=str(PLUGIN / "teaching")),
                       cwd=ROOT, timeout=15, check=True)
        self.assertEqual({p.name for p in self.folder.iterdir()}, {
            "buck.loop.json", "buck.logic.json", "buck-inputs.json", "buck.circuit.json",
            "buck.vvp.json", "buck-check.csv",
        })
        data = self.data("buck.loop.json")
        self.assertEqual(data, teaching.control_experiment())
        self.assertEqual(data["circuit"], self.data("buck.circuit.json"))
        self.assertEqual(data["logic"], self.data("buck.logic.json"))
        self.assertEqual(data["workspace"]["project"], self.data("buck.vvp.json"))
        program = compile_graph(data["logic"])
        self.assertEqual(program.run(self.data("buck-inputs.json")), {"duty": 0.08})
        data["circuit"]["elements"].clear()
        self.assertEqual(len(teaching.control_experiment()["circuit"]["elements"]), 6)

    def test_analytic_reference_closed_loop_and_two_clock_recording(self):
        teaching.export_control(self.folder)
        plan = compile_loop(load_loop(self.folder / "buck.loop.json"), compiler=compile_graph)
        result = run_loop(plan)
        circuit = load_circuit(self.folder / "buck.circuit.json")
        self.assertEqual(plan.circuit, circuit)
        self.assertEqual(result.control_times_ns, tuple(range(0, 20_000_001, 50_000)))
        self.assertEqual(result.inputs["target"], (8,) * 200 + (12,) * 201)
        self.assertAlmostEqual(result.outputs["duty"][0], 0.08)
        self.assertGreater(result.outputs["duty"][200], result.outputs["duty"][199] + .039)
        self.assertAlmostEqual(result.outputs["duty"][-1], 0.510403, places=5)
        trace = result.analysis.trace
        self.assertEqual(len(trace.times_ns), 10400)
        self.assertAlmostEqual(trace.values["v"][-1], 12.00001, places=5)
        gates = result.analysis.record.drives
        self.assertEqual(gates["gate_high"], [1 - x for x in gates["gate_low"]])

        with (self.folder / "buck-check.csv").open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            self.assertEqual(reader.fieldnames, ["time_s", "measured_v", "measured_i", "origin"])
            rows = list(reader)
        self.assertEqual({row["origin"] for row in rows}, {"synthetic_analytic"})
        self.assertEqual([row["time_s"] for row in rows], [f"0.{ns:09d}" for ns in result.control_times_ns])
        self.assertAlmostEqual(float(rows[1]["measured_v"]), 0.0415504403588, places=11)
        self.assertAlmostEqual(float(rows[-1]["measured_i"]), 4.85001852248, places=9)
        indices = {t: i for i, t in enumerate(trace.times_ns)}
        for key, peak, rms in (("v", 1.23401e-4, 2.67225e-5), ("i", 8.96677e-5, 1.42217e-5)):
            errors = [trace.values[key][indices[t]] - float(row["measured_" + key])
                      for t, row in zip(result.control_times_ns, rows, strict=True)]
            self.assertAlmostEqual(max(map(abs, errors)), peak, delta=2e-9)
            self.assertAlmostEqual(math.hypot(*errors) / math.sqrt(len(errors)), rms, delta=2e-9)

        exported = self.folder / "trace.csv"
        result.analysis.export(exported)
        self.assertEqual(analyze(circuit, exported).trace, trace)
        project = Project.load(self.folder / "buck.vvp.json")
        binding = result.workspace_binding()
        self.assertEqual(binding.project, project)
        self.assertEqual(len(project.nodes), 5)
        self.assertEqual([s.id for s in project.signals], ["target", "duty", "sense", "sw_v", "i", "v"])
        self.assertEqual(binding.sample_count, 32403)
        replay = self.folder / "replay.csv"
        binding.export(replay)
        recording = read_recording(project, replay)
        results = inspect_files(project, graph=self.folder / "buck.vvp.json", recording=replay,
                                experiment=self.folder / "buck.loop.json")
        self.assertEqual([r.status for r in results], ["一致", "可配对", "一致", "已核对", "已核对", "提示"])
        self.assertIn("32,403", results[1].detail)
        self.assertIn("401 条", results[4].detail)
        changed = self.data("buck.loop.json")
        changed["inputs"]["target"]["value"] = 13
        alternate = self.folder / "other.loop.json"
        alternate.write_text(json.dumps(changed), "utf-8")
        mixed = inspect_files(project, recording=replay, experiment=alternate)
        self.assertEqual(mixed[4].status, "不匹配")
        self.assertIn("201 条", mixed[4].detail)
        self.assertEqual(recording.times, trace.times_ns)
        for key, sequence in recording.samples.items():
            times = result.control_times_ns if key in ("target", "sense", "duty") else trace.times_ns
            self.assertEqual(tuple(s.timestamp_ns for s in sequence), times)
            self.assertTrue(all(s.quality == "simulation_synthetic" for s in sequence))
        for i in (0, 1, indices[10_000_000] - 1, indices[10_000_000], len(trace.times_ns) - 1):
            self.assertEqual(recording.frame(i), binding.runtime_at(i).snapshot())

    def test_exclusive_folder_and_cleanup_on_interruption(self):
        with patch.object(teaching, "_control_rows", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                teaching.export_control(self.folder)
        self.assertFalse(self.folder.exists())
        other = self.folder / "note.txt"

        def interrupted():
            yield "0.000000000", 0, 0, "synthetic_analytic"
            other.write_bytes(b"keep")
            raise OSError("interrupted")

        with patch.object(teaching, "_control_rows", interrupted), self.assertRaises(OSError):
            teaching.export_control(self.folder)
        self.assertEqual(list(self.folder.iterdir()), [other])
        with self.assertRaises(FileExistsError):
            teaching.export_control(self.folder)
        self.assertEqual(other.read_bytes(), b"keep")
        self.assertEqual(list(self.folder.iterdir()), [other])

    def test_small_dialog_export_cancel_and_repeated_destination(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QPushButton, QScrollArea

        app = QApplication.instance() or QApplication([])

        def choose(dialog):
            dialog.resize(460, 340)
            dialog.show()
            app.processEvents()
            scroll = dialog.findChild(QScrollArea)
            control = next(b for b in dialog.findChildren(QPushButton) if b.text() == "导出闭环降压实验…")
            scroll.ensureWidgetVisible(control)
            app.processEvents()
            self.assertLessEqual(dialog.height(), 340)
            self.assertTrue(control.isVisibleTo(dialog))
            self.assertTrue(scroll.viewport().rect().contains(control.mapTo(scroll.viewport(), control.rect().center())))
            status = dialog.findChild(QLabel, "status")
            control.click()
            self.assertFalse(self.folder.exists())
            control.click()
            self.assertTrue((self.folder / "buck.loop.json").is_file())
            self.assertIn("buck-control", status.text())
            control.click()
            self.assertIn("已存在", status.text())
            dialog.reject()
            return dialog.result()

        parent = str(self.folder.parent)
        with patch.object(QDialog, "exec", choose), patch.object(
                QFileDialog, "getExistingDirectory", side_effect=["", parent, parent]):
            self.assertIsNone(teaching.provider.open(None))
        app.processEvents()
