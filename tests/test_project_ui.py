"""Offscreen integration with synthesized data, isolated settings and fake providers."""

import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, QThreadPool, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from vvpulse.core import Node, Project, ProjectError, Runtime, Sample, Signal
from vvpulse.project_dialog import ProjectDialog
from vvpulse.handoff_dialog import HandoffDialog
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

    def test_handoff_without_file_and_snapshot_is_read_only(self):
        window = self.window()
        empty = ProjectDialog(window.files)
        self.addCleanup(empty.deleteLater)
        self.assertFalse(empty.tabs.isTabEnabled(5))
        runtime = Runtime(project("secret-project"), mode="replay")
        runtime.apply([Sample("v", 123456.789, 140)])
        self.assertTrue(window.set_runtime(runtime))
        dialog = ProjectDialog(window.files)
        self.addCleanup(dialog.deleteLater)
        dialog.tabs.setCurrentWidget(dialog.review)
        self.assertTrue(dialog.report.isReadOnly())
        report = dialog.report.toPlainText()
        self.assertIn("尚无本地文件", report)
        self.assertIn("1 路读数", report)
        self.assertIn(".loop.json", report)
        self.assertNotIn("123456", report)
        self.assertNotIn("secret-project", report)
        self.assertFalse(window.files.dirty)
        self.assertEqual(runtime.latest("v").value, 123456.789)
        self.chooser.assert_not_called()

    def test_handoff_preview_matches_export_and_never_displays_config(self):
        doc = Document.package(project(), [Requirement("future")],
                               {"future": {"private": "C:/secret/path"}})
        path = self.folder / "private.vvpack.json"
        save_as(doc, path)
        window = self.window()
        self.assertTrue(window.files.open(path))
        dialog = ProjectDialog(window.files)
        self.addCleanup(dialog.deleteLater)
        dialog.tabs.setCurrentWidget(dialog.review)
        report = dialog.report.toPlainText()
        self.assertIn("省略 1 项", report)
        self.assertIn(f"{len(doc.share_copy().encode()):,} 字节", report)
        dialog.tabs.setCurrentIndex(0)
        dialog.carry.setChecked(True)
        dialog.tabs.setCurrentWidget(dialog.review)
        report = dialog.report.toPlainText()
        self.assertIn("将包含 1 项", report)
        self.assertIn("无法导出可携工程", report)
        for text in ("private", "secret", "本地合成", str(self.folder)):
            self.assertNotIn(text, report)
        self.ask.assert_not_called()
        self.chooser.assert_not_called()
        self.ask.return_value = QMessageBox.Yes
        self.chooser.return_value = (str(self.folder / "check"), "")
        dialog.manifest_button.click()
        self.assertNotIn("secret", (self.folder / "check.vvmanifest.json").read_text("utf-8"))
        self.assertEqual(load_document(path), doc)
        self.assertFalse(window.files.dirty)

    def test_handoff_checks_availability_without_loading_providers(self):
        loader = Mock(side_effect=AssertionError("unexpected load"))
        names = ("matching", "different", "unknown", "disabled", "missing")
        providers = [Plugin(name, name, loader, SimpleNamespace(dist=SimpleNamespace(version=version)))
                     for name, version in zip(names, ("1", "2", None, "1"))]
        doc = Document.package(project(), [Requirement(name, "1") for name in names])
        path = self.folder / "check.vvpack.json"
        save_as(doc, path)
        window = self.window(providers=providers)
        window.access.disable_plugins(["disabled"])
        self.assertTrue(window.files.open(path))
        self.assertEqual([item.status for item in window.files.handoff_checks()],
                         ["ok", "mismatch", "unknown", "disabled", "missing"])
        dialog = ProjectDialog(window.files)
        self.addCleanup(dialog.deleteLater)
        dialog.tabs.setCurrentWidget(dialog.review)
        self.assertIn("待核对 4 项", dialog.summary.text())
        window.access.tighten("offline")
        dialog._refresh_handoff()
        self.assertIn("当前权限不可用", dialog.report.toPlainText())
        self.assertFalse(dialog.manifest_button.isEnabled())
        window.discovery_error = "secret"
        dialog._refresh_handoff()
        self.assertIn("插件发现异常", dialog.report.toPlainText())
        self.assertNotIn("secret", dialog.report.toPlainText())
        loader.assert_not_called()

    def test_pair_files_in_background_and_clear(self):
        window = self.window(Runtime(project()))
        parent = ProjectDialog(window.files)
        self.addCleanup(parent.deleteLater)
        parent.tabs.setCurrentWidget(parent.review)
        self.assertTrue(parent.pair_button.isEnabled())
        dialog = HandoffDialog(parent)
        dialog.resize(620, 400)
        dialog.show()
        self.assertFalse(dialog.start.isEnabled())
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.file), "")):
            dialog.choices[0][1].click()
        dialog.start.click()
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        self.app.processEvents()
        self.assertIn("一致", dialog.detail.toPlainText())
        self.assertLessEqual(dialog.width(), 620)
        self.assertLessEqual(dialog.height(), 400)
        dialog.choices[0][3].click()
        self.assertFalse(dialog.start.isEnabled())
        self.assertFalse(dialog.detail.toPlainText())
        self.assertFalse(window.files.dirty)
        dialog.close()

    def _issues_dialog(self):
        window = self.window(Runtime(project()))
        parent = ProjectDialog(window.files)
        self.addCleanup(parent.deleteLater)
        dialog = HandoffDialog(parent)
        changed = replace(project(), signals=(Signal("external", "a", "电压", "V"),))
        changed.save(self.file)
        dialog.show()
        dialog._set(0, self.file)
        dialog.start.click()
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        self.app.processEvents()
        dialog.show_issues.click()
        self.app.processEvents()
        return window, dialog

    def test_issues_search_external_and_clear(self):
        window, dialog = self._issues_dialog()
        self.assertEqual(dialog.issues.rowCount(), 2)
        dialog.table.selectRow(0)
        self.assertTrue(dialog.locate.isEnabled())
        dialog.search.setText("EXT")
        self.assertEqual(dialog.issues.rowCount(), 1)
        self.assertFalse(dialog.locate.isEnabled())
        dialog.table.selectRow(0)
        self.assertIn("当前工程无此信号", dialog.hint.text())
        self.assertFalse(dialog.locate.isEnabled())
        dialog._locate()
        self.assertTrue(dialog.isVisible())
        dialog.search.setText("unknown")
        self.assertEqual(dialog.issues.rowCount(), 0)
        dialog.pages.setCurrentIndex(0)
        dialog.choices[0][3].click()
        self.assertFalse(dialog.issues.rows)
        self.assertFalse(dialog.show_issues.isEnabled())
        self.assertFalse(window.files.dirty)
        dialog.close()

    def test_manual_pairing_is_explicit_and_read_only(self):
        window, dialog = self._issues_dialog()
        original = self.file.read_bytes()
        dialog.table.selectRow(0)
        self.assertTrue(dialog.pair_bar.isVisible())
        self.assertEqual(dialog.peers.count(), 2)
        self.assertFalse(dialog.pair_button.isEnabled())
        dialog.peers.setCurrentIndex(1)
        dialog.pair_button.click()
        self.assertEqual(dialog.issues.preview, {("设备图", "v"): "external"})
        self.assertEqual(dialog.issues.data(dialog.issues.index(0, 3)), "预览 → external")
        self.assertEqual(dialog.issues.data(dialog.issues.index(1, 3)), "预览 ← v")
        dialog.search.setText("v")
        dialog.table.selectRow(0)
        dialog.undo_pair.click()
        self.assertFalse(dialog.issues.preview)
        self.assertEqual(dialog.peers.count(), 2)
        dialog.peers.setCurrentIndex(1)
        dialog.pair_button.click()
        dialog._set(0, None)
        self.assertFalse(dialog.issues.preview)
        self.assertFalse(dialog.issues.candidates)
        self.assertFalse(dialog.issues.claimed)
        self.assertEqual(dialog.peers.count(), 0)
        self.assertFalse(window.files.dirty)
        self.assertEqual(self.file.read_bytes(), original)
        dialog.close()

    def test_pairing_refuses_revoked_access(self):
        window, dialog = self._issues_dialog()
        dialog.table.selectRow(0)
        dialog.peers.setCurrentIndex(1)
        window.access.tighten("view")
        dialog.pair_button.click()
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.issues.preview)
        self.assertIsNone(dialog.target)

    def test_pairing_excludes_existing_mismatched_and_claimed_ids(self):
        from vvpulse.handoff import inspect_files
        current = replace(project(), signals=tuple(Signal(i, "a", "U", "V") for i in ("v", "u", "kept")))
        foreign = replace(current, nodes=(*current.nodes, Node("b", "B", 0, 0)),
                          signals=(Signal("kept", "a", "U", "V"), Signal("new", "a", "U", "V"),
                                   Signal("amps", "a", "U", "A"), Signal("other", "b", "U", "V")))
        foreign.save(self.file)
        window = self.window(Runtime(current))
        parent = ProjectDialog(window.files)
        self.addCleanup(parent.deleteLater)
        dialog = HandoffDialog(parent)
        model = dialog.issues
        model.load(inspect_files(current, graph=self.file), current)
        self.assertEqual(list(model.choices(0)), ["new"])
        model.pair(0, "new")
        model.pair(1, "new")
        model.pair(0, "amps")
        self.assertEqual(model.preview, {("设备图", "v"): "new"})
        model.pair(0, None)
        model.pair(1, "new")
        self.assertEqual(model.preview, {("设备图", "u"): "new"})
        dialog.close()

    def test_issues_revoke_after_selection(self):
        window, dialog = self._issues_dialog()
        dialog.table.selectRow(0)
        window.access.tighten("view")
        dialog.locate.click()
        self.assertIsNone(dialog.target)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.issues.rows)

    def test_locate_from_modal_review_with_new_frame_and_hidden_dock(self):
        graph = replace(project(), nodes=(*project().nodes, Node("b", "电源", 200, 50)),
                        signals=(*project().signals, Signal("other", "b", "电压", "V"),
                                 Signal("target", "b", "电压", "V")))
        window = self.window(Runtime(graph))
        window.show()
        parent = ProjectDialog(window.files)
        self.addCleanup(parent.deleteLater)
        parent.tabs.setCurrentWidget(parent.review)
        parent.show()
        runtime = Runtime(replace(graph), mode="replay")
        runtime.apply([Sample("target", 3, 1)])
        self.assertTrue(window.set_runtime(runtime))
        window.navigation.search.setText("does-not-match")
        window.signal_dock.hide()
        window.layouts.set_focus(True)
        replace(graph, signals=graph.signals[:-1]).save(self.file)

        def pick():
            dialog = self.app.activeModalWidget()
            try:
                dialog._set(0, self.file)
                dialog.start.click()
                QThreadPool.globalInstance().waitForDone(5000)
                self.app.processEvents()
                dialog.show_issues.click()
                dialog.table.selectRow(0)
                dialog.locate.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, pick)
        parent.pair_button.click()
        self.app.processEvents()
        self.assertFalse(parent.isVisible())
        self.assertEqual(window.node_id, "b")
        self.assertTrue(window.signal_dock.isVisible())
        self.assertFalse(window.layouts.focus)
        self.assertFalse(window.navigation.search.text())
        index, = window.signals_view.selectedIndexes()
        self.assertEqual(window.model.rows[index.row()].id, "target")
        self.assertIs(window.runtime, runtime)
        self.assertFalse(window.files.dirty)
        previous = window.files.document
        self.assertTrue(window.set_runtime(Runtime(project("替换"))))
        self.assertFalse(window.locate_signal(previous, "v"))

    def test_pair_files_cancel_discards_pending_result(self):
        window = self.window(Runtime(project()))
        parent = ProjectDialog(window.files)
        self.addCleanup(parent.deleteLater)
        dialog = HandoffDialog(parent)
        dialog.show()
        dialog._set(0, self.file)
        dialog.start.click()
        job = dialog.job
        dialog.reject()
        self.assertTrue(job.cancel.is_set())
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        self.app.processEvents()
        self.assertFalse(dialog.detail.toPlainText())
        self.assertFalse(dialog.paths)

    def test_pair_files_rejects_stale_result(self):
        window = self.window(Runtime(project()))
        parent = ProjectDialog(window.files)
        self.addCleanup(parent.deleteLater)
        dialog = HandoffDialog(parent)
        dialog.show()
        dialog._set(0, self.file)
        dialog.start.click()
        window.access.tighten("view")
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        self.app.processEvents()
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.paths)
        self.assertFalse(dialog.detail.toPlainText())

    def test_handoff_view_does_not_inspect_or_export(self):
        path = self.folder / "view.vvpack.json"
        save_as(Document.package(project(), [Requirement("future")]), path)
        with patch("vvpulse.sdk.discover") as discover, patch("vvpulse.project_ui.plugin_versions") as versions:
            window = self.window(access="view", providers=None)
            self.assertTrue(window.files.open(path))
            dialog = ProjectDialog(window.files)
            self.addCleanup(dialog.deleteLater)
            dialog.tabs.setCurrentWidget(dialog.review)
            self.assertIn("只看模式未检查", dialog.plugins.item(0).text())
            self.assertFalse(dialog.pair_button.isEnabled())
            self.assertIn("只看模式未检查", dialog.report.toPlainText())
            self.assertNotIn("未满足", window.files.status)
            self.assertFalse(dialog.manifest_button.isEnabled())
            self.assertFalse(window.files.export("manifest"))
            versions.assert_not_called()
            discover.assert_not_called()
            self.chooser.assert_not_called()

    def test_management_dialog_plugin_edits_and_small_layout(self):
        window = self.window(Runtime(project()))
        window.preferences.values = replace(window.preferences.values, theme="dark")
        window.apply_preferences()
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
        dialog.tabs.setCurrentWidget(dialog.review)
        self.app.processEvents()
        self.assertIn("未保存的修改", dialog.report.toPlainText())
        self.assertIn("future", dialog.report.toPlainText())
        self.assertLessEqual(dialog.width(), 620)
        self.assertLessEqual(dialog.height(), 400)
        dialog.tabs.setCurrentIndex(1)
        dialog.plugins.setCurrentRow(0)
        self.assertEqual(dialog.identifier.currentText(), "future")
        self.assertTrue(dialog.remove.isEnabled())
        dialog.remove.click()
        self.assertFalse(window.files.document.requirements)
        dialog.tabs.setCurrentWidget(dialog.review)
        self.assertNotIn("future", dialog.report.toPlainText())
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
