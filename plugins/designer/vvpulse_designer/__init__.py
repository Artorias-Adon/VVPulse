"""Optional VVPulse editor. Opening it never edits a running session."""

from vvpulse.core import Project, Runtime


def edit_project(parent, project: Project | None = None) -> Project | None:
    """Create an editable copy. Only an explicit apply returns it to the caller."""
    from .preview import Editor

    dialog = Editor(parent, project, embedded=True)
    try:
        return dialog.design.project if dialog.exec() and dialog.applied else None
    finally:
        dialog.deleteLater()


class Designer:
    id = "designer"
    title = "工程设计器"
    description = "绘制设备连接图，设置信号与单位，保存为本地工程。"
    capabilities = {("edit_project", 1): edit_project}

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
