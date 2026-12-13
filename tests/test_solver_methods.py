"""Analytic checks for optional trapezoidal integration of held sources."""

from concurrent.futures import CancelledError
from math import cos, exp, sin
from pathlib import Path
import sys
from threading import Event
import unittest
from unittest.mock import patch

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(PLUGINS / name) for name in ("simulation", "teaching")] + sys.path):
    from vvpulse_simulation import circuit as c
    from vvpulse_teaching import _buck_model, _buck_rows


def switched(kind):
    return c.compile_circuit({
        "schema": c.SCHEMA, "name": "test", "nodes": ["g", "a", "b"], "ground": "g",
        "elements": [
            dict(id="s", kind="V", p="a", n="g", channel="u"),
            dict(id="r", kind="S", p="a", n="b", ron=1, roff=4, channel="gate"),
            dict(id="z", kind=kind, p="b", n="g", value=1, initial=0.25),
        ],
        "probes": [dict(id="v", kind="voltage", p="b", n="g"),
                   dict(id="i", kind="current", element="z")],
    })


class SolverMethods(unittest.TestCase):
    def test_nonuniform_switched_rc_and_rl_right_limits(self):
        times = (17, 50_000_017, 165_000_017, 197_000_017, 200_000_018, 330_000_018)
        u = [3, -2, 4, 4, -1, 9]
        gate = [1, 0, 1, 0, 1, 0]
        for kind in ("C", "L"):
            model = switched(kind)
            state = 0.25
            exact = []
            for k, t in enumerate(times):
                r = 1 if gate[k] else 4
                # Right limit at t; the continuous state itself never jumps.
                if kind == "C":
                    exact.append((state, (u[k] - state) / r))
                    target, tau = u[k], r
                else:
                    exact.append((u[k] - r * state, state))
                    target, tau = u[k] / r, 1 / r
                if k + 1 < len(times):
                    state = target + (state - target) * exp(-(times[k+1] - t) / (1e9 * tau))
            errors = []
            for steps in (2, 4, 8, 16):
                trace = c.simulate(model, times, {"u": u, "gate": gate},
                                   method="trapezoidal", substeps=steps)
                self.assertEqual(trace.times_ns, times)
                values = list(zip(trace.values["v"], trace.values["i"]))
                self.assertEqual(values[0], exact[0])
                for k, (v, i) in enumerate(values):
                    self.assertAlmostEqual(v + i * (1 if gate[k] else 4), u[k], places=12)
                errors.append(max(abs(a - b) for pair, ref in zip(values, exact)
                                  for a, b in zip(pair, ref)))
            for coarse, fine in zip(errors, errors[1:]):
                self.assertAlmostEqual(coarse / fine, 4, delta=0.06)
            self.assertLess(errors[-1], 0.0002)

    def test_ideal_lc_energy_and_phase(self):
        # Both branches point from a to b. Nonzero initial current and voltage.
        model = c.compile_circuit({
            "schema": c.SCHEMA, "name": "LC", "nodes": ["g", "a", "b"], "ground": "g",
            "elements": [
                dict(id="vref", kind="V", p="g", n="b", value=2),
                dict(id="c", kind="C", p="a", n="b", value=1, initial=3),
                dict(id="l", kind="L", p="a", n="b", value=1, initial=4),
            ],
            "probes": [dict(id="v", kind="voltage", p="a", n="b"),
                       dict(id="i", kind="current", element="l")],
        })
        times = range(0, 100_000_000_001, 50_000_000)
        errors = []
        for n in (1, 2, 4):
            trace = c.simulate(model, times, substeps=n, method="trapezoidal")
            error = 0
            for ns, v, i in zip(times, trace.values["v"], trace.values["i"]):
                t = ns / 1e9
                error = max(error, abs(v - (3*cos(t) - 4*sin(t))), abs(i - (3*sin(t) + 4*cos(t))))
                self.assertAlmostEqual(v*v + i*i, 25, delta=1e-9)
            errors.append(error)
        self.assertLess(errors[-1], 0.007)
        self.assertAlmostEqual(errors[0] / errors[2], 16, delta=0.1)

    def test_large_step_rc_ringing_and_default_damping(self):
        model = switched("C")
        times = [0, 10**10, 2*10**10]
        drives = {"u": [0]*3, "gate": [1]*3}
        default = c.simulate(model, times, drives)
        self.assertEqual(default, c.simulate(model, times, drives, method="be"))
        self.assertAlmostEqual(default.values["v"][1], 0.25 / 11)
        trap = c.simulate(model, times, drives, method="trapezoidal")
        self.assertAlmostEqual(trap.values["v"][1], -0.25 * 2 / 3)
        self.assertAlmostEqual(trap.values["v"][2], 0.25 * 4 / 9)

    def test_buck_against_independent_analytic_reference(self):
        model = c.compile_circuit(_buck_model())
        rows = list(_buck_rows())
        times = range(0, 20_000_001, 1000)
        drives = {"gate_high": [row[1] for row in rows], "gate_low": [row[2] for row in rows]}
        measured = {"v": [row[3] for row in rows]}
        errors = []
        for n in (1, 2):
            result = c.simulate(model, times, drives, measured=measured,
                                method="trapezoidal", substeps=n)
            self.assertGreater(result.values["sw_v"][24], 23)
            self.assertLess(result.values["sw_v"][25], 0)
            errors.append(result.rmse["v"])
        self.assertLess(errors[0], 1.1e-6)
        self.assertAlmostEqual(errors[0] / errors[1], 4, delta=0.01)

    def test_validation_cancellation_and_factor_reuse(self):
        model = switched("L")
        drives = {"u": [1, 0], "gate": [1, 0]}
        for value in (None, False, 1, [], "BE", "trap", ""):
            with self.subTest(method=value), self.assertRaises(ValueError):
                c.simulate(model, [0, 1], drives, method=value)
        event = Event()
        with patch.object(event, "is_set", side_effect=[False]*6 + [True]):
            with self.assertRaises(CancelledError):
                c.simulate(model, [0, 1], drives, method="trapezoidal", substeps=64, cancel=event)
        with self.assertRaises(ValueError):
            c.simulate(model, range(16_000), method="trapezoidal", substeps=64)
        plan = c._plan(model)
        with patch.object(plan, "factor", wraps=plan.factor) as factor:
            c.simulate(model, range(100), {"u": [1]*100, "gate": [0, 1]*50},
                       method="trapezoidal", substeps=4)
            self.assertEqual(factor.call_count, 3)
