"""Local accounts always run against an independent temporary root."""

import json
import os
from pathlib import Path
from secrets import token_hex
import tempfile
import unittest
from unittest.mock import Mock, patch

from vvpulse.accounts import AccountError, AccountStore, LocalSession
from vvpulse.permissions import AccessSession


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = AccountStore(self.root)
        self.personal = AccessSession(session=self.store.initial())
        self.password = token_hex(12) + "测试"

    def shared(self):
        self.admin = self.store.enable(self.personal, "主用户", self.password)
        self.assertIsNone(self.store.initial())
        self.access = AccessSession(session=self.store.authenticate("主用户", self.password))

    def test_personal_is_opt_in_and_restricted_mode_cannot_enable(self):
        self.assertEqual(self.personal.role_title, "个人")
        self.assertTrue(self.personal.permits("accounts"))
        self.assertTrue(self.personal.permits("install"))
        self.assertFalse(list(self.root.iterdir()))
        self.personal.tighten("offline")
        with self.assertRaises(AccountError):
            self.store.enable(self.personal, "用户", self.password)
        self.assertFalse(list(self.root.iterdir()))

    def test_role_limits_cannot_be_relaxed_by_launch_options(self):
        for role, ceiling in (("personal", "engineering"), ("admin", "engineering"),
                              ("engineer", "engineering"), ("analyst", "offline"),
                              ("observer", "view")):
            for mode in ("engineering", "offline", "view"):
                with self.subTest(role=role, mode=mode):
                    session = LocalSession(mode, self.root, role=role)
                    access = AccessSession(session=session)
                    rank = ("engineering", "offline", "view")
                    expected = rank[max(rank.index(ceiling), rank.index(mode))]
                    self.assertEqual(access.mode, expected)
                    admin = role in ("personal", "admin") and expected == "engineering"
                    self.assertEqual(access.require("accounts"), admin)
                    self.assertEqual(access.require("install"), admin)
                    for action in ("project_edit", "project_save", "project_import",
                                   "project_export", "diagnostic_export", "new"):
                        self.assertEqual(access.require(action), expected == "engineering")
                    self.assertEqual(access.require("password"), role != "personal")
                    if expected != "engineering":
                        with self.assertRaises(ValueError):
                            access.tighten("engineering")
        with self.assertRaises(ValueError):
            AccessSession(session=LocalSession("engineering", self.root, "unknown"))

    def test_credentials_distinct_salts_unicode_and_redacted_log(self):
        self.shared()
        user = self.store.create(self.access, "Ａlice", self.password, "engineer")
        with self.assertRaises(AccountError):
            self.store.create(self.access, "alice", self.password, "observer")
        session = self.store.authenticate("alice", self.password, "view")
        self.assertEqual(session.access, "view")
        self.assertEqual(session.directory.parent, self.root / "profiles")
        self.assertEqual(session.directory.name, user.uid)
        self.assertNotEqual(session.directory, self.access.session.directory)
        self.assertFalse(self.personal.active)
        state = json.loads(self.store.file.read_text(encoding="utf-8"))
        first, second = state["users"]
        self.assertNotIn(self.password, json.dumps(state, ensure_ascii=False))
        for key in ("hash", "salt"):
            self.assertNotEqual(first[key], second[key])
        self.assertGreaterEqual(len(bytes.fromhex(first["salt"])), 16)
        self.assertGreaterEqual(first["iterations"], 600_000)
        users, events = self.store.overview(self.access)
        self.assertEqual(len(users), 2)
        self.assertEqual({tuple(sorted(e)) for e in events}, {("action", "id", "result", "time")})
        for text in ("主用户", "Ａlice", "alice", self.password, str(self.root)):
            self.assertNotIn(text, str(events))

    def test_no_last_admin_lockout_or_self_reset(self):
        self.shared()
        for role, enabled in (("admin", False), ("observer", True), ("engineer", False)):
            with self.assertRaises(AccountError):
                self.store.change(self.access, self.admin.uid, role, enabled)
        with self.assertRaises(AccountError):
            self.store.reset_password(self.access, self.admin.uid, token_hex(12))
        other = self.store.create(self.access, "备用", token_hex(12), "admin")
        self.store.change(self.access, other.uid, "admin", False)
        with self.assertRaises(AccountError):
            self.store.change(self.access, self.admin.uid, "observer", True)
        self.store.change(self.access, other.uid, "admin", True)
        self.store.change(self.access, self.admin.uid, "observer", True)
        self.assertFalse(self.access.active)
        self.assertFalse(self.access.require("accounts"))
        self.assertFalse(self.access.require("password"))
        self.assertEqual(self.store.authenticate("主用户", self.password).access, "view")

    def test_cross_window_role_change_reset_deactivation_and_restore(self):
        self.shared()
        secret = token_hex(12)
        row = self.store.create(self.access, "工程", secret, "engineer")
        other = AccountStore(self.root)
        first = AccessSession(session=other.authenticate("工程", secret))
        self.assertTrue(first.require("project_save"))
        with self.assertRaises(AccountError):
            other.create(first, "提权", token_hex(12), "admin")
        self.store.change(self.access, row.uid, "analyst", True)
        self.assertFalse(first.require("project_save"))
        self.assertFalse(first.active)
        second = AccessSession(session=other.authenticate("工程", secret))
        self.assertEqual(second.mode, "offline")
        self.store.change(self.access, row.uid, "engineer", False)
        with self.assertRaises(AccountError):
            other.authenticate("工程", secret)
        self.store.change(self.access, row.uid, "analyst", True)
        self.assertFalse(second.active)
        newest = AccessSession(session=other.authenticate("工程", secret))
        updated = token_hex(12)
        self.store.reset_password(self.access, row.uid, updated)
        self.assertFalse(newest.active)
        with self.assertRaises(AccountError):
            other.authenticate("工程", secret)
        self.assertEqual(other.authenticate("工程", updated).access, "offline")

    def test_password_verification_and_return_to_personal(self):
        self.shared()
        old = self.access
        with self.assertRaises(AccountError):
            self.store.disable(old, token_hex(12))
        updated = token_hex(12)
        self.store.change_password(old, self.password, updated)
        self.assertFalse(old.active)
        with self.assertRaises(AccountError):
            self.store.authenticate("主用户", self.password)
        shared = AccessSession(session=self.store.authenticate("主用户", updated))
        self.store.disable(shared, updated)
        self.assertFalse(shared.active)
        self.assertFalse(shared.require("install"))
        self.assertFalse(self.personal.active)
        fresh = self.store.initial()
        self.assertEqual(fresh.role, "personal")
        self.assertEqual(fresh.directory, self.root)
        another = self.store.enable(AccessSession(session=fresh), "主用户", updated)
        self.assertNotEqual(another.uid, self.admin.uid)

    def test_bad_credentials_are_throttled_across_restarts(self):
        self.shared()
        with patch("vvpulse.accounts.time.time", return_value=1_800_000_000):
            for name in ("unknown", "主用户", "bad"):
                with self.assertRaises(AccountError):
                    self.store.authenticate(name, token_hex(12))
            with patch("vvpulse.accounts._digest") as work:
                with self.assertRaisesRegex(AccountError, "秒"):
                    AccountStore(self.root).authenticate("主用户", self.password)
                work.assert_not_called()
        with patch("vvpulse.accounts.time.time", return_value=1_800_000_030):
            self.assertEqual(self.store.authenticate("主用户", self.password).role, "admin")

    def test_bounds_and_corruption_do_not_fall_back_to_personal(self):
        for name, password in (("", self.password), (" " * 10, self.password),
                               ("a" * 500, self.password), ("test", token_hex(2)),
                               ("test", token_hex(70))):
            with self.assertRaises(AccountError):
                self.store.enable(self.personal, name, password)
        self.assertFalse(list(self.root.iterdir()))
        self.shared()
        state = json.loads(self.store.file.read_text(encoding="utf-8"))
        invalid = []
        for field, value in (("iterations", 1), ("iterations", 10**10), ("role", "invalid"),
                             ("enabled", False), ("id", "../test"), ("salt", "foo")):
            modified = {**state, "users": [{**state["users"][0], field: value}]}
            invalid.append(json.dumps(modified).encode())
        invalid += [b"{", b'{"mode":"personal","mode":"shared"}', b"x" * 300000]
        for data in invalid:
            self.store.file.write_bytes(data)
            with self.assertRaises(AccountError):
                self.store.initial()
            with patch("vvpulse.accounts._digest") as work:
                with self.assertRaises(AccountError):
                    self.store.authenticate("主用户", self.password)
                work.assert_not_called()
        self.assertFalse(self.access.active)
        self.store.file.unlink()
        with self.assertRaises(AccountError):
            self.store.initial()


class UserInterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = AccountStore(self.root)
        self.password = token_hex(12)
        self.admin = self.store.enable(AccessSession(session=self.store.initial()), "测试", self.password)

    def test_login_comes_before_settings_plugins_and_projects(self):
        from vvpulse.startup import launch
        from vvpulse.accounts_ui import LoginDialog
        app = Mock()
        with patch("vvpulse.startup.QStandardPaths.writableLocation", return_value=str(self.root)), \
                patch.object(LoginDialog, "exec", return_value=0), \
                patch("vvpulse.startup.QSettings") as settings, patch("vvpulse.sdk.discover") as discover:
            window = Mock()
            self.assertEqual(launch(app, window, path="explicit.vvp.json"), 0)
            settings.assert_not_called()
            discover.assert_not_called()
            window.assert_not_called()
        self.store.file.write_bytes(b"bad")
        with patch("vvpulse.startup.QStandardPaths.writableLocation", return_value=str(self.root)), \
                patch("vvpulse.startup.QMessageBox.critical") as warning:
            self.assertEqual(launch(app, window), 1)
            warning.assert_called_once()
            window.assert_not_called()

    def test_revocation_hides_owned_top_levels_and_preserves_draft(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QDialog
        from vvpulse.core import Node, Project, Runtime
        from vvpulse.startup import Startup
        from vvpulse.studio import MainWindow

        access = AccessSession(session=self.store.authenticate("测试", self.password))
        user = self.store.create(access, "工程师", self.password, "engineer")
        session = AccountStore(self.root).authenticate(user.name, self.password)
        settings = QSettings(str(session.directory / "settings.ini"), QSettings.IniFormat)
        host = MainWindow(providers=[], session=session, settings=settings)
        other = MainWindow(providers=[])
        for window in (host, other):
            self.addCleanup(window.deleteLater)
            self.addCleanup(window.close)
            window.show()
        project = Project("临时工程", (Node("a", "设备", 0, 0),), (), ())
        self.assertTrue(host.files.adopt(Runtime(project), edited=True))
        self.addCleanup(host.files.history.finish)
        self.assertTrue(host.files.dirty)
        host.signal_dock.setFloating(True)
        host.signal_dock.show()
        outer = QDialog(host)
        outer.setModal(True)
        outer.show()
        nested = QDialog(outer)
        nested.setModal(True)
        nested.show()
        self.app.processEvents()
        targets = (host, host.signal_dock, outer, nested)
        self.assertTrue(all(widget.isVisible() for widget in targets))
        self.store.change(access, user.uid, "observer", True)
        startup = Startup(host)
        visible = []
        with patch("vvpulse.startup.QMessageBox.information",
                   side_effect=lambda *_: visible.extend(w.isVisible() for w in targets)), \
                patch("vvpulse.startup.QApplication.exit") as exit_app:
            self.assertFalse(startup.check_session())
            exit_app.assert_not_called()
        self.assertEqual(visible, [False] * len(targets))
        self.assertTrue(other.isVisible())
        self.assertTrue(list(host.files.history.root.rglob("*.vvautosave")))

    def test_login_real_window_permissions_and_isolation(self):
        from PySide6.QtCore import QSettings
        from vvpulse.accounts_ui import LoginDialog, AccountsDialog, UserDialog
        from vvpulse.core import Project
        from vvpulse.project_files import Document
        from vvpulse.project_history import ProjectHistory
        from vvpulse.studio import MainWindow

        login = LoginDialog(self.store, "engineering")
        self.addCleanup(login.deleteLater)
        login.name.setText("测试")
        login.password.setText(token_hex(12))
        login.accept()
        self.assertFalse(login.result())
        self.assertFalse(login.password.text())
        self.assertTrue(login.error.text())
        login.password.setText(self.password)
        login.accept()
        self.assertTrue(login.result())
        self.assertFalse(login.password.text())
        admin_ini = str(login.session.directory / "settings.ini")
        admin = MainWindow(session=login.session, settings=QSettings(admin_ini, QSettings.IniFormat), providers=[])
        self.addCleanup(admin.deleteLater)
        self.addCleanup(admin.close)
        center = AccountsDialog(admin)
        self.assertEqual(center.users.topLevelItemCount(), 1)
        form = UserDialog(center, "create")
        form.name.setText("只看")
        password = token_hex(12)
        form.password.setText(password)
        form.confirm.setText(password)
        form.accept()
        self.assertTrue(form.result())
        self.assertFalse(form.password.text())
        admin.settings.setValue("appearance/theme", "dark")
        admin.settings.sync()
        draft = ProjectHistory(admin_ini)
        draft.checkpoint(Document(Project("隔离测试", (), (), ())))
        del draft
        self.assertEqual(len(ProjectHistory(admin_ini).drafts()), 1)
        observer = self.store.authenticate("只看", password, access="engineering")
        viewer_ini = str(observer.directory / "settings.ini")
        with patch("vvpulse.sdk.discover") as discover:
            viewer = MainWindow(session=observer, settings=QSettings(viewer_ini, QSettings.IniFormat))
            self.addCleanup(viewer.deleteLater)
            self.addCleanup(viewer.close)
            discover.assert_not_called()
        self.assertEqual(viewer.preferences.theme, "light")
        self.assertFalse(ProjectHistory(viewer_ini).drafts())
        self.assertEqual(viewer.access.mode, "view")
        self.assertFalse(viewer.actions_by_id["project.new"].isEnabled())
        self.assertFalse(viewer.access.require("project_save"))
        self.assertFalse(viewer.access.require("install"))
        self.assertFalse(hasattr(AccountsDialog(viewer), "users"))
        self.store.change(admin.access, observer.uid, "observer", False)
        with patch.object(viewer.files, "maybe_save") as save:
            self.assertTrue(viewer.close())
            save.assert_not_called()
