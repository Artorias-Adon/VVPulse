"""Offscreen panel integration with synthetic samples and isolated settings."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QFileDialog, QLabel, QMessageBox

from vvpulse import sdk
from vvpulse.components import ComponentPackage
from vvpulse.core import Node, Project, ProjectError, Runtime, Sample, Signal
from vvpulse.project_files import Requirement
from vvpulse.studio import MainWindow, _Plugins

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "plugins/recordings"), *sys.path]):
    from vvpulse_recordings import provider as recordings


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = QSettings(str(Path(temp.name) / "local.ini"), QSettings.IniFormat)
        self.project = Project("表计", (Node("n", "仪表", 0, 0),), (),
                               (Signal("v", "n", "电压", "V"), Signal("i", "n", "电流", "A")))
        self.created = []

        def create(parent, session):
            self.created.append(session)
            return QLabel("Test", parent)

        self.provider = SimpleNamespace(id="test", title="Test", description="", open=Mock(),
                                        panels={("watch", 1): sdk.PanelSpec("测试", create)})
        self.loader = Mock(return_value=self.provider)
        self.plugin = sdk.Plugin("test", "Test", self.loader)
        self.recordings = sdk.Plugin("recordings", "Recordings", lambda: recordings)
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.host = self.window()

    def window(self):
        host = MainWindow(Runtime(self.project), [self.plugin, self.recordings], settings=self.settings)
        self.addCleanup(host.deleteLater)
        self.addCleanup(host.files.history.finish)
        return host

    def test_explicit_panel_consent_reuse_menu_and_close(self):
        host = self.host
        QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
        host.open_plugins()
        self.loader.assert_not_called()

        def accept():
            dialog = self.app.activeModalWidget()
            dialog.choices.setCurrentRow(dialog.providers.index(self.plugin))
            dialog.panel_button.click()

        QTimer.singleShot(0, accept)
        host.open_plugins()
        self.provider.open.assert_not_called()
        host.panels.open(self.plugin)
        self.assertEqual(len(self.created), 1)
        session, = self.created
        self.assertEqual(host.panels.help_key(session.dock.widget()), "test")
        host.layouts.set_focus(True)
        host.panels_menu.actions()[0].trigger()
        self.assertFalse(host.layouts.focus)
        session.dock.close()
        self.assertFalse(session.active)
        self.assertFalse(host.panels_menu.isEnabled())

    def test_delta_reset_and_project_switch(self):
        host = self.host
        host.panels.open(self.plugin)
        session, = self.created
        calls = []
        session.subscribe(lambda delta, reset: calls.append((dict(delta), reset)), interval_ms=20)
        host.apply_samples([Sample("v", 1, 1)])
        host.apply_samples([Sample("v", 2, 2)])
        QTest.qWait(65)
        self.assertEqual(calls, [({"v": Sample("v", 2, 2)}, False)])
        host.apply_samples([Sample("i", 3, 4)])
        host.set_runtime(Runtime(self.project))
        QTest.qWait(55)
        self.assertEqual(calls[1:], [({}, True)])
        host.set_runtime(Runtime(Project("新工程", (), (), ())))
        self.assertFalse(session.active)
        with self.assertRaises(sdk.PluginError):
            session.snapshot()

    def test_revoke_persist_reenable_and_tighten(self):
        host = self.host
        host.panels.open(self.plugin)
        first, = self.created
        dialog = _Plugins(host)
        dialog.choices.setCurrentRow(dialog.providers.index(self.plugin))
        dialog.toggle.click()
        self.assertFalse(first.active)
        self.assertFalse(dialog.launch.isEnabled())
        self.assertNotIn(self.plugin, self.window().providers)
        dialog.toggle.click()
        self.assertIn(self.plugin, self.window().providers)
        self.assertFalse(first.active)
        host.panels.open(self.plugin)
        host.access.tighten("view")
        host._access_state()
        self.assertFalse(self.created[-1].active)
        self.assertFalse(host.panels.sessions)

    def test_two_windows_preserve_unrelated_plugin_preferences(self):
        first = _Plugins(self.host)
        other = self.window()
        second = _Plugins(other)
        first.choices.setCurrentRow(first.providers.index(self.plugin))
        second.choices.setCurrentRow(second.providers.index(self.recordings))
        first.toggle.click()
        second.toggle.click()
        self.assertEqual(self.window().providers, ())
        first.toggle.click()
        self.assertEqual(self.window().providers, (self.plugin,))

    def test_real_recordings_watch_and_callback_failure(self):
        host = self.host
        host.apply_samples([Sample("v", 9, 100)])
        host.panels.open(self.recordings)
        watch = host.panels.sessions["recordings", "watch"].dock.widget()
        self.assertEqual(watch.value.text(), "9.0 V")
        watch.selector.setCurrentIndex(1)
        self.assertEqual(watch.value.text(), "未采样")
        host.panels.open(self.plugin)
        session, = self.created
        session.subscribe(Mock(side_effect=ValueError("isolated failure")))
        host.apply_samples([Sample("i", 2, 130, "stale")])
        self.assertFalse(session.active)
        self.assertEqual(watch.value.text(), "2.0 A")
        self.assertIn("130 ns", watch.details.text())
        host.set_runtime(Runtime(self.project, mode="replay"))
        self.assertEqual(watch.value.text(), "未采样")
        self.assertFalse(watch.details.text())

    def test_configuration_revision_and_theme(self):
        host = self.host
        host.panels.open(self.plugin)
        session, = self.created
        notify = Mock()
        session.on_theme_changed(notify)
        host.apply_preferences()
        notify.assert_called_once_with(host.theme)
        revision, data = session.read_config()
        self.assertEqual(data, {})
        host.apply_samples([Sample("v", 1, 1)])
        current = session.save_config(revision, {"pin": "v"})
        self.assertEqual(host.files.document.extensions, {"test": {"pin": "v"}})
        with self.assertRaises(sdk.PluginError):
            session.save_config(revision, {})
        host.files.set_requirements((*host.files.document.requirements,
                                     Requirement("extra")))
        with self.assertRaises(ProjectError):
            session.save_config(current, {})

    def test_invalid_factory_revokes_session_and_allows_retry(self):
        def bad_factory(parent, session):
            self.created.append(session)
            return object()

        self.provider.panels = {("bad", 1): sdk.PanelSpec("错误", bad_factory)}
        with self.assertRaises(sdk.PluginError):
            self.host.panels.open(self.plugin)
        self.assertFalse(self.created[0].active)
        self.host.panels.open(self.recordings)
        self.host.close()
        self.assertFalse(self.host.panels.sessions)

    def test_bundle_dialog_skips_installed_and_confirms_only_selected(self):
        packages = tuple(ComponentPackage(name, b"fixture") for name in ("recordings", "logic", "bridge"))
        installer = Mock()
        installer.inspect_bundle.return_value = packages
        installer.verified_ids.return_value = ("bridge",)
        self.host.installer = installer
        with patch.object(sys, "frozen", True, create=True):
            dialog = _Plugins(self.host)
        enabled = []

        def choose():
            selection = self.app.activeModalWidget()
            for item in selection.findChildren(QCheckBox):
                enabled.append(item.isEnabled())
                if item.isEnabled():
                    item.click()
            selection.accept()

        def install(selected, confirm, *, allowed):
            self.assertTrue(allowed())
            self.assertEqual(selected, [packages[1]])
            self.assertTrue(confirm(selected[0]))
            return ("logic",)

        installer.add_selected.side_effect = install
        with patch.object(QFileDialog, "getOpenFileName", return_value=("six.zip", "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
                patch.object(QMessageBox, "information") as notice:
            QTimer.singleShot(0, choose)
            dialog.add_component()
        self.assertEqual(enabled, [False, True, False])
        installer.add_selected.assert_called_once()
        self.assertIn("Logic", notice.call_args.args[2])
        installer.add.assert_not_called()

    def test_permission_change_while_selecting_panel_prevents_creation(self):
        spec = self.provider.panels["watch", 1]
        self.provider.panels["other", 1] = spec

        def tighten(*args):
            self.host.access.tighten("view")
            return args[3][0], True

        with patch("vvpulse.workspace_panels.QInputDialog.getItem", side_effect=tighten):
            with self.assertRaises(sdk.PluginError):
                self.host.panels.open(self.plugin)
        self.assertFalse(self.created)

    def test_close_cancels_pending_timer_even_if_reopened(self):
        self.host.panels.open(self.plugin)
        old, = self.created
        callback = Mock()
        old.subscribe(callback, interval_ms=20)
        self.host.apply_samples([Sample("v", 4, 2)])
        old.dock.close()
        self.host.panels.open(self.plugin)
        QTest.qWait(60)
        callback.assert_not_called()
        self.assertFalse(old.active)
        self.assertTrue(self.created[-1].active)
