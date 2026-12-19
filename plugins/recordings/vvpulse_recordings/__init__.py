"""User-selected, local recording inspection. No persistent provider state."""

from pathlib import Path

from vvpulse.core import Project, Runtime

from .recording import read_recording


class Recordings:
    id = "recordings"
    title = "录制数据查看"
    description = "选择工程和长表 CSV，在设备连接图或数据表中按采样时间回放。"

    @property
    def panels(self):
        from vvpulse.panel_api import PanelSpec
        from .preview import SignalWatch
        return {("watch", 1): PanelSpec("信号观察", SignalWatch)}

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from .preview import Preview

        project_file, _ = QFileDialog.getOpenFileName(
            parent, "选择信号所属工程", "", "VVPulse (*.vvp.json)"
        )
        if not project_file:
            return None
        try:
            project = Project.load(project_file)
            csv_file, _ = QFileDialog.getOpenFileName(
                parent, "选择录制数据  ·  time_ns, signal, value, quality", "", "CSV (*.csv)"
            )
            if not csv_file:
                return None
            recording = read_recording(project, Path(csv_file))
        except (OSError, ValueError) as exc:
            message = QMessageBox(QMessageBox.Warning, "无法打开录制数据", "", parent=parent)
            message.setTextFormat(Qt.PlainText)
            message.setText(str(exc))
            message.exec()
            message.deleteLater()
            return None

        dialog = Preview(parent, recording)
        try:
            if dialog.exec():
                return recording.runtime_at(dialog.cursor.index)
            return None
        finally:
            dialog.pause()
            dialog.deleteLater()


provider = Recordings()
