"""Optional VVPulse editor. Opening it never edits a running session."""

from vvpulse.core import Project, Runtime
from vvpulse.sdk import PluginError


def _session(parent):
    # A nested editor may be parented to a caller's modal, not Studio.
    # Only use the optional public lifetime. A refused lookup must propagate.
    while parent is not None:
        current = getattr(parent, "plugin_session", None)
        if callable(current):
            grant = current()
            if grant is None or not grant.active:
                raise PluginError("设计器会话已失效")
            return grant
        parent = parent.parentWidget()
    return None  # Legacy Studio retains the base editor only.


def edit_project(parent, project: Project | None = None) -> Project | None:
    """Create an editable copy. Only an explicit apply returns it to the caller."""
    from .preview import Editor

    try:
        session = _session(parent)
    except PluginError:
        return None
    dialog = Editor(parent, project, embedded=True, session=session)
    try:
        if dialog.exec() and dialog.applied and dialog.session_valid():
            return dialog.design.project
        return None
    finally:
        if not dialog.disposed:
            dialog.deleteLater()


class Designer:
    id = "designer"
    title = "工程设计器"
    description = "绘制设备连接图，设置信号与单位，保存为本地工程。"
    capabilities = {("edit_project", 1): edit_project}

    def open(self, parent: object) -> Runtime | None:
        from .preview import Editor

        try:
            session = _session(parent)
        except PluginError:
            return None
        current = getattr(parent, "runtime", None)
        dialog = Editor(parent, current.project if isinstance(current, Runtime) else None,
                        session=session)
        try:
            if dialog.exec() and dialog.session_valid():
                return Runtime(dialog.design.project, mode="offline")
            return None
        finally:
            if not dialog.disposed:
                dialog.deleteLater()


provider = Designer()
