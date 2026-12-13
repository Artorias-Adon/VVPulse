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
    from vvpulse_logic import compile_graph, provider
    from vvpulse_logic.__main__ import main
    from vvpulse_logic.compiler import parse_json

CC = shutil.which("gcc") or shutil.which("cc")


def graph():
    return {
        "schema": "vvpulse.logic/1",
        "inputs": ["a", "b"],
        "nodes": [
            {"id": "result", "op": "div", "args": ["delta", "b"]},
            {"id": "delta", "op": "sub", "args": ["square", "bias"]},
            {"id": "bias", "op": "const", "value": 0.3},
            {"id": "square", "op": "mul", "args": ["sum", "sum"]},
            {"id": "sum", "op": "add", "args": ["a", "b"]},
        ],
        "outputs": ["result", "square"],
    }


class LogicTests(unittest.TestCase):
    def test_program_reuse_and_output_order(self):
        obj = graph()
        plan = compile_graph(obj)
        obj["nodes"].clear()
        self.assertEqual(plan.slot_count, 7)
        for a, b in ((1.25, -3.5), (0, 1), (-2.5, 2.5)):
            result = plan.run({"b": b, "a": a})
            square = (a + b) ** 2
            self.assertEqual(list(result), ["result", "square"])
            self.assertAlmostEqual(result["result"], (square - 0.3) / b)
            self.assertEqual(result["square"], square)

    def test_invalid_data(self):
        for change in (
            {"schema": "invalid"}, {"inputs": ["a", "a"]}, {"extra": "ignored"},
            {"outputs": ["missing"]}, {"outputs": []}, {"nodes": [None]},
            {"nodes": [{"id": "result", "op": "const", "value": math.inf}],
             "outputs": ["result"]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_graph(graph() | change)
        for change in (
            {"id": "a"}, {"op": "other"}, {"args": ["a"]}, {"args": ["a", "missing"]},
            {"args": ["result", "b"]}, {"args": ["delta", "a"]}, {"script": "other"},
        ):
            obj = graph()
            obj["nodes"][-1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_graph(obj)
        with self.assertRaises(ValueError):
            parse_json('{"a":2,"a":1}')
        plan = compile_graph(graph())
        for values in (None, {}, {"a": 1, "b": 1, "x": 2}, {"a": 3, "b": -0.0},
                       {"a": 1e308, "b": 2}, {"a": True, "b": 1}, {"a": math.nan, "b": 0.3}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                plan.run(values)

    def test_ids_never_reach_c(self):
        obj = graph()
        name = '*/ injected_token(); /*'
        obj["nodes"][0]["id"] = obj["outputs"][0] = name
        self.assertEqual(compile_graph(obj).c99(), compile_graph(graph()).c99())

    @unittest.skipUnless(CC, "requires an installed C99 compiler")
    def test_c99_matches_reference(self):
        plan = compile_graph(graph())
        harness = r"""
#include <stdio.h>
int main(void) {
    double tests[][2] = {{1.25,-3.5}, {0,1}, {-2.5,2.5}};
    double y[2];
    for (int i=0; i<3; ++i) {
        if (vvpulse_eval(tests[i],2,y,2)) return 1;
        printf("%.17g %.17g\n", y[0], y[1]);
    }
    double invalid[] = {2, -0.0};
    if (vvpulse_eval(invalid,2,y,2) != 3) return 2;
    if (vvpulse_eval(invalid,1,y,2) != 1) return 3;
    invalid[1] = INFINITY;
    if (vvpulse_eval(invalid,2,y,2) != 2) return 4;
    invalid[1] = 1e308;
    if (vvpulse_eval(invalid,2,y,2) != 2) return 5;
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "check.c"
            exe = Path(tmp) / ("check.exe" if os.name == "nt" else "check")
            src.write_text(plan.c99() + harness, encoding="ascii")
            subprocess.run([CC, "-std=c99", "-O2", "-Wall", "-Wextra", "-pedantic",
                            str(src), "-o", str(exe), "-lm"], cwd=tmp, check=True, timeout=30)
            rows = subprocess.check_output([str(exe)], cwd=tmp, text=True, timeout=10).splitlines()
        for row, (a, b) in zip(rows, ((1.25, -3.5), (0, 1), (-2.5, 2.5)), strict=True):
            expected = plan.run({"a": a, "b": b})
            self.assertEqual(list(map(float, row.split())), list(expected.values()))

    def test_cli(self):
        def invoke(*args, status=0):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(main([*map(str, args), "--json"]), status)
            return json.loads(stream.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test.logic.json"
            values = Path(tmp) / "inputs.json"
            dest = Path(tmp) / "output.c"
            src.write_text(json.dumps(graph()), encoding="utf-8")
            values.write_text('{"a":2,"b":3}', encoding="utf-8")
            self.assertEqual(invoke("validate", src)["slots"], 7)
            self.assertEqual(invoke("run", src, values)["values"]["square"], 25)
            self.assertTrue(invoke("export", src, dest)["ok"])
            self.assertFalse(invoke("export", src, dest, status=1)["ok"])
            self.assertEqual(dest.read_text("ascii"), compile_graph(graph()).c99())


class PreviewTests(unittest.TestCase):
    def test_cancel_edit_and_preview(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog
        from vvpulse_logic.preview import Preview

        app = QApplication.instance() or QApplication([])
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")):
            self.assertIsNone(provider.open(None))
        dialog = Preview(None, compile_graph(graph()))
        dialog.calculate()
        self.assertFalse(dialog.submit.isEnabled())
        dialog.editor.setPlainText('{"a":2,"b":3}')
        dialog.calculate()
        self.assertTrue(dialog.submit.isEnabled())
        self.assertEqual(dialog.runtime.latest("out_1").value, 25)
        dialog.editor.clear()
        self.assertIsNone(dialog.runtime)
        self.assertFalse(dialog.submit.isEnabled())
        dialog.deleteLater()
        app.processEvents()
