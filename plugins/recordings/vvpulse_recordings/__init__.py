"""User-selected, local recording inspection. No persistent provider state."""

from vvpulse.core import Runtime

from .recording import read_recording


def _favorites(parent, session):
    from .favorites_ui import FavoritesPanel
    return FavoritesPanel(parent, session)


class Recordings:
    id = "recordings"
    title = "录制数据查看"
    description = "打开工程后，选择信号观察面板中的只读回放，或选择信号收藏。"

    @property
    def panels(self):
        from vvpulse.panel_api import PanelSpec
        from .preview import SignalWatch
        return {("watch", 1): PanelSpec("信号观察", SignalWatch),
                ("favorites", 1): PanelSpec("信号收藏", _favorites)}

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        from shiboken6 import isValid
        from .preview import Preview
        from .jobs import run_job
        from .recording import load_project, load_source

        # A Studio-parented picker requires the public revocation contract.
        # Keep standalone open(None) separate from delegated host calls.
        current = getattr(parent, "plugin_session", None)
        grant = current() if callable(current) else None
        if parent is not None and grant is None:
            from vvpulse.sdk import PluginError
            raise PluginError("普通入口缺少可失效的授权会话。请先打开工程，再选择信号观察面板中的只读回放。")

        def active():
            return (parent is None or isValid(parent)) and (grant is None or grant.active)

        def choose(title, filters):
            if not active():
                return ""
            def cancel():
                picker = QApplication.activeModalWidget()
                if (isinstance(picker, QFileDialog) and picker.parentWidget() is parent
                        and picker.windowTitle() == title):
                    picker.reject()
            detach = grant.on_invalidated(cancel) if grant is not None else None
            try:
                return QFileDialog.getOpenFileName(
                    parent, title, "", filters, options=QFileDialog.DontUseNativeDialog)[0]
            finally:
                if detach:
                    detach()

        project_file = choose("选择信号所属工程", "VVPulse (*.vvp.json)")
        if not project_file or not active():
            return None
        try:
            project = run_job(parent, "读取工程", lambda check: load_project(project_file), active=active)
            if project is None or not active():
                return None
            csv_file = choose("选择录制数据  ·  time_ns, signal, value, quality", "CSV (*.csv)")
            if not csv_file or not active():
                return None
            source = run_job(parent, "读取录制数据并建立时间索引",
                             lambda check: load_source(project, csv_file, check), active=active)
            if source is None or not active():
                return None
            recording = source.recording
        except (OSError, ValueError) as exc:
            if not active():
                return None
            message = QMessageBox(QMessageBox.Warning, "无法打开录制数据", "", parent=parent)
            message.setTextFormat(Qt.PlainText)
            message.setText("文件读取失败，请检查权限和路径。" if isinstance(exc, OSError) else str(exc))
            detach = grant.on_invalidated(lambda: isValid(message) and message.reject()) if grant else None
            try:
                message.exec()
            finally:
                if detach:
                    detach()
                if isValid(message):
                    message.deleteLater()
            return None

        dialog = Preview(parent, recording, source=source)
        detach = None
        def retire():
            dialog.selected_frame = None
            if not isValid(dialog):
                return
            if not dialog.closed_preview:
                dialog.reject()
            else:
                dialog.cursor.index = -1
        try:
            if not active():
                return None
            if grant is not None:
                detach = grant.on_invalidated(retire)
            result = dialog.exec()
            if result != Preview.Accepted or not active() or not isValid(dialog):
                return None
            # A standalone caller may finish exec via setResult + hide, without
            # sending done(). Complete the same one-shot retirement in that case.
            # Studio always requires the frame captured at actual acceptance.
            if parent is None and not dialog.closed_preview:
                dialog.accept()
            if isValid(dialog) and active() and dialog.selected_frame is not None:
                return recording.runtime_at(dialog.selected_frame)
            return None
        finally:
            if detach:
                detach()
            if isValid(dialog):
                dialog.finish_review()
                dialog.selected_frame = None
                dialog.cursor.index = -1
                dialog.deleteLater()


provider = Recordings()
