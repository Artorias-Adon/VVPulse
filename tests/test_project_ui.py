"""Offscreen integration with synthesized data, isolated settings and fake providers."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from vvpulse.core import Node, Project, ProjectError, Runtime, Sample, Signal
from vvpulse.project_dialog import ProjectDialog
from vvpulse.project_files import Document, Requirement, load_document, save_as
from vvpulse.sdk import Plugin
from vvpulse.studio import MainWindow


def project(name="本地合成"):
    return Project(name, (Node("a", "电源", 22, 14),), (), (Signal("v", "a", "电压", "V"),))


class ProjectUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.file = self.folder / "a.vvp.json"
        project().save(self.file)
        self.ask = self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel))
        self.chooser = self.enterContext(patch.object(QFileDialog, "getSaveFileName", return_value=("", "")))

    def window(self, runtime=None, *, settings=None, **kwargs):
        store = QSettings(str(self.folder / settings), QSettings.IniFormat) if settings else None
        window = MainWindow(runtime, settings=store, providers=kwargs.pop("providers", ()), **kwargs)
        window._warning = Mock()

        def cleanup():
            self.ask.side_effect = None
            self.ask.return_value = QMessageBox.Discard
            window.close()
            window.deleteLater()

        self.addCleanup(cleanup)
        return window

    def test_open_is_inert_version_protection_and_transfer(self):
        loader = Mock(side_effect=AssertionError("should not load"))
        item = Plugin("future", "Demo", loader, SimpleNamespace(dist=SimpleNamespace(version="1")))
        doc = Document.package(project(), [Requirement("future", "2")], {"future": {"opaque": 42}})
        package = self.folder / "a.vvpack.json"
        stamp = save_as(doc, package)
        window = self.window(providers=[item])
        files = window.files
        self.assertTrue(files.open(stamp.path))
        self.assertTrue(files.limited)
        self.assertIn("兼容查看", files.status)
        self.assertEqual(files.checks[0].status, "mismatch")
        self.assertFalse(files.set_requirements(()))  # prevents erasing opaque state
        self.assertEqual(files.document, doc)
        self.assertTrue(files.set_requirements([Requirement("future", "1")]))
        self.assertFalse(files.limited)
        self.ask.return_value = QMessageBox.Yes
        self.chooser.return_value = (str(self.folder / "copy"), "")
        self.assertTrue(files.save())
        self.assertEqual(load_document(package), doc)
        self.assertEqual(load_document(self.folder / "copy.vvpack.json").extensions, doc.extensions)
        self.assertFalse(files.dirty)
        self.assertTrue(files.export("portable", self.folder / "share"))
        self.assertFalse(load_document(self.folder / "share.vvpack.json").extensions)
        self.assertTrue(files.export("graph", self.folder / "graph"))
        self.assertEqual(Project.load(self.folder / "graph.vvp.json"), project())
        self.assertTrue(files.export("manifest", self.folder / "info"))
        self.assertNotIn("opaque", (self.folder / "info.vvmanifest.json").read_text("utf-8"))
        self.assertEqual(files.path.name, "copy.vvpack.json")
        loader.assert_not_called()

    def test_editor_confirmation_and_guarded_switch(self):
        editor = Mock(return_value=project("编辑后"))
        provider = SimpleNamespace(id="designer", title="Demo", description="", open=Mock(),
                                   capabilities={("edit_project", 1): editor})
        load = Mock(return_value=provider)
        window = self.window(providers=[Plugin("designer", "Designer", load)])
        files = window.files
        self.assertTrue(files.open(self.file))
        self.assertFalse(files.edit())
        load.assert_not_called()
        self.ask.return_value = QMessageBox.Yes
        self.assertTrue(files.edit())
        editor.assert_called_once_with(window, project())
        self.assertTrue(files.dirty)
        self.assertEqual(files.document.project, project("编辑后"))
        self.assertEqual(window.runtime.snapshot(), {})
        self.assertIn("*", window.windowTitle())
        self.assertEqual(load_document(self.file).project, project())
        current = window.runtime
        self.ask.return_value = QMessageBox.Cancel
        self.assertFalse(files.close_project())
        self.assertFalse(files.open(self.file))
        self.assertFalse(window.set_runtime(Runtime(project("替换"))))
        self.assertFalse(window.close())
        self.assertIs(window.runtime, current)
        self.ask.return_value = QMessageBox.Save
        self.assertTrue(files.open(self.file))
        self.assertEqual(files.document.project, project("编辑后"))
        self.assertFalse(files.dirty)
        old, = files.history.versions(self.file)
        self.ask.return_value = QMessageBox.Yes
        self.assertTrue(files.restore_item(old, backup=True))
        self.assertTrue(files.dirty)
        self.assertIsNone(files.path)
        self.assertEqual(files.document.project, project())
        self.assertEqual(load_document(self.file).project, project("编辑后"))
        self.ask.return_value = QMessageBox.Discard
        self.assertTrue(files.close_project())
        self.assertIsNone(window.runtime)

    def test_snapshot_is_never_persisted_or_relabelled(self):
        runtime = Runtime(project(), mode="replay")
        runtime.apply([Sample("v", 123456.789, 140)])
        window = self.window(runtime)
        window.request_capability = Mock(return_value=Mock(return_value=project("修改")))
        files = window.files
        self.assertFalse(files.dirty)
        self.assertTrue(files.save_as(self.folder / "offline"))
        self.assertIs(runtime, window.runtime)
        self.assertNotIn("123456", files.path.read_text("utf-8"))
        self.assertFalse(files.edit())
        self.assertIs(runtime, window.runtime)
        self.ask.return_value = QMessageBox.Yes
        self.assertTrue(files.edit())
        self.assertEqual((window.runtime.mode, window.runtime.snapshot()), ("offline", {}))
        self.assertEqual(runtime.latest("v").value, 123456.789)
        self.assertTrue(files.dirty)
        self.assertTrue(window.set_runtime(Runtime(project("修改"), mode="simulation")))
        self.assertTrue(files.dirty)
        self.assertIsNone(files.history.root)

    def test_failed_open_conflict_and_cancelled_save_preserve_draft(self):
        window = self.window(settings="local.ini")
        files = window.files
        files.open(self.file)
        window.request_capability = Mock(return_value=Mock(return_value=project("修订")))
        self.assertTrue(files.edit())
        self.file.write_bytes(b"external")
        self.assertFalse(files.open(self.file))
        self.ask.assert_not_called()
        self.assertFalse(files.save())
        self.assertTrue(files.dirty)
        self.ask.return_value = QMessageBox.Save
        self.assertFalse(window.close())
        self.assertEqual(self.file.read_bytes(), b"external")
        self.assertEqual(len(list(self.folder.rglob("*.vvautosave"))), 1)
        self.assertFalse(files.save_as(self.file))
        self.assertTrue(files.save_as(self.folder / "fresh"))
        self.assertFalse(files.dirty)
        self.assertFalse(list(self.folder.rglob("*.vvautosave")))

    def test_isolated_users_active_windows_and_real_crash(self):
        window = self.window(settings="first.ini")
        peer = self.window(settings="first.ini")
        other = self.window(settings="second.ini")
        files = window.files
        files.open(self.file)
        self.assertEqual(peer.files.recent(), (str(self.file),))
        self.assertEqual(other.files.recent(), ())
        self.assertTrue(files.import_project(project("窗口一")))
        self.assertTrue(peer.files.import_project(project("窗口二")))
        self.assertEqual(peer.files.recovery_count, 0)
        self.assertEqual(files.recovery_count, 0)
        self.assertEqual(len(list(self.folder.rglob("*.vvautosave"))), 2)
        self.ask.return_value = QMessageBox.Discard
        self.assertTrue(peer.close())
        self.assertEqual(len(list(self.folder.rglob("*.vvautosave"))), 1)
        cmd = ("import os,sys\nfrom vvpulse.project_history import ProjectHistory\n"
               "from vvpulse.project_files import Document,Project\n"
               "h=ProjectHistory(sys.argv[1]);h.checkpoint(Document(Project('crash',(),(),())))\n"
               "os._exit(0)")
        subprocess.run([sys.executable, "-B", "-c", cmd, str(self.folder / "first.ini")],
                       check=True, timeout=10, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(other.files.recovery_count, 0)
        self.assertEqual(files.recovery_count, 1)
        item, = files.history.drafts()
        self.ask.side_effect = [QMessageBox.Yes, QMessageBox.Discard]
        self.assertTrue(files.restore_item(item))
        self.ask.side_effect = None
        self.assertEqual(window.runtime.project.name, "crash")
        self.assertTrue(files.dirty)
        self.assertIsNone(files.path)
        self.assertEqual(files.recovery_count, 0)
        self.assertEqual(len(list(self.folder.rglob("*.vvautosave"))), 1)
        files.clear_recent()
        self.assertEqual(files.recent(), ())
        self.assertTrue(self.file.is_file())
        self.assertTrue(window.close())
        self.assertFalse(list(self.folder.rglob("*.vvautosave")))

    def test_restrictions_and_stale_save_chooser(self):
        for mode in ("view", "offline"):
            files = self.window(access=mode, settings=f"{mode}.ini").files
            self.assertTrue(files.open(self.file))
            self.assertFalse(files.new())
            self.assertFalse(files.edit())
            self.assertFalse(files.save_as())
            self.assertFalse(files.export("manifest"))
            self.assertFalse(files.import_project(project()))
            self.assertFalse(files.set_requirements([Requirement("logic")]))
            self.assertEqual(files.recent(), ())
            self.assertEqual(files.recovery_count, 0)
        self.chooser.assert_not_called()
        window = self.window(Runtime(project()))

        def restrict(*args, **kwargs):
            window.access.tighten("view")
            return str(self.folder / "stale"), ""

        self.chooser.side_effect = restrict
        self.assertFalse(window.files.save_as())
        self.assertFalse((self.folder / "stale.vvp.json").exists())

    def test_management_dialog_plugin_edits_and_small_layout(self):
        window = self.window(Runtime(project()))
        dialog = ProjectDialog(window.files)
        self.addCleanup(dialog.deleteLater)
        dialog.resize(620, 400)
        dialog.show()
        self.app.processEvents()
        self.assertLessEqual(dialog.width(), 620)
        self.assertLessEqual(dialog.height(), 400)
        dialog.tabs.setCurrentIndex(1)
        dialog.identifier.setEditText("future")
        dialog.version.setText("1.0")
        dialog._apply()
        self.assertEqual(dialog.plugins.count(), 1)
        self.assertTrue(window.files.dirty)
        self.assertTrue(window.files.document.portable)
        dialog.plugins.setCurrentRow(0)
        self.assertEqual(dialog.identifier.currentText(), "future")
        self.assertTrue(dialog.remove.isEnabled())
        dialog.remove.click()
        self.assertFalse(window.files.document.requirements)
        dialog.close()

    def test_recent_is_bounded_and_out_of_exports(self):
        window = self.window(settings="a.ini")
        for i in range(12):
            path = self.folder / f"{i}.vvp.json"
            project().save(path)
            self.assertTrue(window.files.open(path))
        self.assertEqual(len(window.files.recent()), 10)
        self.assertEqual(window.files.recent()[0], str(path))
        self.assertTrue(window.files.open(path))
        self.assertEqual(len(window.files.recent()), 10)
        window.settings.setValue("projects/rememberRecent", False)
        self.assertFalse(window.files.recent())
        window.files.clear_recent()
        window.settings.setValue("projects/rememberRecent", True)
        self.assertFalse(window.files.recent())
        self.assertTrue(path.exists())

    def test_one_extension_at_a_time_with_stale_edit_protection(self):
        provider = Plugin("layout", "Layout", Mock(), SimpleNamespace(dist=SimpleNamespace(version="2")))
        second = Plugin("second", "Other", Mock())
        window = self.window(providers=[provider, second], settings="demo.ini")
        doc = Document.package(project(), [Requirement("future", "3")], {"future": {"unchanged": 8}})
        path = self.folder / "example.vvpack.json"
        save_as(doc, path)
        files = window.files
        self.assertTrue(files.open(path))
        token, base, config = files.extension_context(provider)
        self.assertEqual(base, doc.project)
        self.assertIsNone(config)
        with self.assertRaises(ProjectError):
            files.commit_extension(second, token, {})
        with self.assertRaises(ProjectError):
            files.extension_context(Plugin("layout", "Layout", Mock()))
        with self.assertRaises(ProjectError):
            files.commit_extension(provider, token, {"v": float("nan")})
        self.assertFalse(files.dirty)
        contents = {"schema": "test.layout/1", "pages": [{"name": "A"}]}
        self.assertTrue(files.commit_extension(provider, token, contents))
        contents.clear()
        self.assertTrue(files.dirty)
        self.assertEqual(files.document.requirements, (*doc.requirements, Requirement("layout", "2")))
        self.assertEqual(files.document.extensions["future"], doc.extensions["future"])
        self.assertEqual(files.document.extensions["layout"]["pages"][0]["name"], "A")
        with self.assertRaises(ProjectError):
            files.commit_extension(provider, token, {})
        saved_token, _, config = files.extension_context(provider)
        config.clear()
        self.assertTrue(files.document.extensions["layout"])
        self.ask.return_value = QMessageBox.Yes
        self.assertTrue(files.save_as(self.folder / "copy"))
        self.assertEqual(files.document, load_document(files.path))
        with self.assertRaises(ProjectError):
            files.commit_extension(provider, saved_token, {})
        token, _, _ = files.extension_context(provider)
        self.assertTrue(files.set_requirements([*doc.requirements, Requirement("layout", "1")]))
        with self.assertRaises(ProjectError):
            files.extension_context(provider)
        self.assertTrue(files.set_requirements([*doc.requirements, Requirement("layout", "2")]))
        with self.assertRaises(ProjectError):
            files.commit_extension(provider, token, {})
        token, _, _ = files.extension_context(provider)
        window.access.tighten("offline")
        with self.assertRaises(ProjectError):
            files.commit_extension(provider, token, {})
        provider._load.assert_not_called()
        second._load.assert_not_called()
