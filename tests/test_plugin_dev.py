"""Third-party developer workflow in a synthetic, local environment."""

from contextlib import redirect_stdout
from importlib.metadata import EntryPoint
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch

from vvpulse import __version__, sdk
from vvpulse.__main__ import main
from vvpulse.plugin_dev import inspect_plugin, scaffold


class PluginDevelopment(unittest.TestCase):
    def cli(self, *args, expected=0):
        out = StringIO()
        with redirect_stdout(out):
            code = main(["plugin", *args])
        self.assertEqual(code, expected, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(result["ok"], expected == 0)
        return result

    def test_template_registers_exact_id_and_runs_without_hardware(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "新 插件"
            result = self.cli("new", "demo-meter", "--directory", str(root))
            meta = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
            self.assertEqual(meta["dependencies"], [f"vvpulse=={__version__}"])
            self.assertEqual(meta["license"], "MIT")
            self.assertEqual((root / "LICENSE").read_text("utf-8"),
                             (Path(__file__).resolve().parents[1] / "LICENSE").read_text("utf-8"))
            self.assertEqual(meta["version"], "0.1.0")
            self.assertEqual(meta["name"], "vvp-ext-demo-meter")
            for path in ("README.md", "CHANGELOG.md", "LICENSE", "docs/usage.md",
                         "examples/sample.json", "tests/test_contract.py", "test_meter.py"):
                self.assertGreater((root / path).stat().st_size, 0)
            self.assertEqual(meta["entry-points"][sdk.GROUP],
                             {"demo-meter": "vvp_ext_demo_meter:provider"})
            src = root / (result["module"] + ".py")
            provider = runpy.run_path(str(src))["provider"]
            self.assertEqual(provider.id, "demo-meter")
            self.assertEqual(provider.open(None).latest("voltage").value, 12.5)
            self.assertEqual(list(provider.panels), [("meter", 1)])
            original = src.read_bytes()
            self.cli("new", "demo-meter", "--directory", str(root), expected=1)
            self.assertEqual(src.read_bytes(), original)

    def test_invalid_project_names_never_write(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "output"
            for name in ("../x", "recordings", "vvpulse-core", "9bad", "a--b", "Mixed",
                         "a\n", "x" * 49, "a.b"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    scaffold(name, root)
            self.assertFalse(root.exists())

    def test_longest_identifier_is_preserved_and_registry_is_not_required(self):
        with tempfile.TemporaryDirectory() as temp:
            name = "a-" + "b" * 46
            result = scaffold(name, Path(temp) / "template")
            self.assertEqual(result["module"], "vvp_ext_a_" + "b" * 46)

    def test_scaffold_license_failure_does_not_create_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "template"
            with patch("vvpulse.plugin_dev._license_text", side_effect=ValueError("license")):
                with self.assertRaises(ValueError):
                    scaffold("demo-volt", root)
            self.assertFalse(root.exists())

    def test_cli_reads_metadata_only_until_explicit_trust(self):
        entry = EntryPoint(name="demo-meter", group=sdk.GROUP, value="vvp_ext_demo_meter:provider")
        provider = Mock(id="demo-meter", title="仪表", description="测试", panels={
            ("reading", 1): sdk.PanelSpec("读数", lambda parent, session: None)
        })
        with patch("vvpulse.sdk.entry_points", return_value=[entry]), \
                patch.object(EntryPoint, "load", return_value=provider) as load:
            self.assertEqual(self.cli("list")["plugins"][0]["entry"], entry.value)
            self.assertFalse(self.cli("check", "demo-meter")["loaded"])
            self.cli("check", "other", "--trust", expected=1)
            load.assert_not_called()
            self.assertEqual(self.cli("check", "demo-meter", "--trust")["panels"], ["reading"])
            load.assert_called_once()
            provider.open.assert_not_called()

    def test_normalized_conflicts_disable_all_contenders(self):
        entries = [EntryPoint(name=name, group=sdk.GROUP, value="absent:provider")
                   for name in ("meter-view", "Meter_View")]
        with patch("vvpulse.sdk.entry_points", return_value=entries), self.assertWarns(UserWarning), \
                patch.object(EntryPoint, "load") as load:
            self.cli("check", "meter-view", "--trust", expected=1)
            load.assert_not_called()

    def test_center_lists_distribution_without_loading_provider(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from vvpulse.plugin_center import PluginsDialog
        from vvpulse.studio import MainWindow

        app = QApplication.instance() or QApplication([])
        entry = Mock(value="demo_meter:provider")
        entry.dist.name = "vendor-demo"
        entry.dist.version = "1.2.3"
        loader = Mock(side_effect=AssertionError("unexpected plugin import"))
        host = MainWindow(providers=[sdk.Plugin("demo", "Demo", loader, entry)])
        self.addCleanup(host.close)
        dialog = PluginsDialog(host)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        app.processEvents()
        for label in ("vendor-demo", "1.2.3", "demo_meter:provider"):
            self.assertIn(label, dialog.source.text())
        dialog.reject()
        loader.assert_not_called()

    def test_bad_id_signature_and_unavailable_module_are_diagnostic(self):
        provider = Mock(id="another", title="Demo", description="", panels=None)
        plugin = sdk.Plugin("demo", "Demo", lambda: provider)
        with self.assertRaisesRegex(ValueError, "插件 ID"):
            inspect_plugin([plugin], "demo", trust=True)
        provider.id = "demo"
        provider.open = lambda: None
        with self.assertRaisesRegex(ValueError, "open"):
            inspect_plugin([plugin], "demo", trust=True)
        provider.open = lambda parent: None
        self.assertEqual(inspect_plugin([plugin], "demo", trust=True)["panels"], [])
        provider.panels = {("meter", 1): sdk.PanelSpec("Meter", lambda parent: None)}
        with self.assertRaisesRegex(ValueError, "meter"):
            inspect_plugin([plugin], "demo", trust=True)
        broken = sdk.Plugin("broken", "Broken", Mock(side_effect=ImportError("missing dependency")))
        with self.assertRaisesRegex(ValueError, "missing dependency"):
            inspect_plugin([broken], "broken", trust=True)
