"""Exercise full-trace admission at small byte limits, without large fixtures."""

import sys
import tempfile
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import Mock, patch

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation import circuit_io as io
    from vvpulse_simulation.circuit import compile_circuit
    from vvpulse_simulation.excitation import Excitation, Wave


def model(channel="u"):
    return compile_circuit({
        "schema": "vvpulse.circuit/1", "name": "测试", "ground": "0", "nodes": ["0", "a"],
        "elements": [
            {"id": "source", "kind": "V", "p": "a", "n": "0", "channel": channel},
            {"id": "load", "kind": "R", "p": "a", "n": "0", "value": 1000},
        ],
        "probes": [
            {"id": "v", "kind": "voltage", "p": "a", "n": "0"},
            {"id": "i", "kind": "current", "element": "load"},
        ],
    })


class TraceLimits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source.csv"
        self.output = Path(tmp.name) / "trace.csv"
        self.circuit = model()
        self.source.write_text("time_s,u,measured_v\n0,1,0.9\n1,2,1.9\n", encoding="utf-8")
        self.result = io.analyze(self.circuit, self.source, substeps=2)
        self.result.export(self.output)

    def test_both_size_boundaries_and_recomputation(self):
        raw, full = self.source.stat().st_size, self.output.stat().st_size
        with patch.multiple(io, MAX_BYTES=raw, MAX_TRACE_BYTES=full):
            self.assertEqual(io.read_record(self.circuit, self.source), self.result.record)
            repeated = io.analyze(self.circuit, self.output)
            self.assertEqual(repeated.trace, self.result.trace)
            self.assertEqual(repeated.substeps, 2)
        with patch.multiple(io, MAX_BYTES=raw - 1, MAX_TRACE_BYTES=full - 1):
            with self.assertRaisesRegex(ValueError, "64 MiB"):
                io.read_record(self.circuit, self.source)
            with self.assertRaisesRegex(ValueError, "160 MiB"):
                io.read_record(self.circuit, self.output)

        # Stored model and error fields are outputs, never solver inputs.
        rows = self.output.read_text("utf-8").splitlines()
        cells = rows[1].split(",")
        cells[2] = cells[4] = "999.0"
        rows[1] = ",".join(cells)
        self.output.write_text("\n".join(rows), encoding="utf-8")
        with patch.object(io, "MAX_BYTES", raw):
            self.assertEqual(io.analyze(self.circuit, self.output).trace, self.result.trace)

    @patch.object(io, "MAX_BYTES", 1)
    def test_synthetic_origin_and_drive_named_origin(self):
        for key in ("u", "origin"):
            with self.subTest(key=key):
                path = self.output.with_name(key + ".csv")
                source = Excitation(1, 3, {key: Wave("constant", -3.5e-10)})
                result = io.analyze(model(key), source)
                result.export(path)
                replay = io.analyze(model(key), path)
                self.assertTrue(replay.record.synthetic)
                self.assertEqual(replay.trace, result.trace)

    @patch.object(io, "MAX_BYTES", 1)
    def test_only_matching_complete_exports_are_admitted(self):
        text = self.output.read_text("utf-8")
        for before, after in (
            ("model:v", "model:unknown"), ("error:v,", ""), ("model:i", "arbitrary"),
            ("model:v,measured_v", "measured_v,model:v"), ("solver:substeps", "steps"),
            ("solver:origin", "solver:origin,extra"), ("solver:origin", "solver:origin,origin"),
            (",2,csv", ",2,synthetic"), (",2,csv", ",2,garbage"), (",2,csv", ",2"),
            ("0.000000000", "0"), ("0.000000000", "0" * 4097),
        ):
            with self.subTest(before=before, after=after[:20]):
                self.assertIn(before, text)
                self.output.write_text(text.replace(before, after, 1), encoding="utf-8")
                with self.assertRaises(ValueError):
                    io.read_record(self.circuit, self.output)

    @patch.object(io, "MAX_BYTES", 1)
    def test_row_and_input_limits_and_cancellation(self):
        for limit in ({"MAX_INPUT_VALUES": 3}, {"MAX_ROWS": 1}):
            with patch.multiple(io, **limit), self.assertRaisesRegex(ValueError, "记录过长"):
                io.read_record(self.circuit, self.output)
        cancel = Mock()
        cancel.is_set.side_effect = [False, True]
        with self.assertRaises(CancelledError):
            io.read_record(self.circuit, self.output, cancel=cancel)
