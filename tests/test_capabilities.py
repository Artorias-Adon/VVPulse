"""Cross-plugin requests use synthetic data and local entry-point fixtures only."""

from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import EntryPoint, PathDistribution
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox, QVBoxLayout

from vvpulse import __version__, sdk
from vvpulse.core import Node, Project, Runtime, Sample, Signal
from vvpulse.permissions import AccessSession
from vvpulse.studio import MainWindow, SignalList


COMPILE = ("logic", "compile_graph", 1)
EDIT = ("logic", "edit_graph", 1)
DESIGN = ("designer", "edit_project", 1)
ROOT = Path(__file__).resolve().parents[1]


def provider(name="logic", **features):
    return SimpleNamespace(
        id=name, title=name.title(), description="受控测试入口", open=Mock(side_effect=AssertionError),
        capabilities={(key, 1): callback for key, callback in features.items()},
    )


def plugin(obj):
    return sdk.Plugin(obj.id, obj.title, Mock(return_value=obj))


class RegistrationTests(unittest.TestCase):
    def test_sdk_without_qt_and_without_plugins(self):
        code = """
import sys
from vvpulse.sdk import CapabilitySpec, CapabilitySession
from vvpulse.permissions import AccessSession
session = CapabilitySession(AccessSession(), ())
assert not any(name.startswith(('PySide6', 'vvpulse_')) for name in sys.modules)
"""
        subprocess.run([sys.executable, "-B", "-S", "-c", code], check=True, cwd=ROOT, timeout=10)

    def test_custom_specs_are_fixed_by_host_and_cannot_override_builtins(self):
        spec = sdk.CapabilitySpec("计算均值", "在内存中计算一组数的均值。")
        key = ("stats", "mean", 2)
        table = {key: spec}
        session = AccessSession(capabilities=table)
        table.clear()
        self.assertEqual(session.capabilities[key], spec)
        with self.assertRaises(TypeError):
            session.capabilities[key] = spec
        for bad in (COMPILE, ("stats", "x", True), ("stats", "x", 0), ("bad/name", "mean", 1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                AccessSession(capabilities={bad: spec})
        for title in ("", "<b>统计</b>", "x\ny"):
            with self.assertRaises(ValueError):
                sdk.CapabilitySpec(title, "测试")
        with self.assertRaises(ValueError):
            sdk.CapabilitySpec("统计", "计算均值", editor=1)


class RequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.DeferredDelete)

    def host(self, *plugins, **kwargs):
        host = MainWindow(providers=plugins, **kwargs)
        self.addCleanup(host.deleteLater)
        self.addCleanup(host.close)
        return host

    def test_malformed_requests_missing_conflicting_and_raw_targets_never_load(self):
        obj = provider(compile_graph=Mock())
        target = plugin(obj)
        host = self.host(target)
        with patch.object(QMessageBox, "question") as question:
            for request in (("logic", "open", 1), ("logic", "__class__", 1),
                            ("private-path", "private-graph", 2), ("logic", "compile_graph", True),
                            ("logic", "compile_graph", 1.0), ("logic", [], 1)):
                with self.subTest(request=request), self.assertRaises(sdk.PluginError):
                    host.request_capability(*request)
            for other in (self.host(), self.host(target, target), self.host(obj),
                          self.host(target, access="view"), self.host(target, access="offline")):
                with self.assertRaises(sdk.PluginError):
                    other.request_capability(*COMPILE)
            question.assert_not_called()
        target._load.assert_not_called()
        self.assertNotIn("private", str(host.access.history))

    def test_cancel_denies_load_and_failed_loader_never_gets_cached(self):
        obj = provider(compile_graph=lambda graph: "ok")
        target = plugin(obj)
        target._load.side_effect = [ImportError("private-path"), obj]
        host = self.host(target)
        with patch.object(QMessageBox, "question", side_effect=[
            QMessageBox.No, QMessageBox.Yes, QMessageBox.Yes,
        ]) as question:
            self.assertIsNone(host.request_capability(*COMPILE))
            target._load.assert_not_called()
            self.assertEqual(host.access.history[-1].result, "取消")
            with self.assertRaises(sdk.PluginError):
                host.request_capability(*COMPILE)
            callback = host.request_capability(*COMPILE)
            self.assertIs(callback, host.request_capability(*COMPILE))
            self.assertEqual(callback({"private-graph": 2}), "ok")
            self.assertEqual(question.call_count, 3)
        self.assertNotIn("private", str(host.access.history))
        obj.open.assert_not_called()

    def test_no_dynamic_attribute_or_wrong_provider_fallback(self):
        callback = Mock()
        for case in ("missing", "identity", "bool", "noncallable", "broken"):
            obj = provider()
            obj.compile_graph = callback
            if case == "identity":
                obj.id = "other"
            elif case == "bool":
                obj.capabilities["compile_graph", True] = callback
            elif case == "noncallable":
                obj.capabilities["compile_graph", 1] = 1
            elif case == "broken":
                obj.open = None
            target = sdk.Plugin("logic", "Logic", lambda: obj)
            host = self.host(target)
            with self.subTest(case=case), patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
                    self.assertRaises(sdk.PluginError):
                host.request_capability(*COMPILE)
        callback.assert_not_called()

    def test_permissions_change_during_confirmation_load_or_modal_return(self):
        for stage in ("confirmation", "load", "editor"):
            def tighten(when):
                if stage == when:
                    host.access.tighten("view")

            def edit():
                tighten("editor")
                return {"private": "value"}

            obj = provider(edit_graph=Mock(side_effect=edit))
            target = plugin(obj)
            host = self.host(target)
            target._load.side_effect = lambda: (tighten("load"), obj)[1]
            with self.subTest(stage=stage), patch.object(
                QMessageBox, "question", side_effect=lambda *_: (tighten("confirmation"), QMessageBox.Yes)[1]
            ), self.assertRaises(sdk.PluginError):
                host.request_capability(*EDIT)()
            self.assertEqual(target._load.call_count, int(stage != "confirmation"))
            self.assertEqual(obj.capabilities["edit_graph", 1].call_count, int(stage == "editor"))
            self.assertEqual(host.access.history[-1].result, "拒绝")
            self.assertFalse(host._plugin_stack)
            self.assertNotIn("private", str(host.access.history))

    def test_worker_compiler_and_owner_only_editor_recheck_on_return(self):
        entered, finish = Event(), Event()
        def compute():
            entered.set()
            if not finish.wait(3):
                raise RuntimeError("Timeout")
            return get_ident()

        edit = Mock()
        host = self.host(plugin(provider(compile_graph=compute, edit_graph=edit)))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as confirm:
            compiler = host.request_capability(*COMPILE)
            editor = host.request_capability(*EDIT)
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.assertRaises(sdk.PluginError):
                    pool.submit(editor).result(3)
                edit.assert_not_called()
                with self.assertRaises(sdk.PluginError):
                    pool.submit(host.request_capability, *COMPILE).result(3)
                future = pool.submit(compiler)
                self.assertTrue(entered.wait(3))
                host.access.tighten("view")
                finish.set()
                with self.assertRaises(sdk.PluginError):
                    future.result(3)
                with self.assertRaises(sdk.PluginError):
                    pool.submit(compiler).result(3)
            self.assertEqual(confirm.call_count, 2)

    def test_installed_offline_identity_checks_include_cached_handles(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "vvpulse_logic"
            package.mkdir()
            source = package / "__init__.py"
            source.write_text("raise AssertionError", "utf-8")
            info = root / "vvpulse_logic.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(f"Name: vvpulse-logic\nVersion: {__version__}\n", "utf-8")
            (info / "entry_points.txt").write_text(
                "[vvpulse.providers]\nlogic = vvpulse_logic:provider\n", "utf-8")
            compute = Mock(return_value="ok")
            obj = provider(compile_graph=compute, edit_graph=lambda: None)
            with patch.object(sdk, "entry_points", return_value=PathDistribution(info).entry_points), \
                    patch.object(EntryPoint, "load", return_value=obj) as load, \
                    patch.object(sdk, "find_spec", return_value=Mock(origin=str(source))) as origin, \
                    patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as prompt:
                target, = sdk.discover()
                designer = plugin(provider("designer", edit_project=Mock()))
                host = self.host(target, designer, access="offline")
                with self.assertRaises(sdk.PluginError):
                    host.request_capability(*DESIGN)
                designer._load.assert_not_called()
                load.assert_not_called()
                prompt.assert_not_called()
                callback = host.request_capability(*COMPILE)
                self.assertEqual(callback(), "ok")
                self.assertIsNone(host.request_capability(*EDIT)())
                origin.return_value = Mock(origin=str(root / "missing"))
                with self.assertRaises(sdk.PluginError):
                    callback()
                with self.assertRaises(sdk.PluginError):
                    host.request_capability(*COMPILE)
                self.assertEqual(prompt.call_count, 2)
                compute.assert_called_once()

    def test_custom_host_uses_registered_version_and_execution_policy(self):
        key = ("stats", "mean", 2)
        spec = sdk.CapabilitySpec("计算均值", "核对本次计算选中的数据。")
        obj = provider("stats")
        obj.capabilities = {("mean", 2): lambda seq: (sum(seq) / len(seq), get_ident())}
        target = plugin(obj)
        default = self.host(target)
        extension = self.host(target, capabilities={key: spec})
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as prompt:
            with self.assertRaises(sdk.PluginError):
                default.request_capability(*key)
            with self.assertRaises(sdk.PluginError):
                extension.request_capability("stats", "mean", 1)
            target._load.assert_not_called()
            function = extension.request_capability(*key)
            with ThreadPoolExecutor(max_workers=1) as pool:
                mean, thread = pool.submit(function, [1, 2, 3]).result(3)
            self.assertEqual(mean, 2)
            self.assertNotEqual(thread, get_ident())
            self.assertIn(spec.purpose, prompt.call_args.args[2])
            extension.access.tighten("offline")
            with self.assertRaises(sdk.PluginError):
                function([1, 2])
            prompt.assert_called_once()

    def test_real_permission_dialog_and_logic_compilation_in_worker(self):
        with patch.object(sys, "path", [str(ROOT / "plugins" / "logic"), *sys.path]):
            from vvpulse_logic import provider as logic
        with patch.object(sdk, "entry_points", return_value=()):
            target, = sdk.discover(providers=[logic])
        host = self.host(target)
        host.show()
        host.activateWindow()
        self.app.processEvents()
        prompts = []

        def answer():
            box = self.app.activeModalWidget()
            if isinstance(box, QMessageBox):
                prompts.append(box.text())
                box.button(QMessageBox.Yes).click()

        graph = {
            "schema": "vvpulse.logic/2", "sample_ns": 1,
            "inputs": ["x"], "input_units": {"x": "V"},
            "nodes": [{"op": "delay", "id": "y", "args": ["x"], "initial": 2}],
            "outputs": ["y"], "output_units": {"y": "V"},
        }
        with host._plugin_context(provider("simulation")):
            QTimer.singleShot(20, answer)
            compiler = host.request_capability(*COMPILE)
            with patch.object(QMessageBox, "question", side_effect=AssertionError):
                self.assertIs(compiler, host.request_capability(*COMPILE))
            with ThreadPoolExecutor(max_workers=1) as pool:
                plan = pool.submit(compiler, graph).result(3)
            self.assertEqual(plan.run({"x": 0}), {"y": 2})
        self.assertEqual(len(prompts), 1)
        for text in ("Logic", "Simulation", "编译控制图"):
            self.assertIn(text, prompts[0])
        self.assertIsNone(host.runtime)

    def test_authorization_is_scoped_to_caller_window_feature_and_lifetime(self):
        obj = provider(compile_graph=lambda: 3, edit_graph=lambda: None)
        target = plugin(obj)
        host, other = self.host(target), self.host(target)
        caller, second = provider("simulation"), provider("simulation")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as prompt:
            with host._plugin_context(caller):
                callback = host.request_capability(*COMPILE)
                host.request_capability(*EDIT)
            with host._plugin_context(second):
                self.assertIsNot(callback, host.request_capability(*COMPILE))
            with host._plugin_context(caller):
                self.assertIs(callback, host.request_capability(*COMPILE))
            with other._plugin_context(caller):
                independent = other.request_capability(*COMPILE)
            self.assertEqual(prompt.call_count, 4)
        host.close()
        with self.assertRaises(sdk.PluginError):
            callback()
        self.assertEqual(independent(), 3)

    def test_reenabling_either_side_requires_fresh_consent(self):
        target = plugin(provider(compile_graph=lambda: 3))
        caller = plugin(provider("simulation"))
        host = self.host(target, caller)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as prompt:
            with host._plugin_context(caller):
                handle = host.request_capability(*COMPILE)
                for entry in (target, caller):
                    self.assertTrue(host.access.set_plugin_enabled(entry.id, False))
                    host.plugin_changed(entry.id)
                    self.assertTrue(host.access.set_plugin_enabled(entry.id, True))
                    host.plugin_changed(entry.id)
                    with self.assertRaises(sdk.PluginError):
                        handle()
                    handle = host.request_capability(*COMPILE)
                    self.assertEqual(handle(), 3)
            self.assertEqual(prompt.call_count, 3)

    def test_nested_help_restores_caller_even_when_editor_fails(self):
        seen = []

        def modal(parent):
            dialog = QDialog(parent)
            field = QLineEdit(dialog)
            QVBoxLayout(dialog).addWidget(field)

            def exercise():
                try:
                    QTest.keyClick(field, Qt.Key_F1)
                finally:
                    dialog.reject()

            QTimer.singleShot(15, exercise)
            dialog.exec()
            dialog.deleteLater()

        def failure(parent):
            modal(parent)
            raise RuntimeError("private-parameter")

        host = self.host(plugin(provider(edit_graph=modal)),
                         plugin(provider("designer", edit_project=failure)))
        host.show()
        self.app.processEvents()
        with patch.object(host, "show_help", side_effect=lambda key, *_: seen.append(key)), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            with host._plugin_context(provider("simulation")):
                modal(host)
                self.assertIsNone(host.request_capability(*EDIT)(host))
                modal(host)
                with self.assertRaises(sdk.PluginError):
                    host.request_capability(*DESIGN)(host)
                modal(host)
            modal(host)
        self.assertEqual(seen, ["simulation", "logic", "simulation", "designer", "simulation"])
        self.assertNotIn("private", str(host.access.history))
        self.assertFalse(host._plugin_stack)

    def test_display_suppresses_dimensionless_suffix_without_touching_model(self):
        project = Project("占空比", (Node("device", "控制器", 0, 0),), (),
                          (Signal("d", "device", "占空比", "1"), Signal("v", "device", "电压", "V")))
        runtime = Runtime(project)
        runtime.apply([Sample("d", .375, 0), Sample("v", 5, 0)])
        model = SignalList(runtime, None)
        model.select("device")
        for role in (Qt.DisplayRole, Qt.ToolTipRole):
            self.assertNotIn("0.375 1", model.index(0).data(role))
            self.assertIn("5", model.index(1).data(role))
            self.assertIn(" V", model.index(1).data(role))
        self.assertEqual(project.to_dict()["signals"][0]["unit"], "1")
        self.assertEqual(model.index(0).data(Qt.UserRole)[0].unit, "1")
