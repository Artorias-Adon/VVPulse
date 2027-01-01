"""Synthetic modal, editor and Dock lifetimes. No installed plugins required."""
import os
from pathlib import Path
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QSettings, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox
from vvpulse import sdk
from vvpulse.core import Runtime, Project
from vvpulse.studio import MainWindow


def frame(name):
    return Runtime(Project(name, (), (), ()))


class LifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.provider = SimpleNamespace(id="recordings", title="Synthetic", description="", open=Mock())
        self.plugin = sdk.Plugin("recordings", "Synthetic", lambda: self.provider)
        self.editor = SimpleNamespace(id="logic", title="Synthetic editor", description="", open=Mock())
        self.logic = sdk.Plugin("logic", "Synthetic editor", lambda: self.editor)
        self.host = self.window("A")

    def window(self, name):
        ini = QSettings(str(Path(self.tmp.name) / (name + ".ini")), QSettings.IniFormat)
        w = MainWindow(frame(name), [self.plugin, self.logic], settings=ini)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.files.history.finish)
        w._warning = Mock()
        return w

    def run_open(self, fn):
        self.provider.open = fn
        self.host._open_provider(self.plugin)
        self.host._warning.assert_not_called()

    def test_revoke_before_late_publication_and_no_resurrection(self):
        events = []
        def opened(w):
            call = w.plugin_session()
            stop = call.on_invalidated(lambda: events.append("unsubscribed"))
            stop()
            stop()
            call.on_invalidated(lambda: events.append(call.active))
            call.on_invalidated(lambda: 1 / 0)
            w.access.set_plugin_enabled("recordings", False)
            w.access.set_plugin_enabled("recordings", True)
            events.append(call.active)
            if call.active:
                events.append("late")
            return frame("stale")
        self.run_open(opened)
        self.assertEqual(events, [False, False])
        self.assertEqual(self.host.runtime.project.name, "A")

    def test_switch_aba_and_equal_snapshot(self):
        checks = []
        original = self.host.runtime
        def opened(w):
            call = w.plugin_session()
            w.set_runtime(frame("A"))
            checks.append(call.active)
            w.set_runtime(frame("B"))
            w.set_runtime(original)
            checks.append(call.active)
            return frame("late")
        self.run_open(opened)
        self.assertEqual(checks, [True, False])
        self.assertIs(self.host.runtime, original)

    def test_close_and_independent_windows(self):
        other = self.window("B")
        events = []
        def opened(w):
            life = w.plugin_session()
            life.on_invalidated(lambda: events.append(life.active))
            other.close()
            events.append(life.active)
            w.close()
            return frame("late")
        self.run_open(opened)
        self.assertEqual(events, [True, False])
        self.assertEqual(self.host.runtime.project.name, "A")

    def test_nested_editor_bound_to_original_caller(self):
        observed = []
        def edit(parent, data):
            inner = parent.plugin_session()
            inner.on_invalidated(lambda: observed.append("editor"))
            parent.access.set_plugin_enabled("recordings", False)
            return data
        self.editor.capabilities = {("edit_graph", 1): edit}
        def opened(w):
            outer = w.plugin_session()
            outer.on_invalidated(lambda: observed.append("provider"))
            handle = w.request_capability("logic", "edit_graph", 1)
            with self.assertRaises(sdk.PluginError):
                handle(w, {})
            observed.append(w.plugin_session() is outer)
        with patch.object(self.host, "_confirm_capability", return_value=True):
            self.run_open(opened)
        self.assertEqual(observed, ["editor", "provider", True])

    def test_old_modal_cancelled_during_exec_and_others_untouched(self):
        other = self.window("B")
        independent = QDialog(other)
        independent.show()
        results = []
        def opened(w):
            dialog = QDialog(w)
            QTimer.singleShot(10, dialog, lambda: w.access.tighten("view"))
            QTimer.singleShot(500, dialog, dialog.accept)
            results.append(dialog.exec())
            results.append(independent.isVisible())
        self.run_open(opened)
        self.assertEqual(results, [QDialog.Rejected, True])
        independent.close()

    def test_panel_same_snapshot_then_direct_revoke(self):
        events = []
        def panel(parent, session):
            session.on_invalidated(lambda: events.append(session.active))
            return QLabel("test", parent)
        self.provider.panels = {("watch", 1): sdk.PanelSpec("Watch", panel)}
        w = self.host
        w.panels.open(self.plugin)
        session, = w.panels.sessions.values()
        generation = session.generation
        w.set_runtime(frame("A"))
        self.assertIs(session.generation, generation)
        self.assertTrue(session.active)
        w.access.tighten("view")
        self.assertEqual(events, [False])
        self.assertFalse(w.panels.sessions)

    def test_ui_only_and_lifetime_end(self):
        with self.assertRaises(sdk.PluginError):
            self.host.plugin_session()
        observed = []
        def opened(w):
            life = w.plugin_session()
            def worker():
                for fn in (w.plugin_session, lambda: life.active, lambda: life.generation):
                    try:
                        fn()
                    except sdk.PluginError:
                        observed.append("blocked")
            thread = Thread(target=worker)
            thread.start()
            thread.join()
            life.on_invalidated(lambda: observed.append(life.active))
        self.run_open(opened)
        self.assertEqual(observed, ["blocked"] * 3 + [False])

    def test_modal_confirmation_rechecks_access_before_discard(self):
        w = self.host
        w.files._baseline = None
        def confirm(*args):
            w.access.set_plugin_enabled("recordings", False)
            return QMessageBox.Discard
        with patch.object(QMessageBox, "question", side_effect=confirm), patch.object(w.files, "_finish") as finish:
            self.run_open(lambda window: frame("stale"))
            finish.assert_not_called()
        self.assertEqual(w.runtime.project.name, "A")
        self.assertTrue(w.files.dirty)

    def test_queued_result_after_switch_cannot_repopulate(self):
        rows, events = ["old"], []

        def opened(w):
            life = w.plugin_session()
            label = QLabel("old", w)
            def cancel():
                rows.clear()
                label.clear()
                label.setDisabled(True)
                events.append("stop")
            def deliver():
                if life.active:
                    rows.append("late")
                events.append(label.text())
            life.on_invalidated(cancel)
            QTimer.singleShot(0, label, deliver)
            w.set_runtime(frame("B"))
            self.app.processEvents()
            events.append(label.isEnabled())
            return frame("stale")
        self.run_open(opened)
        self.assertEqual(rows, [])
        self.assertEqual(events, ["stop", "", False])
        self.assertEqual(self.host.runtime.project.name, "B")

    def test_revoke_during_editor_confirmation(self):
        w = self.host
        w.set_runtime(Runtime(w.runtime.project, mode="replay"))
        def confirm(*args):
            w.access.set_plugin_enabled("designer", False)
            w.access.set_plugin_enabled("designer", True)
            return True
        with patch.object(w, "request_capability", return_value=lambda *args: frame("stale").project), \
                patch("vvpulse.project_ui._confirm", side_effect=confirm) as ask:
            self.assertFalse(w.files.edit())
            ask.assert_called_once()
        self.assertEqual(w.runtime.project.name, "A")

    def test_worker_revoke_queued_to_ui(self):
        observed = []
        def opened(w):
            life = w.plugin_session()
            life.on_invalidated(lambda: observed.append(life.active))
            worker = Thread(target=lambda: w.access.mark_removed("recordings"))
            worker.start()
            worker.join()
            self.app.processEvents()
            return frame("late")
        self.run_open(opened)
        self.assertEqual(observed, [False])
        self.assertEqual(self.host.runtime.project.name, "A")
