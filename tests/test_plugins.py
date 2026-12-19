"""Run from a source checkout without registering optional providers globally."""

import csv
import math
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from vvpulse import __version__
from vvpulse.core import Project
from vvpulse.sdk import GROUP

ROOT = Path(__file__).resolve().parents[1] / "plugins"
paths = [str(ROOT / name) for name in ("simulation", "teaching")]
with patch.object(sys, "path", paths + sys.path):
    import vvpulse_simulation as simulation
    import vvpulse_teaching as teaching
    from vvpulse_simulation.model import Reading, read_csv, simulate


class LocalFiles(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "input.csv"


class PluginTests(LocalFiles):
    def test_independent_entry_points(self):
        for name, module in (("simulation", simulation), ("teaching", teaching)):
            with (ROOT / name / "pyproject.toml").open("rb") as file:
                project = tomllib.load(file)["project"]
            self.assertEqual(project["dependencies"], [f"vvpulse>={__version__},<3"])
            self.assertEqual(project["entry-points"][GROUP], {name: f"{module.__name__}:provider"})
            self.assertEqual(module.provider.id, name)

    def test_bench_project_round_trip_and_synthetic_reference(self):
        bench = teaching.bench()
        self.assertEqual(bench.mode, "simulation")
        self.assertEqual(len(bench.project.nodes), 5)
        self.assertEqual(set(bench.snapshot()), {signal.id for signal in bench.project.signals})
        project_file = self.path.with_suffix(".vvp.json")
        bench.project.save(project_file)
        self.assertEqual(Project.load(project_file), bench.project)
        teaching.export_synthetic(self.path)
        with self.assertRaises(FileExistsError):
            teaching.export_synthetic(self.path)
        rows = read_csv(self.path)
        self.assertEqual(rows[10].measured_v, bench.latest("channel_v").value)
        trace = simulate(rows, 0.01)
        self.assertEqual(len(trace.points), 81)
        for ms, point in enumerate(trace.points):
            self.assertAlmostEqual(point.error_v, -0.01 * math.sin(ms), places=12)

    def test_irregular_hold_input_only(self):
        self.path.write_text(
            "input_v,time_s\n2,10\n-1,10.25\n5,11.5\n", encoding="utf-8-sig",
        )
        result = simulate(read_csv(self.path), 0.5, initial_v=1)
        mid = 2 - math.exp(-0.5)
        final = -1 + (mid + 1) * math.exp(-2.5)
        self.assertAlmostEqual(result.points[1].model_v, mid)
        self.assertAlmostEqual(result.points[2].model_v, final)
        self.assertIsNone(result.rmse_v)
        runtime = simulation.runtime_at(result)
        self.assertNotIn("error_v", runtime.snapshot())
        self.assertAlmostEqual(runtime.latest("model_v").value, final)
        self.assertEqual(runtime.latest("input_v").value, 5)

    def test_rc_synthetic_reference_is_preserved_in_export_and_workspace(self):
        for column, marker in (("origin", "synthetic"), ("solver:origin", "synthetic_analytic")):
            with self.subTest(column=column):
                self.path.write_text(
                    f"time_s,input_v,measured_v,{column}\n0,3,0,{marker}\n1,3,1,{marker}\n",
                    encoding="utf-8",
                )
                trace = simulate(read_csv(self.path), 1)
                output = self.path.with_name(marker + ".csv")
                trace.export(output)
                self.assertEqual(trace.origin, marker)
                self.assertEqual(simulate(read_csv(output), 1), trace)
                with output.open(encoding="utf-8", newline="") as stream:
                    for row in csv.DictReader(stream):
                        self.assertEqual((row["origin"], row["solver:origin"]), (marker, marker))
                runtime = simulation.runtime_at(trace)
                self.assertIn("合成参考", {n.name for n in runtime.project.nodes})
                self.assertEqual(runtime.latest("measured_v").quality, "simulation_synthetic")

    def test_exact_time_error_direction_rmse_and_export(self):
        self.path.write_text(
            "time_s,input_v,measured_v\n1700000000,1,3\n1700000000.000000001,4,0\n",
            encoding="utf-8",
        )
        result = simulate(read_csv(self.path), 1, initial_v=1)
        self.assertAlmostEqual(result.rmse_v, math.sqrt(2.5))
        runtime = simulation.runtime_at(result, 0)
        self.assertEqual(runtime.mode, "simulation")
        self.assertEqual(runtime.latest("error_v").value, -2)
        self.assertEqual(runtime.latest("measured_v").value, 3)
        self.assertEqual(runtime.latest("model_v").timestamp_ns, 1_700_000_000_000_000_000)
        with self.assertRaises(FileExistsError):
            result.export(self.path)
        export = self.path.with_name("result.csv")
        result.export(export)
        self.assertEqual(read_csv(export), read_csv(self.path))
        with export.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[1]["time_s"], "1700000000.000000001")
        self.assertEqual(float(rows[1]["error_v"]), 1)
        self.assertEqual(float(rows[0]["tau_s"]), 1)
        self.assertNotIn("origin", rows[0])
        self.assertEqual(runtime.latest("measured_v").quality, "good")

    def test_bad_measurements(self):
        for invalid in (
            "0,2,3", "-1,2,3", "NaN,1,1", "1e-10,1,1", "1,Inf,2", "1,1,NaN",
            "1,2,", "1,2", "1,2,3,4", '1,"2,3', "1e800,1,2",
        ):
            with self.subTest(invalid=invalid):
                self.path.write_text(
                    "time_s,input_v,measured_v\n0,1,2\n" + invalid, encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "第 3 行"):
                    read_csv(self.path)
        for header in ("", "time_s,input_v", "time_s,input_v,input_v", "time_s,measured_v"):
            with self.subTest(header=header):
                self.path.write_text(header, encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_csv(self.path)

    def test_bad_parameters_and_overflow(self):
        rows = [Reading(0, 1), Reading(1000, 0)]
        for tau in (0, -1, math.inf, math.nan):
            with self.assertRaises(ValueError):
                simulate(rows, tau)
        with self.assertRaises(ValueError):
            simulate(rows, 1, math.nan)
        with self.assertRaises(ValueError):
            simulate([Reading(0, 1e308), Reading(1000, 0)], 1e-6, -1e308)


class PreviewTests(LocalFiles):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_cancel_and_confirm(self):
        from PySide6.QtWidgets import QDialog, QFileDialog
        with patch.object(QDialog, "exec", return_value=1), \
                patch.object(QFileDialog, "getOpenFileName", return_value=("", "")):
            self.assertIsNone(simulation.provider.open(None))
        with patch.object(QDialog, "exec", return_value=0):
            self.assertIsNone(teaching.provider.open(None))
        with patch.object(QDialog, "exec", return_value=1):
            self.assertEqual(teaching.provider.open(None).mode, "simulation")
            teaching.export_synthetic(self.path)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.path), "")):
                runtime = simulation.provider.open(None)
            self.assertEqual(runtime.latest("model_v").timestamp_ns, 80_000_000)

    def test_edit_invalidates_results_and_preview_selects_frame(self):
        from vvpulse_simulation.preview import Preview
        teaching.export_synthetic(self.path)
        dialog = Preview(None, self.path, read_csv(self.path))
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.selected_index(), 80)
        self.assertIn("合成参考", dialog.summary.text())
        self.assertNotIn("实测", dialog.summary.text())
        self.assertEqual(dialog.plot.series[1][0], "合成参考")
        dialog.plot.second = 42
        self.assertFalse(dialog.plot.grab().isNull())
        dialog.tau.setText("0")
        self.assertFalse(dialog.submit.isEnabled())
        self.assertIsNone(dialog.table.model())
        self.assertIsNone(dialog.trace)
        self.assertTrue(dialog.plot.isHidden())
        dialog.calculate()
        self.assertFalse(dialog.export.isEnabled())
        dialog.tau.setText("2e-2")
        dialog.calculate()
        self.assertTrue(dialog.submit.isEnabled())
        self.assertIsNone(dialog.plot.second)
        dialog.table.selectRow(12)
        self.assertEqual(dialog.selected_index(), 12)
        self.assertEqual(dialog.trace.tau_s, 0.02)
