"""Synthetic fixtures only. No dependency on the original application."""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation.identification import fit
    from vvpulse_simulation.model import read_csv
    from vvpulse_simulation.vvphmi import ConversionError, convert

HEADER = "时间,站点.私密列（V）,其他.温度（℃）,站点.私密列（V）\n"
FIRST = "2024-02-29 23:59:59.999,-0.125,通信异常,1.250\n"
SECOND = "2024-03-01 00:00:00.001,2.000,0,3.000\n"


class LegacyImportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "private-source.csv"
        self.target = Path(directory.name) / "private-target.csv"
        self.source.write_text(HEADER + FIRST + SECOND, encoding="utf-8-sig")

    def run_cli(self, column="4"):
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-m", "vvpulse_simulation", "import-vvphmi",
             str(self.source), str(self.target), "--input-column", column,
             "--measured-column", "2", "--json"],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(PLUGIN)}, capture_output=True, timeout=15,
        )
        self.assertFalse(result.stderr, result.stderr)
        report = json.loads(result.stdout)
        for private in ("private-", "私密列", "1.250", "-0.125", "2024", str(self.source.parent)):
            self.assertNotIn(private, str(report))
        self.assertEqual(result.returncode, 0 if report["ok"] else 1)
        return report

    def test_cli_column_order_exact_time_and_exclusive_destination(self):
        before = self.source.read_bytes()
        self.assertEqual(self.run_cli(), {"ok": True, "rows": 2})
        self.assertEqual(self.target.read_text(encoding="utf-8"),
                         "time_s,input_v,measured_v\n0.000,1.250,-0.125\n0.002,3.000,2.000\n")
        self.assertEqual(read_csv(self.target)[1].time_ns, 2_000_000)
        self.target.write_bytes(b"keep")
        self.assertFalse(self.run_cli()["ok"])
        self.assertEqual(self.target.read_bytes(), b"keep")
        with self.assertRaises(ConversionError):
            convert(self.source, self.source, 4, 2)
        self.assertEqual(self.source.read_bytes(), before)

    def test_whole_seconds_can_drive_fit(self):
        rows = [f"2025-01-01 00:00:{i:02d},1,0,{1 - math.exp(-i / 4):.6f}\n"
                for i in range(30)]
        self.source.write_text(HEADER + "".join(rows), encoding="utf-8")
        self.assertEqual(convert(self.source, self.target, 2, 4), 30)
        self.assertAlmostEqual(fit(read_csv(self.target), 0).tau_s, 4, places=4)

    def test_json_errors_do_not_echo_inputs(self):
        self.assertFalse(self.run_cli("私密列")["ok"])
        self.source.write_text(HEADER + FIRST + SECOND.replace("2.000", "私密列"), encoding="utf-8")
        self.assertFalse(self.run_cli()["ok"])
        self.source = self.source.with_name("missing-private-source.csv")
        self.assertFalse(self.run_cli()["ok"])
        self.assertFalse(self.target.exists())

    def test_unknown_units_invalid_header_and_column_choices(self):
        for columns in ((1, 2), (2, 2), (2, 3), (0, 2), (4, 5)):
            with self.assertRaises(ConversionError):
                convert(self.source, self.target, *columns)
        for header in (
            HEADER.replace("时间", "日期"),
            HEADER.replace("（V）", ""),
            HEADER.replace("（V）", "（mV）"),
            HEADER.replace("（V）", "（kV）"),
        ):
            self.source.write_text(header + FIRST + SECOND, encoding="utf-8")
            with self.assertRaises(ConversionError):
                convert(self.source, self.target, 2, 4)
        self.assertFalse(self.target.exists())

    def test_bad_rows_leave_no_output(self):
        broken = [
            "", FIRST, SECOND.replace("2024-03-01", "2024-02-28"),
            SECOND.replace("2024-03-01", "2024-02-31"), SECOND.replace(".001", ".01"),
            SECOND.replace(",0,", ","), SECOND.replace("3.000", '"bad'),
            *[SECOND.replace("2.000", value)
              for value in ("", "ON", "通信异常", "nan", "inf", "=1+2", "5_6")],
        ]
        for row in broken:
            with self.subTest(row=row):
                self.source.write_text(HEADER + FIRST + row, encoding="utf-8")
                with self.assertRaises(ConversionError):
                    convert(self.source, self.target, 2, 4)
                self.assertFalse(self.target.exists())
