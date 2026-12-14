"""Compile and step pure synthetic graphs. The C tests run in temporary folders."""

import contextlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "plugins" / "logic"
with patch.object(sys, "path", [str(SOURCE), *sys.path]):
    from vvpulse_logic import compile_graph, provider, read_json
    from vvpulse_logic.__main__ import main, _series
    from vvpulse_logic.compiler import MAX_SLOTS

CC = shutil.which("gcc") or shutil.which("cc")


def graph():
    return {
        "schema": "vvpulse.logic/2", "name": "离散累加", "sample_ns": 100_000,
        "inputs": ["u", "scale"], "input_units": {"u": "V", "scale": "1"},
        "nodes": [
            {"id": "z", "op": "delay", "args": ["limited"], "initial": -1.5},
            {"id": "prev", "op": "delay", "args": ["z"], "initial": 4},
            {"id": "limited", "op": "clamp", "args": ["sum"], "min": -2.0, "max": 3},
            {"id": "sum", "op": "add", "args": ["z", "u"]},
            {"id": "output", "op": "div", "args": ["limited", "scale"]},
        ],
        "outputs": ["output", "prev", "z"],
        "output_units": {"output": "V", "prev": "V", "z": "V"},
    }


def inputs(u, scale=1):
    return {"u": u, "scale": scale}


