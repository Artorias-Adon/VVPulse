import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

from vvpulse.core import Link, Node, Project, ProjectError, Runtime, Sample, Signal


def project():
    return Project(
        "测试",
        (Node("n", "甲", 1, -2.5), Node("m", "乙", 0, 0)),
        (Link("n", "m"),),
        (Signal("a", "n", "一", "°C"), Signal("b", "n", "二")),
    )


class ProjectTests(unittest.TestCase):
    def test_json_round_trip_and_defaults(self):
        p = project()
        data = p.to_dict()
        self.assertEqual(data["schema"], "vvpulse.project/1")
        del data["nodes"][0]["kind"], data["signals"][1]["unit"], data["links"][0]["label"]
        self.assertEqual(Project.from_dict(data), p)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "项目.vvp.json"
            p.save(path)
            self.assertIn("°C", path.read_text(encoding="utf-8"))
            self.assertEqual(Project.load(path), p)
            with patch.object(Path, "replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    replace(p, name="新项目").save(path)
            self.assertEqual(Project.load(path), p)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_bad_files(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            for raw in (b"\xff", b"{", b"[]", b'{"name":1,"name":2}'):
                path.write_bytes(raw)
                with self.subTest(raw=raw), self.assertRaises(ProjectError):
                    Project.load(path)

    def test_schema_and_shape(self):
        p = project().to_dict()
        for change in (
            {"schema": "vvpulse.project/2"}, {"provider": "arbitrary"},
            {"name": "   "}, {"name": True}, {"name": "\ud800"},
            {"nodes": ()}, {"links": [None]}, {"signals": [{}]},
            {"nodes": [dict(p["nodes"][0], script="ignored")]},
            {"links": [dict(p["links"][0], label=3)]},
        ):
            with self.subTest(change=change), self.assertRaises(ProjectError):
                Project.from_dict(p | change)

    def test_graph_and_immutability(self):
        p = project()
        with self.assertRaises(FrozenInstanceError):
            p.nodes[0].x = 42
        for change in (
            {"nodes": list(p.nodes)}, {"nodes": p.nodes * 2}, {"signals": p.signals * 2},
            {"links": (Link("unknown", "n"),)}, {"links": (Link("n", "unknown"),)},
            {"signals": (Signal("x", "unknown", "name"),)},
        ):
            with self.subTest(change=change), self.assertRaises(ProjectError):
                replace(p, **change)

    def test_numeric_validation(self):
        for value in ("1", None, float("nan"), float("inf"), -float("inf"), 10**500):
            with self.subTest(value=value):
                with self.assertRaises(ProjectError):
                    Node("n", "node", value, 0)
                with self.assertRaises(ProjectError):
                    Sample("a", value, 0)
        with self.assertRaises(ProjectError):
            Node("n", "node", 0, True)
        for timestamp in (True, -1, 0.5, None):
            with self.assertRaises(ProjectError):
                Sample("a", True, timestamp)
        with self.assertRaises(ProjectError):
            Sample("a", 0, 1, " ")


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime(project())

    def test_mode_and_index(self):
        r = self.runtime
        self.assertEqual(r.mode, "offline")
        for mode in ("replay", "simulation", "live"):
            self.assertEqual(Runtime(r.project, mode=mode).mode, mode)
        with self.assertRaises(ProjectError):
            Runtime(r.project, mode="invalid")
        self.assertEqual(r.signals_for("n"), r.project.signals)
        self.assertEqual(r.signals_for("m"), ())
        self.assertIsNone(r.latest("a"))

    def test_order_and_change_set(self):
        r = self.runtime
        a, b = Sample("a", 1, 4), Sample("b", False, 0)
        self.assertEqual(r.apply([a, b, Sample("a", 7, 3)]), {"a", "b"})
        self.assertEqual(r.apply([a, b]), set())
        self.assertEqual(r.apply([Sample("a", 7, 2), Sample("b", True, 1)]), {"b"})
        self.assertEqual(r.latest("a"), a)
        self.assertEqual(r.apply([Sample("a", 9, 4), a]), set())
        self.assertEqual(r.apply([Sample("a", True, 4)]), {"a"})
        self.assertIs(r.latest("a").value, True)
        self.assertEqual(r.apply([Sample("a", True, 4, "stale")]), {"a"})
        self.assertEqual(r.apply([Sample("a", True, 5, "stale")]), {"a"})
        r.snapshot().clear()
        self.assertEqual(set(r.snapshot()), {"a", "b"})

    def test_failed_batch_is_atomic(self):
        r = self.runtime
        r.apply([Sample("a", 1, 0)])
        before = r.snapshot()
        for bad in (None, Sample("unknown", 0, 3)):
            with self.assertRaises(ProjectError):
                r.apply(iter([Sample("a", 2, 2), bad]))
            self.assertEqual(r.snapshot(), before)

        def broken():
            yield Sample("b", False, 2)
            raise RuntimeError("producer failed")

        with self.assertRaises(RuntimeError):
            r.apply(broken())
        self.assertEqual(r.snapshot(), before)

    def test_interleaved_producers_do_not_roll_back_newer_sample(self):
        r = self.runtime
        paused, resume = Event(), Event()
        changed = set()

        def batch():
            yield Sample("a", 1, 1)
            paused.set()
            resume.wait(3)
            yield Sample("b", 2, 2)

        worker = Thread(target=lambda: changed.update(r.apply(batch())), daemon=True)
        worker.start()
        try:
            self.assertTrue(paused.wait(3))
            self.assertEqual(r.snapshot(), {})
            r.apply([Sample("a", 3, 3)])
        finally:
            resume.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(changed, {"b"})
        self.assertEqual(r.latest("a").value, 3)
