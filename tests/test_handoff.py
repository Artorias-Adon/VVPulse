"""Synthetic local attachments never require an installed provider."""

from concurrent.futures import CancelledError
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from vvpulse.core import Node, Project, Signal
from vvpulse.handoff import inspect_files


class Handoff(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.graph = Path(folder.name) / "private.vvp.json"
        self.csv = self.graph.with_suffix(".csv")
        self.loop = self.graph.with_suffix(".loop.json")
        self.project = Project("secret", (Node("a", "A", 0, 0),), (),
                               (Signal("u", "a", "U", "V"), Signal("k", "a", "K", "1")))
        self.project.save(self.graph)
        self.data = {"schema": "vvpulse.loop/1", "name": "test",
                     "circuit": {"schema": "vvpulse.circuit/1", "probes": [{"id": "v", "kind": "voltage"}]},
                     "logic": {"schema": "vvpulse.logic/2", "inputs": ["x"], "input_units": {"x": "V"},
                               "outputs": ["y"], "output_units": {"y": "1"}},
                     "settings": {"duration_ns": 100}, "inputs": {"x": {"probe": "v"}}, "drives": {},
                     "workspace": {"project": self.project.to_dict(), "targets": {"v": "u"},
                                   "output_targets": {"y": "k"}}}
        self.rows("0,u,1,good\n0,k,false,quality\n100,u,5,good\n")

    def rows(self, body):
        self.csv.write_text("time_ns,signal,value,quality\n" + body, "utf-8-sig")

    def check(self):
        self.loop.write_text(json.dumps(self.data), "utf-8")
        return inspect_files(self.project, graph=self.graph, recording=self.csv, experiment=self.loop)

    def test_explicit_only_and_cross_check(self):
        self.assertEqual([x.status for x in inspect_files(self.project)], ["未提供"] * 3)
        with patch("vvpulse.sdk.discover", side_effect=AssertionError):
            result = self.check()
        self.assertEqual([x.status for x in result], ["一致", "可配对", "一致", "已核对", "提示"])
        self.assertIn("3 条", result[1].detail)
        self.assertNotIn("secret", str(result))
        self.assertNotIn("private", str(result))
        self.rows("999,u,1,good")
        result = self.check()
        self.assertEqual(result[1].status, "部分覆盖")
        self.assertIn("超出", result[-1].detail)
        self.assertIn("缺少 1 路", result[-1].detail)

    def test_layout_and_units_are_distinct(self):
        replace(self.project, nodes=(Node("a", "A", 23, 12),)).save(self.graph)
        self.assertEqual(self.check()[0].status, "提示")
        replace(self.project, signals=(Signal("u", "a", "U", "A"),)).save(self.graph)
        result = self.check()
        self.assertIn("单位不同", result[0].detail)
        self.assertIn("缺少信号", result[0].detail)
        self.assertEqual(result[0].status, "不匹配")
        self.assertIn("所选设备图缺少", str(result))

    def test_constant_input_and_non_simulation_samples(self):
        self.data["workspace"]["project"]["signals"].append(
            {"node": "a", "name": "target", "unit": "V", "id": "target"})
        self.data["inputs"]["x"] = {"value": 3}
        self.data["workspace"]["input_targets"] = {"x": "target"}
        self.project = Project.from_dict(self.data["workspace"]["project"])
        self.project.save(self.graph)
        self.rows("0,target,4,good")
        self.assertEqual(self.check()[4].status, "未检查")
        self.rows("0,target,4,simulation_synthetic")
        self.assertEqual(self.check()[4].status, "不匹配")
        self.rows("0,target,3,simulation_synthetic")
        self.assertEqual(self.check()[4].status, "已核对")

    def test_bad_recordings_keep_other_results(self):
        for text, expected in (("0,secret,3,ok", "信号 ID"), ("", "没有样本"),
                               ("1,u,1,ok\n1,u,2,ok", "重复"), ("1,u,1,ok\n0,k,2,ok", "倒退"),
                               ("-1,u,3,ok", "非负"), ("3,u,nan,ok", "读数"),
                               ("0,u,1, ", "质量"), ("1,u,2", "列数")):
            with self.subTest(text=text):
                self.rows(text)
                result = self.check()
                self.assertIn(expected, result[1].detail)
                self.assertEqual(result[2].status, "一致")
                self.assertNotIn("secret", str(result))
        self.csv.write_text("time_s,v\n0,1", "utf-8")
        self.assertIn("表头", self.check()[1].detail)

    def test_unassociated_experiment_and_mapping_faults(self):
        ws = self.data["workspace"]
        for key, value, expected in (("targets", {}, "缺失"), ("targets", {"other": "u"}, "来源"),
                                     ("targets", {"v": "no"}, "不存在"), ("targets", {"v": "k"}, "单位"),
                                     ("input_targets", {"x": "u"}, "重复")):
            with self.subTest(expected=expected):
                self.data["workspace"] = dict(ws, **{key: value})
                self.assertIn(expected, self.check()[2].detail)
        del self.data["workspace"]
        self.assertEqual(self.check()[2].status, "未关联")

    def test_limits_invalid_local_files_and_cancel(self):
        self.loop.write_text('{"secret":1,"secret":2}', "utf-8")
        result = inspect_files(self.project, graph="//invalid/private", experiment=self.loop)
        self.assertEqual(result[2].status, "未通过")
        self.assertNotIn("secret", str(result))
        self.assertNotIn("private", str(result))
        with patch("vvpulse.handoff.MAX_ROWS", 2):
            self.assertIn("10 万", self.check()[1].detail)
        with patch("vvpulse.handoff.CSV_LIMIT", 4):
            self.assertIn("上限", self.check()[1].detail)
        stop = Event()
        stop.set()
        with self.assertRaises(CancelledError):
            inspect_files(self.project, graph=self.graph, cancel=stop)