class DiscreteTests(unittest.TestCase):
    def test_help_catalog_and_headless_import(self):
        from vvpulse.help_catalog import read_guide
        guide = read_guide(SOURCE / "vvpulse_logic" / "help", "logic")
        self.assertTrue(guide.available)
        self.assertIn("闭环", guide.topics[0].blocks[0].text)
        check = ("import sys; import vvpulse_logic.__main__; "
                 "assert 'PySide6' not in sys.modules and 'vvpulse_logic.editor' not in sys.modules")
        subprocess.run([sys.executable, "-B", "-S", "-c", check], check=True,
                       cwd=SOURCE.parents[1], env={**os.environ, "PYTHONPATH": str(SOURCE)},
                       timeout=10)

    def test_provider_and_immutable_program(self):
        graph_data = graph()
        self.assertIs(provider.capabilities["compile_graph", 1], compile_graph)
        plan = compile_graph(graph_data)
        graph_data["input_units"]["u"] = "A"
        graph_data["nodes"][0]["initial"] = 77
        graph_data["outputs"].clear()
        self.assertEqual(plan.sample_ns, 100_000)
        self.assertEqual(plan.slot_count, 7)
        self.assertEqual(plan.inputs, ("u", "scale"))
        self.assertEqual(plan.outputs, ("output", "prev", "z"))
        self.assertEqual(plan.input_units["u"], "V")
        self.assertEqual(plan.name, "离散累加")
        with self.assertRaises(TypeError):
            plan.output_units["z"] = "1"
        expected = {"output": 0.5, "prev": 4, "z": -1.5}
        a, b = plan.new_session(), plan.new_session()
        self.assertEqual(a.step(inputs(2)), expected)
        self.assertEqual(a.step(inputs(5)), {"output": 3, "prev": -1.5, "z": 0.5})
        self.assertEqual(b.step(inputs(2)), expected)
        self.assertEqual(a.step(inputs(-10)), {"output": -2, "prev": 0.5, "z": 3})
        self.assertEqual(plan.run(inputs(2)), expected)
        self.assertEqual(plan.run(inputs(2)), expected)
        a.reset()
        self.assertEqual(a.snapshot(), {})
        self.assertEqual(a.step(inputs(2)), expected)

    def test_failure_does_not_commit_or_change_snapshot(self):
        session = compile_graph(graph()).new_session()
        with self.assertRaisesRegex(ValueError, "output.*除数"):
            session.step(inputs(2, -0.0))
        self.assertEqual(session.snapshot(), {})
        session.step(inputs(2))
        snapshot = session.snapshot()
        self.assertEqual(snapshot["sum"], 0.5)
        session.snapshot()["z"] = 1e10
        for bad in [inputs(1, 0), inputs(1, 1e-320), inputs(False), inputs("42"), inputs(10**400),
                    inputs(math.inf), inputs(math.nan), inputs(1) | {"extra": 1}, {"u": 1, "bad": 2}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                session.step(bad)
            self.assertEqual(session.snapshot(), snapshot)
        self.assertEqual(session.step(inputs(1)), {"output": 1.5, "prev": -1.5, "z": 0.5})

    def test_delay_cycle_and_self_loop(self):
        data = graph()
        data["nodes"][0]["args"] = ["prev"]
        session = compile_graph(data).new_session()
        for z, prev in [(-1.5, 4), (4, -1.5), (-1.5, 4)]:
            values = session.step(inputs(0))
            self.assertEqual([values["z"], values["prev"]], [z, prev])
        data["nodes"][0]["args"] = ["z"]
        session = compile_graph(data).new_session()
        self.assertEqual([session.step(inputs(9))["z"] for _ in range(3)], [-1.5] * 3)
        data["nodes"][0]["args"] = ["u"]
        session = compile_graph(data).new_session()
        self.assertEqual([session.step(inputs(i))["z"] for i in range(3)], [-1.5, 0, 1])

    def test_schema_validation_and_cycle_diagnostics(self):
        for change in (
            {"sample_ns": 0}, {"sample_ns": 1.5}, {"sample_ns": True}, {"sample_ns": 2**63},
            {"name": ""}, {"name": None}, {"name": "\x00"}, {"script": "bad"},
            {"input_units": []}, {"input_units": {"u": "V"}}, {"input_units": {"u": 42, "scale": "1"}},
            {"output_units": graph()["output_units"] | {"extra": "V"}},
            {"outputs": ["u"], "output_units": {"u": "A"}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_graph(graph() | change)
        for field in ("input_units", "output_units", "sample_ns"):
            data = graph()
            data.pop(field)
            with self.assertRaises(ValueError):
                compile_graph(data)
        for index, change in (
            (0, {"args": []}), (0, {"args": ["missing"]}), (0, {"initial": False}),
            (0, {"initial": math.inf}), (0, {"value": 4}), (2, {"min": 4}),
            (2, {"min": math.nan}), (2, {"max": 10**500}), (2, {"args": ["sum", "sum"]}),
            (2, {"op": []}), (3, {"args": ["limited", "u"]}),
        ):
            data = graph()
            node = data["nodes"][index]
            node.update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, node["id"] + "|limited"):
                compile_graph(data)
        data = graph()
        data["nodes"][3]["args"] = ["limited", "u"]
        with self.assertRaisesRegex(ValueError, "代数环"):
            compile_graph(data)
        legacy = {k: data[k] for k in ("inputs", "nodes", "outputs")}
        with self.assertRaisesRegex(ValueError, "不支持"):
            compile_graph(legacy | {"schema": "vvpulse.logic/1"})

    def test_no_delay_direct_output_and_signed_zero(self):
        data = graph()
        del data["name"]
        data.update(nodes=[{"id": "y", "op": "clamp", "args": ["u"], "min": 0, "max": 0}],
                    outputs=["u", "y"], output_units={"u": "V", "y": "V"})
        plan = compile_graph(data)
        self.assertIsNone(plan.name)
        self.assertEqual(math.copysign(1.0, plan.run(inputs(-0.0))["y"]), -1)
        self.assertNotIn("z[0];", plan.c99())

    def test_resource_limits_and_iterative_deep_chain(self):
        nodes = [{"id": str(i), "op": "add", "args": [str(i - 1) if i else "u", "scale"]}
                 for i in range(MAX_SLOTS - 2)]
        last = nodes[-1]["id"]
        data = graph() | {"nodes": nodes[::-1], "outputs": [last], "output_units": {last: "A"}}
        plan = compile_graph(data)
        self.assertEqual(plan.run(inputs(0))[last], len(nodes))
        with self.assertRaisesRegex(ValueError, "多拍输入过大"):
            _series(plan, [inputs(0)] * 3000)
        data["nodes"].append({"id": "extra", "op": "const", "value": 1})
        with self.assertRaisesRegex(ValueError, "4096"):
            compile_graph(data)
        with tempfile.TemporaryDirectory() as tmp, patch("vvpulse_logic.compiler.MAX_FILE_BYTES", 15):
            file = Path(tmp) / "too-long.json"
            file.write_text(" " * 15 + "0", "utf-8")
            with self.assertRaisesRegex(ValueError, "MiB"):
                read_json(file)

    def test_cli(self):
        def invoke(*args, status=0):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(main([*map(str, args), "--json"]), status)
            return json.loads(stream.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "graph.logic.json"
            values = Path(tmp) / "inputs.json"
            dest = Path(tmp) / "test.c"
            source.write_text(json.dumps(graph()), "utf-8")
            data = invoke("validate", source)
            self.assertEqual(data["schema"], "vvpulse.logic/2")
            self.assertEqual(data["sample_ns"], 100_000)
            self.assertEqual(data["input_units"], graph()["input_units"])
            values.write_text(json.dumps(inputs(2)), "utf-8")
            self.assertEqual(invoke("run", source, values)["values"]["output"], 0.5)
            values.write_text(json.dumps([inputs(2), inputs(1)]), "utf-8")
            self.assertEqual([v["output"] for v in invoke("series", source, values)["values"]], [0.5, 1.5])
            values.write_text(json.dumps([inputs(2), inputs(1, 0)]), "utf-8")
            failure = invoke("series", source, values, status=1)
            self.assertIn("第 2 拍", failure["error"])
            self.assertNotIn("values", failure)
            self.assertTrue(invoke("export", source, dest)["ok"])
            self.assertEqual(dest.read_text("ascii"), compile_graph(graph()).c99())

    def test_no_user_strings_in_c(self):
        data = graph()
        name = '*/ user_string(); /*'
        data["name"] = data["nodes"][-1]["id"] = data["outputs"][0] = name
        data["output_units"][name] = data["output_units"].pop("output")
        self.assertEqual(compile_graph(data).c99(), compile_graph(graph()).c99())

    @unittest.skipUnless(CC, "requires an installed C99 compiler")
    def test_c99_matches_python_and_commits_atomically(self):
        plan = compile_graph(graph())
        harness = r"""
#include <stdio.h>
int main(void) {
    vvpulse_state state;
    double y[3], bad[] = {-3, -0.0};
    double rows[][2] = {{2, 1}, {5, 0.4}, {-10, 1}, {2.1, 2.2}};
    if (vvpulse_reset(NULL) != 1 || vvpulse_reset(&state)) return 1;
    for (int i = 0; i < 4; ++i) {
        if (vvpulse_step(&state, rows[i], 2, y, 3)) return 2;
        printf("%.17g %.17g %.17g\n", y[0], y[1], y[2]);
        double copy[] = {y[0], y[1], y[2]};
        if (vvpulse_step(&state, bad, 2, y, 3) != 3) return 3;
        bad[1] = INFINITY;
        if (vvpulse_step(&state, bad, 2, y, 3) != 2) return 4;
        bad[1] = 0;
        if (vvpulse_step(&state, bad, 1, y, 3) != 1) return 5;
        for (int j = 0; j < 3; ++j) if (y[j] != copy[j]) return 6;
    }
    if (vvpulse_reset(&state) || vvpulse_step(&state, rows[0], 2, y, 3)) return 7;
    printf("%.17g %.17g %.17g\n", y[0], y[1], y[2]);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "check.c"
            exe = Path(tmp) / ("check.exe" if os.name == "nt" else "check")
            source.write_text(plan.c99() + harness, encoding="ascii")
            subprocess.run([CC, "-std=c99", "-O2", "-Wall", "-Wextra", "-pedantic", "-Werror",
                            str(source), "-o", str(exe), "-lm"], cwd=tmp, check=True, timeout=30)
            rows = subprocess.check_output([str(exe)], cwd=tmp, text=True, timeout=10).splitlines()
        session = plan.new_session()
        expected = [session.step(inputs(u, scale)) for u, scale in [(2, 1), (5, .4), (-10, 1), (2.1, 2.2)]]
        for row, values in zip(rows, [*expected, expected[0]], strict=True):
            self.assertEqual(list(map(float, row.split())), list(values.values()))
