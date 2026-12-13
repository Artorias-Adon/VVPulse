"""Synthetic reference and numerical regression for Teaching's synchronous buck circuit."""

import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(PLUGINS / n) for n in ("teaching", "simulation")] + sys.path):
    from vvpulse_teaching import export_buck
    from vvpulse_simulation.circuit import load_circuit, simulate
    from vvpulse_simulation.circuit_io import read_record


class ConverterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name) / "buck-lab"
        export_buck(cls.folder)
        cls.circuit = load_circuit(cls.folder / "buck.circuit.json")
        cls.record = read_record(cls.circuit, cls.folder / "buck.csv")

    def test_gate_edges_direction_and_first_segment_closed_form(self):
        self.assertTrue(self.record.synthetic)
        self.assertEqual(self.record.times_ns, tuple(range(0, 20_000_001, 1000)))
        for k, state in enumerate(self.record.drives["gate_high"]):
            self.assertEqual(state, int(k % 50 < 25))
            self.assertEqual(self.record.drives["gate_low"][k], 1 - state)
        probes = {p.id: p for p in self.circuit.probes}
        self.assertEqual((probes["v"].p, probes["v"].n), ("out", "gnd"))
        self.assertEqual(probes["i"].element, "L")
        # Independent step response of the scalar second-order voltage equation.
        rt = 1 / (1 / 0.05 + 1 / 100000)
        vth = 24 * 100000 / (100000 + 0.05)
        steady = vth * 2.4 / (2.4 + rt)
        alpha = (rt / 0.001 + 1 / (2.4 * 0.0001)) / 2
        omega = math.sqrt((1 + rt / 2.4) / (0.001 * 0.0001) - alpha**2)
        for k in range(26):
            t = k * 1e-6
            factor = math.cos(omega * t) + alpha / omega * math.sin(omega * t)
            reference = steady * (1 - math.exp(-alpha * t) * factor)
            self.assertAlmostEqual(self.record.measured["v"][k], reference, delta=1e-10)
        with self.assertRaises(FileExistsError):
            export_buck(self.folder)

    def test_substeps_preserve_all_samples_and_converge(self):
        source = (self.folder / "buck.csv").read_bytes()
        errors = []
        for steps in (1, 8):
            trace = simulate(self.circuit, self.record.times_ns, self.record.drives,
                             measured=self.record.measured, substeps=steps)
            self.assertEqual(trace.times_ns, self.record.times_ns)
            self.assertEqual(len(trace.values["v"]), 20_001)
            self.assertAlmostEqual(trace.values["v"][0], 0)
            self.assertAlmostEqual(trace.values["i"][0], 0)
            self.assertGreater(trace.values["i"][25], 0)
            self.assertGreater(trace.values["sw_v"][24], 23)
            self.assertLess(trace.values["sw_v"][25], 0)
            self.assertGreater(trace.values["sw_v"][50], 23)
            self.assertAlmostEqual(sum(trace.values["v"][-50:]) / 50, 11.75510216, delta=1e-6)
            errors.append(trace.rmse["v"])
        self.assertAlmostEqual(errors[0], 0.00190457, delta=1e-8)
        self.assertAlmostEqual(errors[1], 0.00023844, delta=1e-8)
        self.assertGreater(errors[0] / errors[1], 7.9)
        self.assertEqual((self.folder / "buck.csv").read_bytes(), source)
