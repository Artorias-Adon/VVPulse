"""Physical and timing regressions for the local, two-clock co-simulator."""

import csv
import json
import math
import os
from concurrent.futures import CancelledError
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
with patch.object(sys, "path", [str(PLUGINS / p) for p in ("simulation", "logic", "recordings")] + sys.path):
    from vvpulse_logic import compile_graph
    from vvpulse_recordings.recording import read_recording
    from vvpulse_simulation import circuit, loop, loop_io
    from vvpulse_simulation.binding import Binding
    from vvpulse_simulation.circuit_io import analyze
    from vvpulse_simulation.schematic_model import Diagram


def rc():
    return {
        "schema": "vvpulse.loop/1", "name": "RC",
        "circuit": {
            "schema": "vvpulse.circuit/1", "name": "RC", "ground": "g",
            "nodes": ["g", "a", "b"],
            "elements": [
                dict(id="s", kind="V", p="a", n="g", channel="u"),
                dict(id="r", kind="R", p="a", n="b", value=1),
                dict(id="c", kind="C", p="b", n="g", value=1e-6, initial=0.25),
            ],
            "probes": [
                dict(id="v", kind="voltage", p="b", n="g"),
                dict(id="source", kind="voltage", p="a", n="g"),
                dict(id="i", kind="current", element="r"),
            ],
        },
        "logic": {
            "schema": "vvpulse.logic/2", "inputs": ["ref", "sense"], "sample_ns": 10,
            "input_units": {"ref": "V", "sense": "V"}, "output_units": {"drive": "V"},
            "nodes": [dict(id="drive", op="sub", args=["ref", "sense"])], "outputs": ["drive"],
        },
        "settings": dict(duration_ns=55, step_ns=7, substeps=2, method="trapezoidal"),
        "inputs": {"ref": dict(initial=1.5, at_ns=15, value=3), "sense": {"probe": "v"}},
        "drives": {"u": {"output": "drive"}},
    }


def bridge():
    data = rc()
    data["circuit"]["elements"][1:] = [
        dict(id="top", kind="S", p="a", n="b", ron=1, roff=99, channel="hi"),
        dict(id="bottom", kind="S", p="b", n="g", ron=1, roff=99, channel="lo"),
    ]
    data["circuit"]["probes"].pop()
    data["logic"].update(input_units={"ref": "1", "sense": "V"}, output_units={"drive": "1"},
                         nodes=[dict(id="drive", op="clamp", args=["ref"], min=-2, max=2)])
    data["inputs"]["ref"] = dict(initial=0.25, at_ns=15, value=0.5)
    data["drives"] = {"u": {"value": 1}, "hi": dict(pwm="drive", invert=False),
                      "lo": dict(pwm="drive", invert=True)}
    data["settings"].update(step_ns=6, duration_ns=37)
    return data


def workspace():
    return {
        "project": {
            "schema": "vvpulse.project/1", "name": "test",
            "nodes": [dict(id="a", name="node", x=0, y=0)], "links": [],
            "signals": [dict(node="a", id=key, name=key, unit="V")
                        for key in ("right", "left", "command")],
        },
        "targets": {"source": "right"},
        "input_targets": {"sense": "left"},
        "output_targets": {"drive": "command"},
    }


def compile_data(data):
    return loop.compile_loop(data, compiler=compile_graph)


