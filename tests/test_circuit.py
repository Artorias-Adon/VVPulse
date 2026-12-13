"""Synthetic circuits with independently derived solutions and conservation checks."""

import json
import math
from pathlib import Path
import sys
import tempfile
from concurrent.futures import CancelledError
from threading import Event
import unittest
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation import circuit as c

SECOND = 10**9


def element(key, kind, p, n, **parameters):
    return dict(id=key, kind=kind, p=p, n=n, **parameters)


def voltage(key, p, n="g"):
    return dict(id=key, kind="voltage", p=p, n=n)


def current(key, branch):
    return dict(id=key, kind="current", element=branch)


def network(nodes, elements, probes):
    return dict(schema="vvpulse.circuit/1", name="测试", ground="g", nodes=["g", *nodes],
                elements=elements, probes=probes)


def series(kind="C", initial=0.0):
    return network(["a", "b"], [
        element("src", "V", "a", "g", channel="input_v"),
        element("r", "R", "a", "b", value=2),
        element("storage", kind, "b", "g", value=0.5 if kind == "C" else 2, initial=initial),
    ], [voltage("v", "b"), current("i", "storage"), current("source_i", "src")])


def uniform(steps):
    return [i * SECOND // steps for i in range(steps + 1)]


class TransientTests(unittest.TestCase):
    def test_analytic_rc_rl_and_first_order_convergence(self):
        for kind in ("C", "L"):
            device = c.compile_circuit(series(kind, initial=0.25))
            expected = 3.0 if kind == "C" else 1.5
            key = "v" if kind == "C" else "i"
            errors = []
            for steps in (50, 100, 200, 400):
                times = uniform(steps)
                result = c.simulate(device, times, {"input_v": [3] * len(times)})
                self.assertAlmostEqual(result.values[key][0], 0.25)
                exact = [expected + (0.25 - expected) * math.exp(-t / SECOND) for t in times]
                errors.append(max(abs(a - b) for a, b in zip(result.values[key], exact)))
                for voltage_b, i, source_i in zip(*result.values.values()):
                    self.assertAlmostEqual(3.0, voltage_b + 2 * i)
                    self.assertAlmostEqual(i, -source_i)
            self.assertLess(errors[-1], 0.0014)
            for bigger, smaller in zip(errors, errors[1:]):
                self.assertAlmostEqual(bigger / smaller, 2, delta=0.04)

    def test_critically_damped_series_rlc(self):
        device = c.compile_circuit(network(["a", "b", "c"], [
            element("V", "V", "a", "g", value=1),
            element("R", "R", "a", "b", value=2),
            element("L", "L", "b", "c", value=1),
            element("C", "C", "c", "g", value=1),
        ], [voltage("v", "c"), current("i", "L"), current("ic", "C")]))
        result = c.simulate(device, uniform(1000))
        for k, ns in enumerate(result.times_ns):
            t = ns / SECOND
            self.assertAlmostEqual(result.values["v"][k], 1 - (1 + t) * math.exp(-t), delta=0.0002)
            self.assertAlmostEqual(result.values["i"][k], t * math.exp(-t), delta=0.0003)
            self.assertAlmostEqual(result.values["i"][k], result.values["ic"][k])

    def test_charge_transfer_no_external_source(self):
        device = c.compile_circuit(network(["a", "b"], [
            element("c1", "C", "a", "g", value=1, initial=1),
            element("c2", "C", "b", "g", value=1),
            element("link", "R", "a", "b", value=1),
        ], [voltage("left", "a"), voltage("right", "b"), voltage("diff", "a", "b")]))
        result = c.simulate(device, uniform(1000))
        for left, right, diff in zip(*result.values.values()):
            self.assertAlmostEqual(left + right, 1)
            self.assertAlmostEqual(left - right, diff)
        self.assertAlmostEqual(result.values["diff"][-1], math.exp(-2), delta=0.0003)
        zero = c.simulate(c.compile_circuit(series()), [0, 1, 2], {"input_v": [0] * 3})
        self.assertTrue(all(value == 0 for column in zero.values.values() for value in column))

    def test_multiple_sources_current_sign_and_probe_direction(self):
        device = c.compile_circuit(network(["a", "b", "c"], [
            element("V1", "V", "a", "g", channel="feed"),
            element("V2", "V", "b", "g", value=-1),
            element("R1", "R", "a", "c", value=2),
            element("R2", "R", "b", "c", value=1),
            element("R3", "R", "c", "g", value=4),
            element("I", "I", "g", "c", channel="injection"),
        ], [voltage("v", "c"), voltage("inverse", "g", "c"), current("j", "I")]))
        self.assertEqual(device.channels, ("feed", "injection"))
        self.assertEqual([p.unit for p in device.probes], ["V", "V", "A"])
        data = c.simulate(device, [0, 1], {"feed": [4, 2], "injection": [1, -2]})
        self.assertEqual(data.values["j"], (1, -2))
        self.assertAlmostEqual(data.values["v"][0], 8 / 7)
        self.assertAlmostEqual(data.values["inverse"][1], 8 / 7)

    def test_nonuniform_time_source_jump_and_measurement(self):
        circuit = c.compile_circuit(series())
        origin = 2**63 - 1 - 3 * SECOND
        times = [origin, origin + SECOND, origin + 3 * SECOND]
        result = c.simulate(circuit, times, {"input_v": [6, 0, 1]},
                            measured={"v": [0, 2, 3], "i": [3, -1.5, 0]})
        self.assertEqual(result.values["v"], (0, 3, 1))
        self.assertEqual(result.values["i"], (3, -1.5, 0))
        self.assertEqual(result.errors["v"], (0, 1, -2))
        self.assertAlmostEqual(result.rmse["v"], math.sqrt(5 / 3))
        self.assertEqual(result.rmse["i"], 0)
        self.assertNotIn("source_i", result.errors)
        rl = c.simulate(c.compile_circuit(series("L")), times, {"input_v": [4, 0, 3]})
        self.assertAlmostEqual(rl.values["i"][1], 1)
        self.assertAlmostEqual(rl.values["v"][1], -2)

    def test_integer_step_cache_reuse_and_eviction(self):
        device = c.compile_circuit(series())
        intervals = [1, 1, 2, 2, 1, *range(3, c.LU_CACHE_SIZE + 3), 1]
        times = [0]
        for dt in intervals:
            times.append(times[-1] + dt)
        plan = c._plan(device)
        with patch.object(plan, "factor", wraps=plan.factor) as factor:
            c.simulate(device, times, {"input_v": [1] * len(times)})
            self.assertEqual(factor.call_count, len(set(intervals)) + 1)

    def test_progress_and_cancel(self):
        device = c.compile_circuit(series())
        event = Event()
        calls = []

        def progress(done, total):
            calls.append((done, total))
            if done:
                event.set()

        values = {"input_v": [1] * 301}
        with self.assertRaises(CancelledError):
            c.simulate(device, uniform(300), values, cancel=event, progress=progress)
        self.assertEqual(calls, [(0, 301), (128, 301)])
        with self.assertRaises(CancelledError):
            c.simulate(device, uniform(300), values, cancel=event)
        c.simulate(device, uniform(300), values, progress=lambda a, b: calls.append((a, b)))
        self.assertEqual(calls[-1], (301, 301))


class ValidationTests(unittest.TestCase):
    def test_load_json_and_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "circuit.json"
            path.write_text(json.dumps(series()), encoding="utf-8-sig")
            self.assertEqual(c.load_circuit(path), c.compile_circuit(series()))
            for bad in ('{"a":1,"a":2}', " " * (c.MAX_FILE_BYTES + 1)):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    c.load_circuit(path)

    def test_invalid_schema_parameters_and_connections(self):
        original = series()
        for change in (
            {"schema": "unknown"}, {"script": "x"}, {"ground": "other"},
            {"nodes": ["g", "a", "a"]}, {"nodes": ["g", "a", "b", "unused"]},
            {"elements": []}, {"probes": []}, {"probes": [current("i", "unknown")]},
            {"nodes": ["x"] * (c.MAX_NODES + 1)},
            {"elements": original["elements"] * c.MAX_ELEMENTS},
            {"probes": original["probes"] * c.MAX_PROBES},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                c.compile_circuit(original | change)
        for index, change in (
            (0, {"channel": "time_s"}), (0, {"channel": "measured_v"}),
            (0, {"path": "input.csv"}), (0, {"value": 1}), (1, {"value": True}),
            (1, {"initial": 0}), (1, {"kind": "D"}), (1, {"p": "b"}),
            (1, {"p": "other"}), (1, {"id": "src"}), (2, {"initial": math.inf}),
            (1, {"value": -1}), (2, {"value": 0}), (2, {"value": math.nan}),
        ):
            obj = series()
            obj["elements"][index].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                c.compile_circuit(obj)

    def test_unsupported_topologies(self):
        for elements in (
            [element("i", "I", "a", "g", value=1)],
            [element("l", "L", "a", "g", value=1)],
            [element("v", "V", "a", "g", value=1), element("c", "C", "a", "g", value=1)],
        ):
            with self.assertRaisesRegex(ValueError, "奇异"):
                c.compile_circuit(network(["a"], elements, [voltage("v", "a")]))

    def test_bad_input_lengths_time_and_arithmetic(self):
        device = c.compile_circuit(series())
        for times in ([0], [0, 0], [1, 0], [-1, 1], [0, True], [0, 1.5], [0, 2**63],
                      range(c.MAX_ROWS + 1)):
            with self.assertRaises(ValueError):
                c.simulate(device, times, {"input_v": [0] * len(times)})
        for drives in (None, {"input_v": [1]}, {"bad": [1, 2]}, {"input_v": [1, False]},
                       {"input_v": [math.inf, 0]}, {"input_v": ["1", 2]}):
            with self.assertRaises(ValueError):
                c.simulate(device, [0, 1], drives)
        for measured in ({"unknown": [1, 2]}, {"i": [1]}, {"v": [1, math.nan]}):
            with self.assertRaises(ValueError):
                c.simulate(device, [0, 1], {"input_v": [1, 2]}, measured=measured)
        obj = series()
        obj["elements"][2]["value"] = 5e-324
        with self.assertRaises(ValueError):
            c.simulate(c.compile_circuit(obj), [0, SECOND], {"input_v": [1, 1]})
