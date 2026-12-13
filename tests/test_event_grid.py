"""Synthetic-only transition grid checks with an independent ns-by-ns reference."""

from concurrent.futures import CancelledError
from fractions import Fraction
from pathlib import Path
import sys
from threading import Event
import unittest
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation import excitation as ex
    from vvpulse_simulation.circuit import compile_circuit, simulate
    from vvpulse_simulation.excitation import Excitation, Wave


def model():
    return compile_circuit({
        "schema": "vvpulse.circuit/1", "name": "test", "nodes": ["g", "a", "b"], "ground": "g",
        "elements": [
            dict(id="s", kind="V", p="a", n="g", channel="u"),
            dict(id="sw", kind="S", p="a", n="b", ron=1, roff=10, channel="gate"),
            dict(id="c", kind="C", p="b", n="g", value=1e-9),
        ],
        "probes": [dict(id="v", kind="voltage", p="b", n="g"),
                   dict(id="i", kind="current", element="sw")],
    })


class EventGrid(unittest.TestCase):
    def setUp(self):
        self.circuit = model()

    def test_default_sampling_and_aligned_simultaneous_step(self):
        waves = {"u": Wave("step", 0, 2, 17), "gate": Wave("step", 0, 1, 17)}
        plain = Excitation(10, 30, waves)
        self.assertEqual(plain.generate(self.circuit, 1),
                         ((0, 10, 20, 30), {"u": [0, 0, 2, 2], "gate": [0, 0, 1, 1]}))
        times, drives = Excitation(10, 30, waves, True).generate(self.circuit, 1)
        self.assertEqual(times, (0, 10, 17, 20, 30))
        trace = simulate(self.circuit, times, drives)
        self.assertEqual(trace.values["v"][2], 0)
        self.assertEqual(trace.values["i"][2], 2)
        self.assertAlmostEqual(trace.values["v"][3], 1.5)

    def test_nonintegral_pwm_period_and_exact_coincidences(self):
        pwm = Wave("pwm", 0, 1, hz=300_000_000)
        waves = {"u": Wave("step", 1, 0, 5), "gate": pwm}
        times, drives = Excitation(5, 10, waves, True).generate(self.circuit, 1)
        self.assertEqual(times, (0, 2, 4, 5, 7, 9, 10))
        self.assertEqual(drives["gate"], [1, 0, 1, 0, 1, 0, 1])
        self.assertEqual(drives["u"], [1, 1, 1, 0, 0, 0, 0])
        waves = {"u": pwm, "gate": Wave("pwm", 1, 0, hz=300_000_000)}
        both, complementary = Excitation(5, 10, waves, True).generate(self.circuit, 1)
        self.assertEqual(both, times)
        self.assertEqual(complementary["gate"], [1 - x for x in complementary["u"]])

    def test_decimal_pwm_against_each_nanosecond(self):
        waves = {"u": Wave("constant", 3), "gate": Wave("pwm", 0, 1, hz=31_250_000.5, duty_pct=27.3)}
        times, drives = Excitation(400, 12_000, waves, True).generate(self.circuit, 1)
        f = Fraction("31250000.5") / 10**9
        duty = Fraction("0.273")
        states = [int((t*f) % 1 < duty) for t in range(12_001)]
        expected = tuple(t for t in range(12_001) if t % 400 == 0 or states[t] != states[t-1])
        self.assertEqual(times, expected)
        self.assertEqual(drives["gate"], [states[t] for t in times])

    def test_minimum_pulse_width_and_ambiguous_edges(self):
        for pct in (2, 98):
            waves = {"u": Wave("constant", 2), "gate": Wave("pwm", 0, 1, hz=20e6, duty_pct=pct)}
            times, _ = Excitation(100, 100, waves, True).generate(self.circuit, 1)
            self.assertEqual(times, (0, pct//2, 50, 50 + pct//2, 100))
            with self.assertRaises(ValueError):
                Excitation(100, 100, waves).validate(self.circuit, 1)
        for pct in (0, 1.9999, 98.0001, 100):
            waves = {"u": Wave("constant", 2), "gate": Wave("pwm", 0, 1, hz=20e6, duty_pct=pct)}
            with self.assertRaisesRegex(ValueError, "1 ns"):
                Excitation(100, 100, waves, True).generate(self.circuit, 1)
        waves = {"u": Wave("step", 1, 0, 2), "gate": Wave("pwm", 0, 1, hz=300e6)}
        with self.assertRaisesRegex(ValueError, "同一纳秒"):
            Excitation(5, 10, waves, True).generate(self.circuit, 1)

    def test_limits_after_union_and_cancellation(self):
        source = Excitation(10, 10, {"u": Wave("constant", 1), "gate": Wave("pwm", 0, 1, hz=500e6)}, True)
        with patch.multiple(ex, MAX_ROWS=11, MAX_INPUT_VALUES=22, MAX_STEPS=20):
            self.assertEqual(source.generate(self.circuit, 2)[0], tuple(range(11)))
        for constraint in ({"MAX_ROWS": 10}, {"MAX_INPUT_VALUES": 21}, {"MAX_STEPS": 19}):
            with patch.multiple(ex, **constraint), self.assertRaisesRegex(ValueError, "上限"):
                source.generate(self.circuit, 2)
        stop = Event()
        with patch.object(stop, "is_set", side_effect=[False]*4 + [True]):
            with self.assertRaises(CancelledError):
                source.generate(self.circuit, 1, cancel=stop)

    def test_sine_still_requires_uniform_resolution_and_invalid_options_fail(self):
        for drive in (Wave("sine", 0, 1, hz=50e6), Wave("step", 0, 1, 1.5)):
            waves = {"u": drive, "gate": Wave("constant", 1)}
            with self.assertRaises(ValueError):
                Excitation(10, 100, waves, True).validate(self.circuit, 1)
        waves = {"u": Wave("constant", 0), "gate": Wave("constant", 1)}
        for invalid in (None, 1, "yes"):
            with self.assertRaises(ValueError):
                Excitation(10, 100, waves, invalid).validate(self.circuit, 1)
