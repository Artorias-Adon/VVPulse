import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from vvpulse import __version__
from vvpulse.__main__ import main
from vvpulse.core import Node, Project, Signal


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "工程 文件.vvp.json"
        self.project = Project(
            "测试", (Node("n", "设备", 0, 0),), (), (Signal("s", "n", "温度", "°C"),)
        )
        self.project.save(self.path)

    def invoke(self, *args):
        # -S removes site packages, including GUI dependencies and installed providers.
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-S", "-m", "vvpulse", *args],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, encoding="utf-8", timeout=15,
        )

    def test_version(self):
        result = self.invoke("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(__version__, result.stdout)

    def test_validate_and_inspect(self):
        before = self.path.read_bytes()
        result = self.invoke("validate", self.path, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "ok": True, "schema": "vvpulse.project/1", "name": "测试",
            "nodes": 1, "links": 0, "signals": 1,
        })
        result = self.invoke("inspect", self.path, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.project.to_dict())
        self.assertEqual(self.path.read_bytes(), before)

    def test_reject_invalid_or_missing_files(self):
        self.path.write_text('{"provider":"untrusted"}', encoding="utf-8")
        for path in (self.path, self.path.with_suffix(".missing")):
            result = self.invoke("inspect", path, "--json")
            self.assertEqual(result.returncode, 1)
            error = json.loads(result.stdout)
            self.assertIs(error["ok"], False)
            self.assertTrue(error["error"])
        result = self.invoke("validate", self.path)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.invoke("inspect").returncode, 2)

    def test_launch_dispatch(self):
        studio = Mock()
        studio.run.return_value = 0
        with patch.dict(sys.modules, {"vvpulse.studio": studio}):
            self.assertEqual(main([]), 0)
            studio.run.assert_called_once_with(None)
            self.assertEqual(main([str(self.path)]), 0)
            studio.run.assert_called_with(str(self.path))
            self.assertEqual(main(["open", "--access", "view", str(self.path)]), 0)
            studio.run.assert_called_with(str(self.path), access="view", installer=None)
            self.assertEqual(main(["--access=offline"]), 0)
            studio.run.assert_called_with(None, access="offline", installer=None)
