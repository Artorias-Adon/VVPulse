"""Optional VVPulse editor. Opening it never edits a running session."""

from vvpulse.core import Runtime


class Designer:
    id = "designer"
    title = "工程设计器"
    description = "绘制设备连接图，设置信号与单位，保存为本地工程。"

    def open(self, parent: object) -> Runtime | None:
        from .preview import Editor

        current = getattr(parent, "runtime", None)
        dialog = Editor(parent, current.project if isinstance(current, Runtime) else None)
        try:
            if dialog.exec():
                return Runtime(dialog.design.project, mode="offline")
            return None
        finally:
            dialog.deleteLater()


provider = Designer()