class ClosedLoopNumerics(unittest.TestCase):
    def test_nonuniform_ticks_left_limits_and_step_between_ticks(self):
        data = rc()
        data["inputs"]["sense"] = {"probe": "source"}
        plan = compile_data(data)
        result = loop.run_loop(plan)
        trace = result.analysis.trace
        self.assertEqual(trace.times_ns, tuple(sorted({*range(0, 56, 7), *range(0, 56, 10), 55})))
        self.assertEqual(result.control_times_ns, (0, 10, 20, 30, 40, 50))
        self.assertEqual(result.inputs["ref"], (1.5, 1.5, 3, 3, 3, 3))
        self.assertEqual(result.inputs["sense"], (0, 1.5, 0, 3, 0, 3))
        self.assertEqual(result.outputs["drive"], (1.5, 0, 3, 0, 3, 0))
        self.assertEqual(trace.values["source"], tuple(result.outputs["drive"][t // 10] for t in trace.times_ns))
        self.assertEqual(trace.values["v"][0], 0.25)
        self.assertEqual(trace.values["i"][0], 1.25)
        self.assertEqual(result, loop.run_loop(plan))

    def test_feedback_convergence_against_exact_held_rc_response(self):
        # tau = 1000 ns, control every tau. Use the independent exact transition
        # with feedback sampled from the reference solution, never the test trace.
        data = rc()
        data["inputs"]["ref"] = dict(initial=1.5, at_ns=2000, value=3)
        data["logic"]["sample_ns"] = 1000
        data["settings"].update(duration_ns=5000, step_ns=100)
        expected = [0.25]
        for tick in range(5):
            u = (1.5 if tick < 2 else 3) - expected[-1]
            expected.append(u + (expected[-1] - u) * math.exp(-1))
        for method, ratio in (("be", 2), ("trapezoidal", 4)):
            errors = []
            for substeps in (1, 2, 4, 8):
                data["settings"].update(method=method, substeps=substeps)
                result = loop.run_loop(compile_data(data))
                errors.append(max(abs(x - y) for x, y in zip(result.inputs["sense"], expected, strict=True)))
                # The instantaneous solve on the right can round the continuous
                # capacitor voltage by a few ulps relative to its left limit.
                for x, y in zip(result.inputs["sense"], result.analysis.trace.values["v"][::10], strict=True):
                    self.assertAlmostEqual(x, y, places=13)
                self.assertEqual(result.control_times_ns[-1], 5000)
            self.assertAlmostEqual(errors[-2] / errors[-1], ratio, delta=0.08)
            self.assertLess(errors[-1], 0.005 if method == "be" else 1e-5)

    def test_explicit_delay_advances_only_at_control_ticks_and_resets(self):
        data = rc()
        data["logic"]["nodes"] = [dict(id="drive", op="delay", args=["ref"], initial=-1)]
        plan = compile_data(data)
        data["inputs"]["ref"]["initial"] = 99
        snapshot = plan.to_dict()
        snapshot["inputs"]["ref"]["initial"] = 42
        for _ in range(2):
            result = loop.run_loop(plan)
            self.assertEqual(result.outputs["drive"], (-1, 1.5, 1.5, 3, 3, 3))
            self.assertEqual(plan.to_dict()["inputs"]["ref"]["initial"], 1.5)

    def test_direct_current_source_and_signed_current_feedback(self):
        data = rc()
        data["circuit"]["elements"][0].update(kind="I", p="g", n="a")
        data["inputs"]["sense"] = {"probe": "i"}
        data["logic"].update(input_units={"ref": "A", "sense": "A"}, output_units={"drive": "A"})
        result = loop.run_loop(compile_data(data))
        for x, value in zip(result.inputs["sense"], (0, 1.5, 0, 3, 0, 3), strict=True):
            self.assertAlmostEqual(x, value)
        self.assertAlmostEqual(result.analysis.trace.values["i"][0], 1.5)

    def test_pwm_edges_complementary_polarity_and_initially_disabled_gates(self):
        result = loop.run_loop(compile_data(bridge()))
        record = result.analysis.record
        self.assertEqual(record.times_ns, (0, 3, 6, 10, 12, 13, 18, 20, 24, 25, 30, 35, 36, 37))
        self.assertEqual(result.control_times_ns, (0, 10, 20, 30))
        self.assertAlmostEqual(result.inputs["sense"][0], 0.5)
        self.assertAlmostEqual(result.analysis.trace.values["v"][0], 0.99)
        self.assertAlmostEqual(result.inputs["sense"][1], 0.01)
        for i, ns in enumerate(record.times_ns):
            high = ns % 10 < (2.5 if ns < 20 else 5)
            self.assertEqual((record.drives["hi"][i], record.drives["lo"][i]), (high, not high))

    def test_pwm_zero_one_and_direct_gate(self):
        for duty in (0, 1):
            data = bridge()
            data["inputs"]["ref"] = {"value": duty}
            data["drives"]["hi"] = {"output": "drive"}
            record = loop.run_loop(compile_data(data)).analysis.record
            self.assertEqual(record.times_ns, (0, 6, 10, 12, 18, 20, 24, 30, 36, 37))
            self.assertEqual(set(record.drives["hi"]), {duty})
            self.assertEqual(set(record.drives["lo"]), {1 - duty})
        data["inputs"]["ref"]["value"] = 0.5
        with self.assertRaisesRegex(ValueError, "门控"):
            loop.run_loop(compile_data(data))

    def test_out_of_range_or_unrepresentable_pwm_and_colliding_edges(self):
        for duty in (-1, 0.01, 0.91, 1.1):
            data = bridge()
            data["inputs"]["ref"] = {"value": duty}
            with self.subTest(duty=duty), self.assertRaisesRegex(ValueError, "0 ns.*PWM"):
                loop.run_loop(compile_data(data))
        data = bridge()
        data["logic"]["nodes"].append(dict(id="other", op="const", value=0.26))
        data["logic"]["outputs"].append("other")
        data["logic"]["output_units"]["other"] = "1"
        data["drives"]["lo"]["pwm"] = "other"
        with self.assertRaisesRegex(ValueError, "同一纳秒"):
            loop.run_loop(compile_data(data))

    def test_exact_grid_near_int64_limit_and_feedback_free_reference_run(self):
        data = rc()
        end = 2**63 - 1
        data["settings"].update(duration_ns=end, step_ns=end - 1, method="be")
        data["logic"]["sample_ns"] = end - 2
        data["inputs"]["sense"] = {"value": 0}
        data["drives"]["u"] = {"value": 3}
        result = loop.run_loop(compile_data(data))
        self.assertEqual(result.analysis.record.times_ns, (0, end - 2, end - 1, end))
        self.assertEqual(result.control_times_ns, (0, end - 2))

    def test_one_factorization_for_many_ticks_and_solver_substeps(self):
        data = rc()
        data["settings"].update(duration_ns=5000, step_ns=5, substeps=4)
        plan = compile_data(data)
        mna = circuit._plan(plan.circuit)
        with patch.object(mna, "factor", wraps=mna.factor) as factor:
            result = loop.run_loop(plan)
            self.assertEqual(len(result.control_times_ns), 501)
            self.assertEqual(factor.call_count, 1)


class LoopValidation(unittest.TestCase):
    def test_strict_bindings_and_settings(self):
        for field, changes in (
            ("inputs", {"extra": {"value": 0}}),
            ("inputs", {"sense": {"probe": "missing"}}),
            ("inputs", {"sense": {"probe": "i"}}),
            ("inputs", {"sense": {"probe": ["v"]}}),
            ("inputs", {"sense": {"probe": "v", "value": 0}}),
            ("inputs", {"sense": {"value": True}}),
            ("inputs", {"sense": {"value": math.inf}}),
            ("inputs", {"ref": dict(initial=0, value=1, at_ns=56)}),
            ("inputs", {"ref": dict(initial=0, value=1, at_ns=False)}),
            ("drives", {"extra": {"value": 0}}),
            ("drives", {"u": {"value": "1"}}),
            ("drives", {"u": {"output": ["drive"]}}),
            ("drives", {"u": {"output": "unknown"}}),
            ("drives", {"u": {"pwm": "drive", "invert": True}}),
            ("drives", {"u": {"output": "drive", "value": 2}}),
            ("settings", {"duration_ns": 0}), ("settings", {"duration_ns": 2**63}),
            ("settings", {"step_ns": 1.0}), ("settings", {"step_ns": 0}),
            ("settings", {"step_ns": 56}), ("settings", {"substeps": True}),
            ("settings", {"substeps": 65}), ("settings", {"method": "auto"}),
            ("settings", {"file": "unknown"}), ("logic", {"schema": "vvpulse.logic/1"}),
            ("logic", {"output_units": {"drive": "A"}}),
            ("circuit", {"path": "unused"}), ("logic", {"plugin": "unused"}),
        ):
            data = rc()
            data[field].update(changes)
            with self.subTest(field=field, changes=changes), self.assertRaises(ValueError):
                compile_data(data)
        for changes in ({"inputs": {}}, {"drives": {}}, {"unknown": {}}, {"workspace": None},
                        {"name": "\n"}, {"schema": "other"}, {"settings": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compile_data(rc() | changes)
        for item in ({"value": True}, {"value": 0.9}, {"pwm": "drive"}, dict(pwm="drive", invert=1)):
            data = bridge()
            data["drives"]["lo"] = item
            with self.subTest(item=item), self.assertRaises(ValueError):
                compile_data(data)
        with self.assertRaisesRegex(ValueError, "Logic"):
            loop.compile_loop(rc(), compiler=None)

    def test_no_silent_truncation_when_grids_or_logic_are_large(self):
        for limit in ({"MAX_ROWS": 12}, {"MAX_STEPS": 23}, {"MAX_INPUT_VALUES": 17},
                      {"MAX_LOGIC_WORK": 17}):
            with self.subTest(limit=limit), patch.multiple(loop, **limit), self.assertRaises(ValueError):
                compile_data(rc())
        data = rc()
        data["settings"]["duration_ns"] = 2**63 - 1
        with self.assertRaises(ValueError):
            compile_data(data)
        # Before adding PWM edges the sample and step grids share their endpoints.
        data = bridge()
        data["settings"].update(duration_ns=10, step_ns=10)
        data["inputs"]["ref"] = {"value": 0.25}
        for limit in ({"MAX_ROWS": 2}, {"MAX_STEPS": 2}, {"MAX_INPUT_VALUES": 6}):
            with self.subTest(limit=limit), patch.multiple(loop, **limit):
                plan = compile_data(data)
                with self.assertRaisesRegex(ValueError, "PWM"):
                    loop.run_loop(plan)
        data["inputs"]["ref"] = {"value": 1}
        with patch.object(loop, "MAX_ROWS", 2):
            self.assertEqual(loop.run_loop(compile_data(data)).analysis.trace.times_ns, (0, 10))

    def test_runtime_logic_error_has_precise_tick_and_no_partial_result(self):
        data = rc()
        data["inputs"]["ref"] = dict(initial=1, at_ns=12, value=0)
        data["logic"]["nodes"] = [dict(id="drive", op="div", args=["sense", "ref"])]
        plan = compile_data(data)
        with self.assertRaisesRegex(ValueError, "20 ns.*drive"):
            loop.run_loop(plan)

    def test_cancellation_progress_and_clean_restart(self):
        data = rc()
        data["settings"].update(duration_ns=3000, substeps=8)
        plan = compile_data(data)
        event, reports = Event(), []

        def progress(done, total):
            reports.append((done, total))
            if done:
                event.set()

        with self.assertRaises(CancelledError):
            loop.run_loop(plan, cancel=event, progress=progress)
        self.assertEqual(reports[0], (0, 3000))
        self.assertTrue(0 < reports[-1][0] < 3000)
        with self.assertRaises(CancelledError):
            loop.run_loop(plan, cancel=event)
        event.clear()
        reports.clear()
        result = loop.run_loop(plan, cancel=event, progress=lambda a, b: reports.append((a, b)))
        self.assertEqual(reports[-1], (3000, 3000))
        self.assertEqual(reports, sorted(set(reports)))
        self.assertEqual(result, loop.run_loop(plan))

    def test_workspace_unknown_units_stale_targets_and_duplicates(self):
        for change in ({"targets": {}}, {"targets": {"missing": "right"}},
                       {"targets": {"v": "missing"}}, {"targets": {"i": "right"}},
                       {"targets": {"v": "right", "source": "right"}},
                       {"input_targets": {"sense": "command"}},
                       {"output_targets": {"unknown": "command"}},
                       {"output_targets": {"drive": "missing"}},
                       {"input_targets": []}, {"project": {"path": "unknown"}}, {"extra": {}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_data(rc() | {"workspace": workspace() | change})
        data = rc() | {"workspace": workspace()}
        data["workspace"]["project"]["signals"][2]["unit"] = "1"
        with self.assertRaisesRegex(ValueError, "单位"):
            compile_data(data)
        result = loop.run_loop(compile_data(rc()))
        with self.assertRaisesRegex(ValueError, "workspace"):
            result.workspace_binding()
        data = rc() | {"workspace": workspace()}
        data["workspace"].pop("input_targets")
        data["workspace"].pop("output_targets")
        plan = compile_data(data)
        self.assertIsInstance(loop.run_loop(plan).workspace_binding(), Binding)
        with self.assertRaisesRegex(ValueError, "电路"):
            plan.workspace.bind(loop.run_loop(compile_data(bridge())).analysis)


class LoopFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "test.loop.json"
        self.output = self.root / "trace.csv"

    def test_schematic_layout_round_trip_and_explicit_parameter_edits(self):
        data = rc() | {"workspace": workspace()}
        sheet = Diagram.from_circuit(compile_data(data).circuit)
        draft = sheet.to_dict()
        draft["parts"][1].update(x=-177.25, y=291, turns=3)
        data["schematic"] = draft
        self.assertEqual(Diagram.from_dict(draft).to_dict(), draft)
        data["circuit"]["nodes"].reverse()
        plan = compile_data(data)
        plan.save(self.path)
        restored = compile_data(loop.load_loop(self.path))
        self.assertEqual(restored.to_dict(), data)
        self.assertEqual(loop.run_loop(restored).analysis, loop.run_loop(plan).analysis)
        # Stale layout values must be rejected on load. Only the parameter
        # editor explicitly refreshes the drawing after a confirmed change.
        data["circuit"]["elements"][1]["value"] = 8
        data["circuit"]["elements"][2].update(value=3e-6, initial=0.4)
        with self.assertRaisesRegex(ValueError, "原理图与电路"):
            compile_data(data)
        updated = loop.refresh_schematic(draft, data["circuit"])
        self.assertEqual(draft["parts"][1]["value"], 1)
        self.assertEqual(updated["parts"][1], draft["parts"][1] | {"value": 8})
        self.assertEqual(updated["parts"][2], draft["parts"][2] | {"initial": 0.4, "value": 3e-6})
        self.assertEqual(updated["wires"], draft["wires"])
        self.assertEqual(updated["labels"], draft["labels"])
        self.assertEqual(updated["probes"], draft["probes"])
        self.assertEqual(compile_data(data | {"schematic": updated}).to_dict()["schematic"], updated)

    def test_schematic_switch_parameters_and_structural_conflicts(self):
        data = bridge()
        draft = Diagram.from_circuit(compile_data(data).circuit).to_dict()
        data["circuit"]["elements"][1].update(ron=2, roff=100)
        updated = loop.refresh_schematic(draft, data["circuit"])
        self.assertEqual(updated["parts"][1], draft["parts"][1] | {"ron": 2, "roff": 100})
        for changes in ({"schema": "other"}, {"extra": []}, {"wires": []}, {"name": "other"},
                        {"probes": updated["probes"][:-1]}, {"parts": [None]}, {"ground": "s:p"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compile_data(data | {"schematic": updated | changes})
        for changes in ({"channel": "other"}, {"p": "b", "n": "a"}, {"id": "new"}):
            elements = list(data["circuit"]["elements"])
            elements[1] = elements[1] | changes
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                loop.refresh_schematic(updated, data["circuit"] | {"elements": elements})

    def test_bounded_json_unicode_bom_duplicate_and_invalid_tokens(self):
        data = rc() | {"name": "测试"}
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")
        self.assertEqual(loop.load_loop(self.path), data)
        for bad in (b'{"a":{"a":1,"a":2}}', b'{"x": NaN}', b'{"x": 1e999}', b'{"x": Infinity}',
                    b"[]", b"\xff\xfe", b"[" * 2000 + b"]" * 2000):
            self.path.write_bytes(bad)
            with self.subTest(bad=bad[:30]), self.assertRaises(ValueError):
                loop.read_json(self.path)
        self.path.write_bytes(b" " * (loop.MAX_FILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "4 MiB"):
            loop.load_loop(self.path)
        with self.assertRaises(ValueError):
            loop.load_loop(self.root)
        # Validate path strings only. Never resolve or attempt network/device I/O.
        for path in (r"\\server\share\file.json", r"\\.\NUL", "https://example.test/file",
                     "NUL.csv", "file.json:other.json"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                loop_io.local_file(path)

    def test_document_drive_and_controller_csv_round_trip_without_overwriting(self):
        data = bridge()
        data["circuit"]["elements"][0]["channel"] = "origin"
        data["drives"]["origin"] = data["drives"].pop("u")
        plan = compile_data(data)
        plan.save(self.path)
        self.assertEqual(loop.load_loop(self.path), data)
        result = loop.run_loop(compile_data(loop.load_loop(self.path)))
        analysis = result.analysis
        analysis.export(self.output)
        repeated = analyze(plan.circuit, self.output)
        self.assertEqual(repeated.trace, analysis.trace)
        self.assertEqual(repeated.record, analysis.record)
        self.assertEqual(repeated.record.origin, "synthetic_loop")
        self.assertEqual(repeated.runtime_at(0).latest("model:v").quality, "simulation_synthetic")
        controls = self.root / "controls.csv"
        result.export_controls(controls)
        with controls.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(tuple(int(row["time_ns"]) for row in rows), result.control_times_ns)
        self.assertEqual(tuple(float(row["input:sense"]) for row in rows), result.inputs["sense"])
        self.assertEqual(tuple(float(row["output:drive"]) for row in rows), result.outputs["drive"])
        self.assertEqual({row["origin"] for row in rows}, {"synthetic_loop"})
        for save, path in ((plan.save, self.path), (analysis.export, self.output), (result.export_controls, controls)):
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                save(path)
            self.assertEqual(before, path.read_bytes())
        with self.assertRaises(ValueError):
            plan.save(self.root / "test.json")

    def test_two_clock_recording_has_only_real_ticks_and_matches_each_snapshot(self):
        data = rc() | {"workspace": workspace()}
        data["inputs"]["sense"] = {"probe": "source"}
        result = loop.run_loop(compile_data(data))
        binding = result.workspace_binding()
        binding.export(self.output)
        recording = read_recording(binding.project, self.output)
        self.assertEqual(binding.sample_count, len(recording.times) + 2 * len(result.control_times_ns))
        self.assertEqual(recording.times, result.analysis.trace.times_ns)
        self.assertEqual(tuple(s.timestamp_ns for s in recording.samples["left"]), result.control_times_ns)
        for index, t in enumerate(recording.times):
            frame = binding.runtime_at(index)
            self.assertEqual(frame.snapshot(), recording.runtime_at(index).snapshot())
            self.assertEqual(frame.latest("right").timestamp_ns, t)
            self.assertEqual(frame.latest("left").timestamp_ns, t // 10 * 10)
            self.assertEqual(frame.latest("command").timestamp_ns, t // 10 * 10)
            self.assertTrue(all(s.quality == "simulation_synthetic" for s in frame.snapshot().values()))
        self.assertEqual(binding.runtime_at(0).latest("right").value, 1.5)
        self.assertEqual(binding.runtime_at(0).latest("left").value, 0.0)

    def test_recording_limits_and_no_partial_or_formula_exports(self):
        result = loop.run_loop(compile_data(rc() | {"workspace": workspace()}))
        binding = result.workspace_binding()
        with patch("vvpulse_simulation.loop_workspace.MAX_SAMPLES", binding.sample_count - 1):
            with self.assertRaises(ValueError):
                binding.export(self.output)
        for save in (result.export_controls, binding.export):
            event = Event()
            with self.assertRaises(CancelledError):
                save(self.output, cancel=event, progress=lambda a, b: event.set())
            self.assertFalse(self.output.exists())
        project = workspace()
        project["project"]["signals"][2]["id"] = "=x"
        project["output_targets"]["drive"] = "=x"
        bad = loop.run_loop(compile_data(rc() | {"workspace": project}))
        with self.assertRaisesRegex(ValueError, "公式"):
            bad.workspace_binding().export(self.output)
        self.assertFalse(self.output.exists())

    def test_cli_json_with_optional_logic_absent_and_replay_without_logic(self):
        data = rc() | {"workspace": workspace()}
        self.path.write_text(json.dumps(data), encoding="utf-8")

        def invoke(*args, code=0, logic=True):
            dirs = ["simulation", "logic"] if logic else ["simulation"]
            env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(PLUGINS / p) for p in dirs))
            proc = subprocess.run([sys.executable, "-B", "-S", "-m", "vvpulse_simulation", *args, "--json"],
                                  cwd=ROOT, env=env, capture_output=True, timeout=15)
            self.assertEqual(proc.returncode, code, proc.stderr)
            return json.loads(proc.stdout)

        self.assertIn("Logic", invoke("validate-loop", self.path, code=1, logic=False)["error"])
        valid = invoke("validate-loop", self.path)
        self.assertEqual(valid["control_count"], 6)
        self.assertTrue(valid["synthetic"])
        self.assertFalse(self.output.exists())
        summary = invoke("loop", self.path, "--output", self.output)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["origin"], "synthetic_loop")
        self.assertFalse(invoke("loop", self.path, "--output", self.output, code=1)["ok"])
        model = self.root / "model.circuit.json"
        model.write_text(json.dumps(data["circuit"]), encoding="utf-8")
        replay = invoke("circuit", model, self.output, logic=False)
        self.assertTrue(replay["synthetic"])
        self.assertEqual(replay["probes"], summary["probes"])
        recording = invoke("loop", self.path, "--recording", self.root / "recording.csv")
        self.assertEqual(recording["recording_samples"], summary["rows"] + 2 * valid["control_count"])
        self.assertTrue(invoke("loop", self.path, "--controls", self.root / "ticks.csv")["ok"])
        self.path.write_text(json.dumps(rc()), encoding="utf-8")
        self.assertFalse(invoke("loop", self.path, "--recording", self.root / "missing.csv", code=1)["ok"])
        self.assertFalse((self.root / "missing.csv").exists())
