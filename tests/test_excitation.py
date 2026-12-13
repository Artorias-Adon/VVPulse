"""Reproducible local drive generation and circuit-run configuration."""

import os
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
    from vvpulse_simulation.circuit_io import analyze
    from vvpulse_simulation.excitation import Excitation, Wave


def model():
    return compile_circuit({
        "schema": "vvpulse.circuit/1", "name": "测试", "ground": "0",
        "nodes": ["0", "in", "out"],
        "elements": [
            {"id": "supply", "kind": "V", "p": "in", "n": "0", "channel": "input_v"},
            {"id": "R1", "kind": "R", "p": "in", "n": "out", "value": 100},
            {"id": "C1", "kind": "C", "p": "out", "n": "0", "value": 0.00001},
            {"id": "S1", "kind": "S", "p": "out", "n": "0", "channel": "gate",
             "ron": 5, "roff": 1e6},
        ],
        "probes": [
            {"id": "v", "kind": "voltage", "p": "out", "n": "0"},
            {"id": "i", "kind": "current", "element": "S1"},
        ],
    })


class ExcitationTests(unittest.TestCase):
    def test_shape_values_and_sampling_guards(self):
        times = range(0, 1_000_000_001, 250_000_000)
        for wave, expected in (
            (Wave("constant", -3), [-3] * 5),
            (Wave("step", 2, -1, 500_000_000), [2, 2, -1, -1, -1]),
            (Wave("sine", 2, 3, hz=1), [2, 5, 2, -1, 2]),
            (Wave("pwm", 0, 4, hz=1, duty_pct=25), [4, 0, 0, 0, 4]),
        ):
            sample = wave.sampler(times.step, times[-1], False)
            for t, value in zip(times, expected, strict=True):
                self.assertAlmostEqual(sample(t), value)
        for bad in (Wave("pwm", 0, 1, hz=1, duty_pct=20), Wave("sine", 0, 2, hz=2),
                    Wave("step", 0, 1, 2_000_000_000), Wave("constant", float("nan"))):
            with self.assertRaises(ValueError):
                bad.sampler(times.step, times[-1], False)
        with self.assertRaises(ValueError):
            Wave("sine", 0, 1, hz=1).sampler(times.step, times[-1], True)

    def test_gate_frames_substeps_and_csv_reproduction(self):
        source = Excitation(100_000, 20_000_000, {
            "input_v": Wave("constant", 5), "gate": Wave("pwm", 0, 1, hz=100, duty_pct=25),
        })
        analysis = analyze(model(), source, substeps=8)
        self.assertTrue(analysis.runtime_at(0).latest("gate:S1").value)
        self.assertFalse(analysis.runtime_at(25).latest("gate:S1").value)
        self.assertEqual(analysis.runtime_at(25).latest("value:S1").value, 1e6)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "generated.csv"
            analysis.export(path)
            repeated = analyze(model(), path)
            self.assertEqual(repeated.trace, analysis.trace)
            self.assertEqual(repeated.substeps, 8)
            self.assertTrue(repeated.record.synthetic)
            alternate = analyze(model(), path, substeps=1)
            self.assertNotEqual(alternate.trace.values["v"], repeated.trace.values["v"])
            for invalid in ("0,5,2,4\n1,5,0,4", "0,5,1,1\n1,5,0,2", "0,5,1,65\n1,5,0,65"):
                path.write_text("time_s,input_v,gate,solver:substeps\n" + invalid,
                                encoding="utf-8")
                with self.assertRaises(ValueError):
                    analyze(model(), path)

    def test_limits_and_interrupted_export(self):
        channels = {"input_v": Wave("constant", 3), "gate": Wave("constant", 1)}
        for source in (Excitation(0, 5, channels), Excitation(3, 5, channels),
                       Excitation(1, 100_000, channels), Excitation(1, 99_999, channels),
                       Excitation(1, 5, {})):
            with self.assertRaises(ValueError):
                analyze(model(), source, substeps=64)
        stop = Event()
        source = Excitation(1000, 500_000, channels)
        analysis = analyze(model(), source)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cancel.csv"
            with self.assertRaises(CancelledError):
                analysis.export(path, cancel=stop, progress=lambda *_: stop.set())
            self.assertFalse(path.exists())
        with self.assertRaises(CancelledError):
            analyze(model(), source, cancel=stop)

    def test_setup_to_preview_and_editor_callback(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
        from vvpulse_simulation.circuit_ui import Preview, run_circuit
        from vvpulse_simulation.run_config import RunConfig

        app = QApplication.instance() or QApplication([])
        self.addCleanup(app.sendPostedEvents, None, QEvent.DeferredDelete)

        def configure(dialog):
            dialog.accept()
            self.assertTrue(dialog.error.text())
            voltage, gate = dialog.channels
            voltage.fields[0].setText("5")
            self.assertEqual(gate.mode.findData("sine"), -1)
            gate.mode.setCurrentIndex(gate.mode.findData("pwm"))
            for field, value in zip(gate.fields, ("0", "1", "100", "25"), strict=True):
                field.setText(value)
            dialog.steps.setValue(4)
            dialog.accept()
            return dialog.result()

        def confirm(dialog):
            dialog.worker.result(timeout=8)
            dialog.poll()
            self.assertEqual(dialog.analysis.substeps, 4)
            self.assertEqual(dialog.analysis.trace.times_ns[-1], 100_000_000)
            self.assertEqual(dialog.table.currentIndex().row(), 1000)
            return 1

        def edit(parent, callback):
            self.assertIs(callback, run_circuit)
            return callback(parent, model())

        with patch("vvpulse_simulation.run_config.choose_action", return_value=2), \
                patch("vvpulse_simulation.schematic.edit_circuit", side_effect=edit), \
                patch.object(RunConfig, "exec", configure), patch.object(Preview, "exec", confirm):
            runtime = provider.open(None)
            self.assertEqual(runtime.mode, "simulation")
            self.assertEqual(runtime.latest("gate:S1").timestamp_ns, 100_000_000)
        with patch("vvpulse_simulation.run_config.choose_action", return_value=3), \
                patch("vvpulse_simulation.vvphmi_ui.import_recording", return_value=None):
            self.assertIsNone(provider.open(None))
