"""Only temporary INI files and synthetic windows, never the user's settings."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, QThreadPool, QTimer, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow

from vvpulse.commands import CommandDialog
from vvpulse.permissions import AccessSession
from vvpulse.preferences import Preferences, project_path
from vvpulse.settings_ui import SettingsDialog, StudioSettings
from vvpulse.startup import LocalSession, PulseIntro, Startup, check_help, launch, show_intro


class PreferencesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.file = self.base / "settings.ini"
        self.store = QSettings(str(self.file), QSettings.IniFormat)
        self.project = str(self.base / "临时.vvp.json")

    def window(self, *, mode="engineering", memory=False):
        host = QMainWindow()
        host.settings = None if memory else self.store
        host.access = AccessSession(mode)
        host.actions_by_id = {}
        host.files = Mock(recovery_count=0)
        host.files.recent.return_value = (self.project,)
        host.apply_preferences = Mock()
        host._warning = Mock()
        for key, label, shortcut in (
            ("project.open", "打开工程…", "Ctrl+O"),
            ("project.new", "新建工程…", "Ctrl+N"),
            ("studio.preferences", "偏好设置…", "Ctrl+,"),
            ("studio.help", "帮助中心", "F1"),
            ("studio.commands", "查找命令…", "Ctrl+Shift+P"),
        ):
            action = QAction(label, host)
            action.setShortcut(shortcut)
            host.actions_by_id[key] = action
            host.addAction(action)
        host.preferences = StudioSettings(host)
        host.preferences.register_actions()
        host.startup = Startup(host)
        self.addCleanup(host.deleteLater)
        self.addCleanup(host.close)
        return host

    def test_defaults_and_malformed_values(self):
        self.assertEqual(Preferences.load(None), Preferences())
        for key, value in (
            ("projects/rememberRecent", "???"), ("startup/mode", "specific"),
            ("startup/project", "//example.invalid/share/demo.vvp.json"),
            ("appearance/theme", "bogus"), ("keyboard/shortcuts", "[" * 2000),
            ("appearance/density", 1), ("startup/animation", False),
        ):
            self.store.setValue(key, value)
        self.assertEqual(Preferences.load(self.store), Preferences())
        for invalid in ("", "a.json", "file:///a.json", "//share/example.json",
                        str(self.base / "a.ini"), str(self.base / ".." / "demo.json")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                project_path(invalid)
        self.assertEqual(project_path(self.project), self.project)

    def test_commit_save_and_cancel(self):
        host = self.window()
        self.store.setValue("layouts/name", "保留")
        dialog = SettingsDialog(host.preferences)
        dialog.remember.setChecked(False)
        dialog.theme.setCurrentIndex(1)
        dialog.reject()
        self.assertEqual(host.preferences.theme, "light")
        self.assertFalse(self.store.contains("appearance/theme"))
        host.files.clear_recent.assert_not_called()
        dialog = SettingsDialog(host.preferences)
        dialog.mode.setCurrentIndex(1)
        dialog.remember.setChecked(False)
        self.assertEqual(dialog.mode.currentData(), "home")
        dialog.mode.setCurrentIndex(2)
        dialog.path.setText("https://example.invalid/test.json")
        dialog.accept()
        self.assertTrue(dialog.error.text())
        self.assertFalse(self.store.contains("startup/project"))
        dialog.path.setText(self.project)
        dialog.theme.setCurrentIndex(1)
        dialog.density.setCurrentIndex(1)
        dialog.reduce.setChecked(True)
        self.assertFalse(dialog.preview.isEnabled())
        dialog.accept()
        host.apply_preferences.assert_called_once()
        host.files.clear_recent.assert_called_once()
        values = Preferences.load(QSettings(str(self.file), QSettings.IniFormat))
        self.assertEqual(values, replace(Preferences(), theme="dark", density="compact",
                                         reduce_motion=True, mode="specific",
                                         project=self.project, remember_recent=False))
        self.assertEqual(self.store.value("layouts/name"), "保留")
        host.preferences.commit(Preferences())
        self.assertFalse(self.store.value("startup/project"))

    def test_read_only_does_not_mutate_live_preferences(self):
        host = self.window(memory=True)
        store = Mock(Status=QSettings.Status)
        store.contains.return_value = False
        store.status.return_value = QSettings.Status.AccessError
        host.settings = store
        with self.assertRaises(OSError):
            host.preferences.commit(Preferences(remember_recent=False))
        self.assertTrue(host.preferences.remember_recent)
        host.files.clear_recent.assert_not_called()
        host.apply_preferences.assert_not_called()

    def test_keymap_conflict_clear_restore_reload(self):
        host = self.window()
        dialog = SettingsDialog(host.preferences)
        dialog.tabs.setCurrentWidget(dialog.keyboard)
        dialog.show()
        page = dialog.keyboard
        page.query.setText("open")
        page.editor.setFocus()
        QTest.keyClick(page.editor, Qt.Key_N, Qt.ControlModifier)
        self.assertIn("Ctrl+N", page.notice.text())
        dialog.accept()
        self.assertEqual(dialog.result(), 0)
        opened = host.actions_by_id["project.open"]
        self.assertEqual(opened.shortcut().toString(), "Ctrl+O")
        page.clear.click()
        self.assertFalse(page.notice.text())
        self.assertTrue(page.editor.keySequence().isEmpty())
        page.restore.click()
        self.assertEqual(page.editor.keySequence(), QKeySequence("Ctrl+O"))
        page.assign(QKeySequence("Ctrl+Shift+U"))
        page.query.setText("help")
        page.clear.click()
        dialog.accept()
        self.assertEqual(opened.shortcut().toString(), "Ctrl+Shift+U")
        host.preferences.register_actions()
        self.assertEqual(host.preferences.keymap.defaults["project.open"], ["Ctrl+O"])
        new = self.window()
        self.assertTrue(new.actions_by_id["studio.help"].shortcut().isEmpty())
        self.assertEqual(new.actions_by_id["project.open"].shortcut(), QKeySequence("Ctrl+Shift+U"))
        new.preferences.commit(Preferences())
        self.assertEqual(new.actions_by_id["studio.help"].shortcut(), QKeySequence("F1"))

    def test_invalid_or_stale_shortcut_uses_defaults(self):
        host = self.window()
        for value in ("Ctrl+A", "o", "Ctrl+N", "Ctrl+K, Ctrl+B", "unknown"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                host.preferences.commit(Preferences(shortcuts={"project.open": value}))
        Preferences(shortcuts={"project.open": "Ctrl+N"}).save(self.store)
        loaded = self.window()
        self.assertFalse(loaded.preferences.values.shortcuts)
        self.assertEqual(loaded.actions_by_id["project.open"].shortcut(), QKeySequence("Ctrl+O"))

    def test_commands_aliases_keyboard_and_stale_permissions(self):
        host = self.window(memory=True)
        dialog = CommandDialog(host)
        host.actions_by_id["project.new"].setEnabled(False)
        for word in ("创建", "new", "command", "Ctrl+Shift+P"):
            dialog.query.setText(word)
            self.assertEqual(dialog.results.topLevelItemCount(), 0)
        for word in ("settings", "偏好", "THEME", "studio preferences"):
            dialog.query.setText(word)
            self.assertEqual(dialog.results.topLevelItemCount(), 1)
        dialog.query.clear()
        QTest.keyClick(dialog.query, Qt.Key_Down)
        self.assertEqual(dialog.results.currentItem().data(0, Qt.UserRole), "studio.preferences")
        dialog.reject()
        action = host.actions_by_id["project.open"]
        selected = Mock()
        action.triggered.connect(selected)

        def run(*, deny=False):
            active = self.app.activeModalWidget()
            active.query.setText("project open")
            QTest.keyClick(active.query, Qt.Key_Return)
            if deny:
                action.setEnabled(False)

        QTimer.singleShot(0, run)
        host.preferences.show_commands()
        selected.assert_called_once()
        QTimer.singleShot(0, lambda: run(deny=True))
        host.preferences.show_commands()
        selected.assert_called_once()

    def test_intro_plays_once_and_skips_without_disabling_work(self):
        Preferences(prepare_help=False).save(self.store)
        with patch("vvpulse.startup.system_reduced_motion", return_value=False):
            first = self.window()
            first.startup.start()
            intro = first.findChild(PulseIntro)
            self.assertTrue(intro.isVisible())
            intro.animation.setCurrentTime(700)
            self.assertFalse(intro.grab().isNull())
            QTest.keyClick(first, Qt.Key_Escape)
            self.assertFalse(intro.isVisible())
            next_start = self.window()
            next_start.startup.start()
            self.assertIsNone(next_start.findChild(PulseIntro))
            next_start.preferences.commit(Preferences(animation="always", prepare_help=False))
            again = self.window()
            again.startup.start()
            active = again.findChild(PulseIntro)
            self.assertTrue(active.isVisible())
            active.skip.click()
            self.assertFalse(active.isVisible())
            self.assertIsNone(show_intro(again, reduced=True))
        with patch("vvpulse.startup.system_reduced_motion", return_value=True):
            self.assertIsNone(show_intro(again))

    def test_explicit_path_beats_draft_mode_and_history(self):
        Preferences(mode="last", animation="never", prepare_help=False).save(self.store)
        for mode in ("engineering", "offline", "view"):
            host = self.window(mode=mode)
            host.startup.start()
            if mode == "engineering":
                host.files.open.assert_called_once_with(self.project)
            else:
                host.files.open.assert_not_called()
                host.files.recent.assert_not_called()
            host.files.reset_mock()
            host.files.recovery_count = 1
            host.startup.start()
            host.files.open.assert_not_called()
            host.startup.start(path="explicit.vvp.json")
            host.files.open.assert_called_once_with("explicit.vvp.json")
        host = self.window()
        host.preferences.commit(Preferences(mode="specific", project=self.project,
                                            animation="never", prepare_help=False))
        host.startup.start()
        host.files.open.assert_called_once_with(self.project)
        host.files.recent.assert_not_called()
        host.preferences.commit(Preferences(mode="last", animation="never", prepare_help=False))
        host.files.recent.return_value = ("//remote/bad.json",)
        host.files.reset_mock()
        host.startup.start()
        host.files.open.assert_not_called()

    def test_preflight_is_host_only_and_non_blocking(self):
        with patch("vvpulse.sdk.discover") as discover:
            self.assertTrue(check_help())
            discover.assert_not_called()
        with patch("vvpulse.startup.check_help", return_value=False) as preflight:
            host = self.window()
            host.startup.start()
            self.assertTrue(host.isVisible())
            self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
            self.app.processEvents()
            self.assertFalse(host.startup.help_ready)
            preflight.assert_called_once_with()

    def test_launch_order_and_early_cancel(self):
        app, factory = Mock(), Mock()
        with patch("vvpulse.startup.resolve_session", return_value=None):
            self.assertEqual(launch(app, factory, path=self.project), 0)
            factory.assert_not_called()
            app.exec.assert_not_called()
            self.assertFalse(self.file.exists())
        session = LocalSession("view", self.base)
        Preferences(prepare_help=False).save(self.store)
        host = self.window(mode="view")
        factory.return_value = host
        with patch("vvpulse.startup.resolve_session", return_value=session):
            launch(app, factory, path=self.project, startup_warning="警告")
        args = factory.call_args.kwargs
        self.assertEqual(args["access"], "view")
        self.assertEqual(args["providers"], [])
        self.assertEqual(Path(args["settings"].fileName()), self.file)
        self.assertFalse(args["settings"].fallbacksEnabled())
        host._warning.assert_called_once()
        host.files.open.assert_called_once_with(self.project)
        app.exec.assert_called_once()
