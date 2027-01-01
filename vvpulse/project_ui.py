"""Window-owned Studio document controller. Only explicit actions invoke Designer."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from threading import get_ident

from PySide6.QtWidgets import QFileDialog, QMessageBox

from . import sdk
from .core import Project, ProjectError, Runtime
from .project_files import (
    MANIFEST_SUFFIX, PACKAGE_SUFFIX, PROJECT_SUFFIX, Document, Requirement, check_requirements, export_manifest,
    local_file, open_document, plugin_versions, save_as, save_document,
)
from .project_history import ProjectHistory

RECENT_KEY = "projects/recent"
RECENT_LIMIT = 10
_ACTIONS = {"edit": "project_edit", "save": "project_save", "restore": "project_edit",
            "export": "project_export", "import": "project_import"}


def _confirm(parent, title, message):
    return QMessageBox.question(parent, title, message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes


def _destination(parent, title, suffix, path=None):
    if not path:
        path, _ = QFileDialog.getSaveFileName(
            parent, title, "project" + suffix, f"VVPulse (*{suffix})",
            options=QFileDialog.DontConfirmOverwrite)
    if not path:
        return None
    text = os.fspath(path)
    return text if text.lower().endswith(suffix) else text + suffix


@dataclass(frozen=True, slots=True)
class _ExtensionToken:
    provider: sdk.Plugin
    revision: object


class ProjectController:
    def __init__(self, window):
        self.window = window
        self.settings = window.settings
        self.history = ProjectHistory(self.settings.fileName() if self.settings is not None else None)
        self.document = None
        self._stamp = self._baseline = None
        self._protected = False
        self._recent = ()
        self._owner = get_ident()
        self._revision = object()
        self.status = ""

    def allowed(self, action):
        if action == "open":
            return self.window.access.active
        if action == "recent":
            return self.window.access.active and self.window.access.mode == "engineering"
        return action in _ACTIONS and self.window.access.permits(_ACTIONS[action])

    def _grant(self, action):
        return self.window.access.require(_ACTIONS[action])

    @property
    def path(self):
        return self._stamp.path if self._stamp else None

    @property
    def dirty(self):
        return self.document is not None and self.document != self._baseline

    @property
    def can_edit(self):
        return self.document is not None and self.allowed("edit")

    @property
    def can_write(self):
        return self.document is not None and self.allowed("save")

    @property
    def recovery_count(self):
        if not self.allowed("restore"):
            return 0
        try:
            return len(self.history.drafts())
        except (OSError, ValueError):
            return 0

    @property
    def catalog(self):
        return plugin_versions(self.window.providers) if self.window.access.mode != "view" else {}

    @property
    def checks(self):
        return (check_requirements(self.document, self.catalog)
                if self.document and self.document.requirements else ())

    @property
    def limited(self):
        return any(row.status != "ok" for row in self.checks)

    def refresh(self):
        self.window._project_updated()

    def plugin_status_changed(self):
        self._update("插件可用状态已更新")

    def handoff_checks(self):
        """Explain availability without asking a provider to import or open."""
        if not self.document or not self.document.requirements:
            return ()
        window = self.window
        access = window.access
        if access.mode == "view" or window.discovery_error:
            reason = "unchecked" if access.mode == "view" else "unavailable"
            return tuple(replace(item, status=reason)
                         for item in check_requirements(self.document, {}))
        providers = {p.id: p for p in window.discovered_providers if type(p) is sdk.Plugin}
        rows = []
        for item in self.checks:
            provider = providers.get(item.id)
            if not access.plugin_enabled(item.id):
                item = replace(item, installed=None, status="disabled")
            elif provider is not None and not access.permits("plugin", provider):
                item = replace(item, installed=None, status="restricted")
            rows.append(item)
        return tuple(rows)

    def _update(self, text):
        if self.document and self.document.requirements and self.window.access.mode == "view":
            text += "  ·  只看模式未检查插件需求。"
        elif self.document and self.document.requirements and self.window.discovery_error:
            text += "  ·  插件发现异常，未检查插件需求。"
        elif self.limited:
            text += "  ·  插件需求未满足，兼容查看。请在工程管理中核对。"
        self.status = text
        self.refresh()

    def _remember_enabled(self):
        if self.settings is None:
            return getattr(getattr(self.window, "preferences", None), "remember_recent", True)
        return self.settings.value("projects/rememberRecent", True, type=bool)

    def recent(self):
        if not self.allowed("recent") or not self._remember_enabled():
            return ()
        if self.settings is None:
            return self._recent
        raw = self.settings.value(RECENT_KEY, "")
        if type(raw) is not str or len(raw) > 65536:
            return ()
        try:
            values = json.loads(raw)
        except (ValueError, RecursionError):
            return ()
        paths = []
        if type(values) is list:
            for item in values[:RECENT_LIMIT]:
                if type(item) is str and item.lower().endswith(".json"):
                    try:
                        if local_file(item).is_absolute() and item not in paths:
                            paths.append(item)
                    except ValueError:
                        continue
        return tuple(paths)

    def clear_recent(self):
        if not self.window.access.active:
            return
        self._recent = ()
        if self.settings is not None:
            self.settings.remove(RECENT_KEY)
            self.settings.sync()
        self.refresh()

    def _remember(self):
        if (not self.allowed("recent") or not self._remember_enabled() or not self.path
                or not self.path.name.lower().endswith(".json")):
            return
        path = str(self.path)
        others = [p for p in self.recent() if os.path.normcase(p) != os.path.normcase(path)]
        self._recent = tuple([path, *others][:RECENT_LIMIT])
        if self.settings is not None:
            self.settings.setValue(RECENT_KEY, json.dumps(self._recent, ensure_ascii=False))
            self.settings.sync()

    def _failure(self, title, exc):
        self.window._warning(title, str(exc))
        return False

    def _finish(self):
        try:
            self.history.finish()
        except (OSError, ValueError) as exc:
            self._failure("未能清除本次恢复草稿", exc)

    def _checkpoint(self):
        self._revision = object()
        if not self.dirty:
            self._finish()
            return True
        try:
            self.history.checkpoint(self.document)
            return True
        except (OSError, ValueError) as exc:
            return self._failure("无法自动保存，请手动另存工程", exc)

    def maybe_save(self, *, valid=None):
        """Called only when a switch or close is ready to commit."""
        if not self.dirty:
            return True
        buttons = QMessageBox.Discard | QMessageBox.Cancel
        if self.can_write:
            buttons |= QMessageBox.Save
        choice = QMessageBox.question(
            self.window, "工程尚未保存", "保存当前工程结构的修改？放弃后会清除本窗口的自动恢复草稿。"
            if self.can_write else "当前权限不能保存。放弃未保存的修改及自动恢复草稿？",
            buttons, QMessageBox.Cancel)
        if valid is not None and not valid():
            return False
        if choice == QMessageBox.Save and self.can_write:
            return self.save()
        if choice == QMessageBox.Discard:
            self._finish()
            return True
        return False

    def _activate(self, runtime, document, *, stamp=None, dirty=False, text=""):
        self.window._display_runtime(runtime)
        self.document = document
        self._baseline = None if dirty else document
        self._stamp = stamp
        self._protected = self.limited
        if stamp is not None:
            self._remember()
        saved = self._checkpoint()
        self._update(text)
        return saved

    def open(self, path=None):
        if not self.allowed("open"):
            return False
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self.window, "打开工程", "", "VVPulse 工程 (*.vvp.json *.vvpack.json *.json)")
        if not path or not self.allowed("open"):
            return False
        try:
            # Validate first. A failed open must leave the current work intact.
            doc, stamp = open_document(path)
            if self.dirty:
                before = self._stamp
                if not self.maybe_save():
                    return False
                if self._stamp != before and self.path == stamp.path:
                    doc, stamp = open_document(path)
            if not self.allowed("open"):
                return False
            self._activate(Runtime(doc.project), doc, stamp=stamp, text="已打开本地工程")
            return True
        except (OSError, ValueError) as exc:
            return self._failure("无法打开工程", exc)

    def adopt(self, runtime, *, edited=False, valid=None):
        """Provider frames are snapshots, never implicit saves or autosaves."""
        calls = self.window._calls
        if not calls.available() or not self.allowed("open"):
            return False
        if not isinstance(runtime, Runtime):
            raise ProjectError("工作台需要有效的 Runtime 数据源")
        if edited and not self.allowed("edit"):
            return False
        if self.document and runtime.project == self.document.project:
            generation = calls.document_generation
            self.window._display_runtime(runtime, same_snapshot=True)
            # A reset subscriber may have run a nested event loop. Never
            # refresh a closed host or overwrite the newer document's status.
            if (not calls.available() or calls.document_generation is not generation
                    or self.window.runtime is not runtime or (valid is not None and not valid())):
                return False
            self._update("已更新工作台快照")
            return True
        if edited and self.document and self.document.portable and not _confirm(
                self.window, "打开独立设备图", "Designer 返回的是独立设备图，不含当前工程的插件配置。"
                "可选择取消，使用「编辑工程」保留配置。是否打开独立副本？"):
            return False
        if valid is not None and not valid():
            return False
        if (not self.maybe_save(valid=valid) or (valid is not None and not valid())
                or not self.allowed("edit" if edited else "open")):
            return False
        self._activate(runtime, Document(runtime.project), dirty=edited,
                       text="未保存的独立副本" if edited else "已接收工作台快照")
        return True

    def close_project(self):
        if not self.maybe_save():
            return False
        self._activate(None, None)
        return True

    def _saved(self, stamp):
        self._revision = object()
        self._stamp = stamp
        self._baseline = self.document
        self._protected = self.limited
        self._finish()
        self._remember()
        self._update("已保存工程结构，未写入采样值")
        return True

    def save(self):
        if not self.can_write:
            return False
        if (not self.path or not self.path.name.lower().endswith(self.document.suffix)
                or self._protected or self.limited):
            return self.save_as()
        if not self.dirty:
            self._update("工程没有待保存的结构修改")
            return True
        try:
            if not self._grant("save"):
                return False
            return self._saved(save_document(self.document, self._stamp, self.history))
        except (OSError, ValueError) as exc:
            return self._failure("保存失败，原文件未替换", exc)

    def save_as(self, path=None):
        if not self.can_write:
            return False
        document = self.document
        if document.extensions and not _confirm(
                self.window, "保留插件配置", "另存将完整保留插件配置，包括本机未安装插件的纯数据。"
                "其中可能含有私密内容。对外分享建议使用「导出可携工程」。是否继续？"):
            return False
        path = _destination(self.window, "另存为新工程", document.suffix, path)
        if not path or document is not self.document or not self._grant("save"):
            return False
        try:
            return self._saved(save_as(document, path))
        except FileExistsError:
            return self._failure("另存失败", "目标已存在，请选择新文件名。")
        except (OSError, ValueError) as exc:
            return self._failure("无法另存工程", exc)

    def export(self, kind, path=None, *, include_extensions=False):
        if not self.document or not self.allowed("export"):
            return False
        document = self.document
        if kind == "manifest":
            suffix = MANIFEST_SUFFIX
            message = "清单只包含结构数量、声明的插件 ID 和版本、带配置的插件 ID。"
        elif kind == "portable":
            suffix = PACKAGE_SUFFIX
            message = ("将导出工程名称、设备图、信号名称、单位与插件需求。"
                       "不含当前读数和最近文件路径。分享前请检查名称等内容。")
            message += ("将包含全部插件配置，可能含有私密数据。" if include_extensions
                        else "不包含插件配置。")
        elif kind == "graph":
            suffix = PROJECT_SUFFIX
            message = "仅导出工程名称、设备图和信号定义，不含插件需求、配置或读数。"
        else:
            return False
        if not _confirm(self.window, "确认导出", message + "\n是否继续？"):
            return False
        path = _destination(self.window, "导出为新文件", suffix, path)
        if not path or document is not self.document or not self._grant("export"):
            return False
        try:
            if kind == "manifest":
                export_manifest(document, path)
            else:
                copy = document.share_copy(include_extensions=kind == "portable" and include_extensions)
                save_as(copy if kind == "portable" else Document(copy.project), path)
            self._update("已导出独立文件，当前工程保持不变")
            return True
        except FileExistsError:
            return self._failure("导出失败", "目标已存在，请选择新文件名。")
        except (OSError, ValueError) as exc:
            return self._failure("无法导出", exc)

    def new(self):
        return self._designer(create=True)

    def edit(self):
        return self._designer(create=False)

    def _designer(self, *, create):
        active = self.document
        access = self.window.access
        calls = self.window._calls
        document_generation = calls.document_generation
        epoch = access.plugin_epoch("designer")

        def current():
            return (calls.available() and calls.document_generation is document_generation
                    and active is self.document and self.allowed("edit")
                    and access.plugin_epoch("designer") == epoch and access.plugin_enabled("designer"))

        if not calls.available() or (not create and active is None) or not self._grant("edit"):
            return False
        if not create and active.extensions and not _confirm(
                self.window, "编辑设备图", "插件配置将原样保留。Studio 不能核验配置中引用的设备和信号。"
                "修改后请手动核对。是否继续？"):
            return False
        try:
            if not current():
                return False
            editor = self.window.request_capability("designer", "edit_project", 1)
            if editor is None or not current():
                return False
            project = editor(self.window, None if create else active.project)
            if project is None or not current():
                return False
            if type(project) is not Project:
                raise ProjectError("Designer 未返回有效工程")
            if create:
                return self._new_copy(Document(project), "新建工程", "edit", valid=current)
            if project == active.project:
                return True
            runtime = self.window.runtime
            if (runtime.mode != "offline" or runtime.snapshot()) and not _confirm(
                    self.window, "转为离线工程", "应用修改后将退出当前快照并清空工作台读数。是否继续？"):
                return False
            if not current():
                return False
            updated = replace(active, project=project)
            self.window._display_runtime(Runtime(project))
            self.document = updated
            self._checkpoint()
            self._update("设备图已更新" if self.dirty else "已恢复原设备图")
            return True
        except (OSError, ValueError) as exc:
            return self._failure("无法编辑工程", exc)

    def _provider_requirement(self, provider):
        if (get_ident() != self._owner or type(provider) is not sdk.Plugin or not self.can_edit
                or not self.window.access.permits("plugin", provider)):
            raise ProjectError("当前会话无法编辑工程的插件配置")
        matches = [p for p in self.window.providers if type(p) is sdk.Plugin and p.id == provider.id]
        if len(matches) != 1 or matches[0] is not provider:
            raise ProjectError("当前工程插件入口不可用")
        version = self.catalog.get(provider.id)
        expected = next((r.version for r in self.document.requirements if r.id == provider.id), None)
        if expected is not None and version != expected:
            raise ProjectError("插件版本与工程需求不符")
        return Requirement(provider.id, version)

    def extension_context(self, provider):
        """Host-only. Never pass this token or another provider's data to an editor."""
        requirement = self._provider_requirement(provider)
        config = self.document.extensions.get(requirement.id)
        return _ExtensionToken(provider, self._revision), self.document.project, config

    def commit_extension(self, provider, token, data):
        requirement = self._provider_requirement(provider)
        if (type(token) is not _ExtensionToken or token.provider is not provider
                or token.revision is not self._revision):
            raise ProjectError("工程已经变化，请重新读取插件配置")
        updated = self.document.with_extension(requirement, data)
        if not self._grant("edit"):
            raise ProjectError("当前会话无法保存插件配置")
        if updated != self.document:
            self.document = updated
            self._checkpoint()
            self._update("插件配置已更新，请保存可携工程")
        return True

    def set_requirements(self, rows):
        if not self.can_edit or not self._grant("edit"):
            return False
        try:
            if self.document.requirements == tuple(rows):
                return True
            self.document = replace(self.document, requirements=tuple(rows), portable=True)
            self._checkpoint()
            self._update("插件需求已更新，请保存可携工程")
            return True
        except ProjectError as exc:
            return self._failure("无法更新插件需求", exc)

    def _new_copy(self, document, text, action, *, recovered=None, valid=None):
        if (not self.allowed(action) or not self.maybe_save(valid=valid) or not self.allowed(action)
                or (valid is not None and not valid())):
            return False
        saved = self._activate(Runtime(document.project), document, dirty=True, text=text)
        if saved and recovered is not None:
            try:
                self.history.draft(recovered, discard_if=document)
            except (ValueError, OSError) as exc:
                self._failure("已恢复副本，未能清除原草稿", exc)
            self.refresh()
        return True

    def import_project(self, project):
        if type(project) is not Project or not self._grant("import"):
            return False
        return self._new_copy(Document(project), "已导入离线工程副本", "import")

    def restore_item(self, item, *, backup=False, discard=False):
        if not self._grant("restore"):
            return False
        try:
            if backup:
                if self.path is None or discard:
                    return False
                document = self.history.version(self.path, item)
            else:
                document = self.history.draft(item)
            message = ("永久删除选中的恢复草稿？" if discard else
                       "将作为未保存的离线副本打开。原文件不会被覆盖，当前读数不会带入。是否继续？")
            if not _confirm(self.window, "清除草稿" if discard else "恢复工程", message):
                return False
            if not self.allowed("restore"):
                return False
            if discard:
                self.history.draft(item, discard_if=document)
                self.refresh()
                return True
            return self._new_copy(document, "已恢复到独立副本，请另存新文件", "restore",
                                  recovered=None if backup else item)
        except (ValueError, OSError) as exc:
            return self._failure("无法处理恢复记录", exc)

    def manage(self, *, recovery=False):
        if not self.allowed("open"):
            return
        from .project_dialog import ProjectDialog
        dialog = ProjectDialog(self, recovery=recovery)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def restore(self):
        if self.allowed("restore"):
            self.manage(recovery=True)

    def import_legacy(self):
        if self.allowed("import"):
            from .legacy_ui import import_legacy
            return import_legacy(self)
        return False
