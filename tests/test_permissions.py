"""Session restrictions must act before provider code, including stale dialogs."""

import os
import sys
import tempfile
import unittest
from importlib.metadata import EntryPoint, PathDistribution
from pathlib import Path
from unittest.mock import Mock, patch

from vvpulse import __version__, sdk
from vvpulse.__main__ import parse_open_args
from vvpulse.core import Node, Project, Runtime, Sample, Signal
from vvpulse.permissions import MAX_EVENTS, AccessSession


class SessionTests(unittest.TestCase):
    def test_no_upgrade_or_free_text_in_log(self):
        session = AccessSession()
        session.tighten("offline")
        session.tighten("view")
        for name in ("offline", "engineering", "bad"):
            with self.assertRaises(ValueError):
                session.tighten(name)
        self.assertEqual(session.mode, "view")
        for _ in range(MAX_EVENTS + 3):
            self.assertFalse(session.audit("plugin", Mock(id="/private/data.json")))
        self.assertEqual(len(session.history), MAX_EVENTS)
        self.assertNotIn("private", str(session.history))
        self.assertFalse(session.permits("new"))
        self.assertFalse(session.permits("install"))
        self.assertFalse(session.permits("other"))
        self.assertEqual(AccessSession().mode, "engineering")

    def test_offline_entry_is_matched_before_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = "vvpulse_teaching"
            (root / name).mkdir()
            source = root / name / "__init__.py"
            source.write_text("raise RuntimeError('must not load')", encoding="utf-8")
            info = root / "vvpulse_teaching.dist-info"
            info.mkdir()
            metadata = info / "METADATA"

            def plugin(value="vvpulse_teaching:provider", package="vvpulse-teaching", version=__version__):
                metadata.write_text(f"Name: {package}\nVersion: {version}\n", encoding="utf-8")
                (info / "entry_points.txt").write_text(
                    f"[vvpulse.providers]\nteaching = {value}\n", encoding="utf-8")
                with patch.object(sdk, "entry_points", return_value=PathDistribution(info).entry_points):
                    return sdk.discover()[0]

            parent = Mock(access=AccessSession("offline"))
            with patch.object(sdk, "find_spec", return_value=Mock(origin=str(source))), \
                    patch.object(EntryPoint, "load") as load:
                for overrides in ({"value": "other:provider"}, {"package": "other"}, {"version": "0.1"}):
                    with self.assertRaises(sdk.PluginError):
                        plugin(**overrides).open(parent)
                load.assert_not_called()
                valid = plugin()
                self.assertTrue(parent.access.permits("plugin", valid))
                with patch.object(sdk, "find_spec", return_value=Mock(origin=str(root / "absent"))):
                    self.assertFalse(parent.access.permits("plugin", valid))
                parent.access.tighten("view")
                with self.assertRaises(sdk.PluginError):
                    valid.open(parent)
                load.assert_not_called()

    def test_windowed_arguments_do_not_print(self):
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
            self.assertEqual(parse_open_args([]).access, "engineering")
            self.assertEqual(parse_open_args(["--access", "offline"]).access, "offline")
            options = parse_open_args(["open", "本地.vvp.json", "--access", "view"])
            self.assertEqual((options.path, options.access), ("本地.vvp.json", "view"))
            with self.assertRaises(ValueError):
                parse_open_args(["--access", "unknown"])


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_stale_dialog_and_injected_provider_cannot_bypass_mode(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from vvpulse.studio import MainWindow, _Permissions, _Plugins

        other = Mock(id="teaching", title="不受信任")
        installer = Mock()
        runtime = Runtime(Project("工程", (Node("a", "设备", 0, 0),), (), (Signal("s", "a", "测量"),)))
        runtime.apply([Sample("s", 3, 100)])
        window = MainWindow(runtime, [other], installer=installer)
        self.addCleanup(window.deleteLater)
        with patch.object(sys, "frozen", True, create=True):
            old = _Plugins(window)
        permissions = _Permissions(window)
        permissions.choice.setCurrentIndex(1)
        with patch.object(QMessageBox, "question", side_effect=[QMessageBox.No, QMessageBox.Yes]):
            permissions.confirm()
            self.assertEqual(window.access.mode, "engineering")
            permissions.confirm()
        self.assertEqual(window.access.mode, "offline")
        self.assertIs(window.runtime, runtime)
        self.assertEqual(window.runtime.latest("s").value, 3)
        self.assertEqual(_Plugins(window).providers, [])
        window._open_provider(other)
        with patch.object(QFileDialog, "getOpenFileName") as chooser:
            old.add_component()
            chooser.assert_not_called()
        installer.add.assert_not_called()
        self.assertFalse(old.confirm_component("teaching"))
        window.open_plugins(designer=True)
        other.open.assert_not_called()

    def test_change_during_install_confirmation_fails_closed(self):
        from PySide6.QtWidgets import QMessageBox
        from vvpulse.studio import MainWindow, _Plugins

        window = MainWindow(providers=[])
        self.addCleanup(window.deleteLater)
        dialog = _Plugins(window)

        def reduce(*_):
            window.access.tighten("view")
            return QMessageBox.Yes

        with patch.object(QMessageBox, "question", reduce):
            self.assertFalse(dialog.confirm_component("logic"))
        self.assertEqual(window.access.history[-1].result, "拒绝")

    def test_view_skips_discovery_and_opens_files(self):
        from vvpulse.studio import MainWindow

        with patch.object(sdk, "discover") as discover:
            window = MainWindow(access="view")
            self.addCleanup(window.deleteLater)
            window.open_plugins()
            window.open_plugins(designer=True)
            discover.assert_not_called()
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "private.vvp.json"
                project = Project("本地工程", (), (), ())
                project.save(path)
                window.open_project(path)
                self.assertEqual(window.runtime.project, project)
                self.assertNotIn("private", str(window.access.history))
