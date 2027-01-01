"""The VVPulse Studio shell. Projects provide structure, never executable code."""

import sys
from contextlib import contextmanager
from time import perf_counter_ns
from shiboken6 import isValid

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QListWidget,
    QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy, QStackedWidget, QToolBar,
    QVBoxLayout, QWidget,
)

from . import sdk
from .brand import icon, logo
from .core import ProjectError
from .diagnostics import SessionMetrics
from .permissions import ACCESS, AccessSession
from .panel_api import PluginSession
from .plugin_lifecycle import StudioCalls
from .plugin_center import PLUGIN_USES, PluginsDialog as _Plugins, load_disabled
from .project_ui import ProjectController
from .settings_ui import StudioSettings
from .workspace import (
    ActionButton, ElidedLabel, MapPage, Navigation, Pane, SignalList, Signals,
    Welcome, label as _label, row, sync_buttons,
)
from .workspace_layouts import WorkspaceLayouts
from .workspace_panels import WorkspacePanels
from .workspace_theme import current_theme, surface

MODES = {"offline": "离线", "live": "实时", "replay": "回放", "simulation": "仿真"}


class _Permissions(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("VVPulse 会话权限")
        self.setObjectName("permissions")
        self.setStyleSheet(surface(parent.theme, parent.compact) + f"""
            QDialog#permissions {{ background: {parent.theme.paper}; }}
            QLabel#warning {{ color: {parent.theme.warning}; padding: 8px; }}
        """)
        self.setMinimumWidth(518)
        self.session = parent.access
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        heading = row(gap=10)
        heading.addWidget(_label("会话权限", "heading"))
        heading.addStretch()
        heading.addWidget(_label("当前 · " + ACCESS[self.session.mode], "heading"))
        layout.addLayout(heading)
        layout.addWidget(_label(
            "工程模式　　允许安装插件，每次打开前确认来源\n"
            "离线分析　　仅可使用已核验的教学、录制、仿真和逻辑插件\n"
            "只看工程　　可打开工程、查看节点数据，停用所有插件", "note"))
        layout.addWidget(_label("本次会话只能收紧权限。放宽需要重启，已有读数仍可查看。", "warning"))
        layout.addWidget(_label("最近操作  ·  仅保留在本次会话", "heading"))
        history = QListWidget()
        history.setFixedHeight(106)
        for event in reversed(self.session.history):
            history.addItem(f"{event.time}     {event.result}     {event.action}   ·   {event.target}")
        layout.addWidget(history)
        controls = row(gap=10)
        self.choice = QComboBox()
        self.choice.setAccessibleName("会话权限")
        levels = list(ACCESS)
        for mode in levels[levels.index(self.session.mode):]:
            self.choice.addItem(ACCESS[mode], mode)
        self.choice.setEnabled(self.choice.count() > 1)
        controls.addWidget(self.choice, 1)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        controls.addWidget(close)
        submit = QPushButton("收紧权限")
        submit.setObjectName("primary")
        submit.clicked.connect(self.confirm)
        submit.setEnabled(False)
        self.choice.currentIndexChanged.connect(lambda index: submit.setEnabled(index > 0))
        controls.addWidget(submit)
        layout.addLayout(controls)

    def confirm(self):
        selected = self.choice.currentData()
        if QMessageBox.question(
            self, "确认收紧权限", f"切换到「{ACCESS[selected]}」？本次会话不能恢复原权限。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes:
            self.session.tighten(selected)
            self.accept()


class _PluginHelp(QObject):
    """Handle unclaimed F1 presses only inside this provider's modal windows."""

    def __init__(self, studio, key):
        super().__init__()
        self.studio = studio
        self.key = key

    def eventFilter(self, target, event):
        if (event.type() != QEvent.KeyPress or event.key() != Qt.Key_F1
                or event.modifiers() != Qt.NoModifier or not isinstance(target, QWidget)):
            return False
        dialog = QApplication.activeModalWidget()
        if (not isinstance(dialog, QDialog) or isinstance(dialog, (QMessageBox, QFileDialog))
                or target.window() is not dialog or self.studio.help_dialog is not None):
            return False
        parent = dialog.parentWidget()
        while parent is not None and parent is not self.studio:
            parent = parent.parentWidget()
        if parent is None:
            return False
        if not event.isAutoRepeat():
            self.studio.show_help(self.key, dialog)
        return True


class MainWindow(QMainWindow):
    def __init__(self, runtime=None, providers=None, *, installer=None, access="engineering",
                 capabilities=None, settings=None, session=None):
        super().__init__()
        self.diagnostics = SessionMetrics()
        self.access = AccessSession(access, capabilities=capabilities, session=session)
        load_disabled(self.access, settings)
        self.settings = settings
        self.installer = installer
        self.setObjectName("studio")
        self.setWindowTitle("VVPulse Studio")
        self.setWindowIcon(QIcon(logo(96)))
        self.setMinimumSize(650, 420)
        self.resize(1230, 770)
        self.setDockNestingEnabled(True)
        self.discovery_error = ""
        self.help_dialog = None
        try:
            available = () if self.access.mode == "view" else tuple(
                sdk.discover() if providers is None else providers)
        except sdk.PluginError as exc:
            available = ()
            self.discovery_error = str(exc)
            self.diagnostics.warnings += 1
        self._capabilities = sdk.CapabilitySession(self.access, available)
        self.destroyed.connect(self._capabilities.close)
        self._plugin_stack = []
        self.runtime = None
        self.node_id = None
        self.actions_by_id = {}
        self.preferences = StudioSettings(self)
        self.files = ProjectController(self)
        self.node_dock = Pane("设备导航", "devicesDock", "devices", self)
        self.signal_dock = Pane("节点信号", "signalsDock", "scope", self)
        self.addDockWidget(Qt.LeftDockWidgetArea, self.node_dock)
        self.addDockWidget(Qt.RightDockWidgetArea, self.signal_dock)
        self.layouts = WorkspaceLayouts(self, [self.node_dock, self.signal_dock])
        self._calls = StudioCalls(self)
        self.panels = WorkspacePanels(self)
        self._actions()
        self.preferences.register_actions()
        self._header()
        self._status()
        self.home = Welcome(self.actions_by_id, self.open_project)
        self.new_button = self.home.new_button
        self.start_button = self.home.start_button
        self.pages = QStackedWidget()
        self.pages.addWidget(self.home)
        self.setCentralWidget(self.pages)
        self.content = self.home
        self.layouts.changed.connect(self._layout_changed)
        for dock in self.layouts.docks:
            dock.topLevelChanged.connect(self._layout_changed)
            dock.visibilityChanged.connect(self._layout_changed)
        QApplication.styleHints().colorSchemeChanged.connect(self._system_changed)
        self.apply_preferences()
        if runtime is not None:
            self.set_runtime(runtime)
        self._project_updated()
        if self.layouts.problem:
            self.statusBar().showMessage(self.layouts.problem, 6000)

    def _action(self, key, text, callback, shortcut="", checkable=False):
        action = QAction(text, self)
        action.setObjectName(key)
        action.setCheckable(checkable)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if checkable:
            action.triggered.connect(callback)
        else:
            action.triggered.connect(lambda checked=False: callback())
        self.addAction(action)
        self.actions_by_id[key] = action
        return action

    def _actions(self):
        a = self._action
        a("project.new", "新建工程…", self._new_project, QKeySequence.New)
        a("project.open", "打开工程…", self.open_project, QKeySequence.Open)
        a("project.edit", "编辑设备图…", self.files.edit, "Ctrl+E")
        a("project.save", "保存工程", self.files.save, QKeySequence.Save)
        a("project.save_as", "工程另存为…", self.files.save_as, "Ctrl+Shift+S")
        a("project.manage", "工程管理…", self.files.manage, "Ctrl+Shift+M")
        a("project.import", "导入 VVPhmi 工程…", self.files.import_legacy)
        a("project.restore", "恢复草稿…", self.files.restore)
        a("project.clear_recent", "清空最近工程记录", self.files.clear_recent)
        a("project.close", "关闭工程，返回首页", self.files.close_project, "Ctrl+W")
        a("studio.quit", "退出工作台", self.close, "Ctrl+Q")
        a("view.zoom_in", "放大", lambda: self.diagram.zoom(1.2), "Ctrl+=")
        a("view.zoom_out", "缩小", lambda: self.diagram.zoom(1 / 1.2), "Ctrl+-")
        a("view.fit", "适应画面", lambda: self.diagram.fit(), "Ctrl+0")
        a("view.nodes", "设备导航", self.node_dock.setVisible, "Ctrl+1", True)
        a("view.signals", "节点信号", self.signal_dock.setVisible, "Ctrl+2", True)
        a("view.search", "查找设备或信号", self._search, "Ctrl+F")
        a("view.focus", "专注模式", self.layouts.set_focus, "F10", True)
        a("view.fullscreen", "全屏", self.layouts.set_fullscreen, "F11", True)
        a("view.save_layout", "保存当前布局…", self.layouts.prompt_save)
        a("view.layouts", "应用或移除布局…", self.layouts.manage)
        a("view.reset_layout", "重置面板布局", self.layouts.reset)
        a("view.recall", "找回浮动面板", lambda: self.layouts.recover(force=True))
        a("studio.plugins", "插件中心…", self.open_plugins, "Ctrl+Shift+E")
        a("studio.access", "会话权限…", self.permissions)
        a("studio.accounts", "用户与角色…", self.preferences.show_accounts)
        a("studio.diagnostics", "工作台诊断…", self.show_diagnostics)
        a("studio.preferences", "工作台设置…", self.preferences.show_settings, "Ctrl+,")
        a("studio.commands", "查找命令…", self.preferences.show_commands, "Ctrl+Shift+P")
        a("studio.help", "离线帮助中心",
          lambda: self.show_help(self.panels.help_key(QApplication.focusWidget())), "F1")

    def _fill(self, menu, keys):
        for key in keys.split():
            if key == "|":
                menu.addSeparator()
            else:
                menu.addAction(self.actions_by_id[key])

    def _header(self):
        actions = self.actions_by_id
        menu = self.menuBar()
        menu.setNativeMenuBar(False)
        self.project_menu = menu.addMenu("工程(&F)")
        self._fill(self.project_menu, "project.new project.open")
        self.recent_menu = self.project_menu.addMenu("最近工程")
        self._fill(self.project_menu, "project.manage project.restore project.import | project.edit project.save "
                   "project.save_as | project.close studio.quit")
        self.view_menu = menu.addMenu("视图(&V)")
        self._fill(self.view_menu, "view.nodes view.signals view.search | view.zoom_in "
                   "view.zoom_out view.fit | view.focus view.fullscreen | view.save_layout "
                   "view.layouts view.recall view.reset_layout")
        self.panels_menu = self.view_menu.addMenu("插件面板")
        self.panels_menu.setEnabled(False)
        self.tools_menu = menu.addMenu("工具(&T)")
        self._fill(self.tools_menu, "studio.commands studio.plugins studio.diagnostics | "
                   "studio.access studio.accounts studio.preferences")
        self.help_menu = menu.addMenu("帮助(&H)")
        self._fill(self.help_menu, "studio.help")

        self._brand_corner = brand = QWidget(menu)
        left = row(brand, 7, (12, 0, 16, 0))
        self.mark = _label()
        left.addWidget(self.mark)
        self.brand = _label("VVPulse Studio", "brand")
        left.addWidget(self.brand)
        menu.setCornerWidget(brand, Qt.TopLeftCorner)
        self._shortcut_corner = shortcuts = QWidget(menu)
        tools = row(shortcuts, 4, (0, 0, 10, 0))
        self.command_button = ActionButton(actions["studio.commands"], "查找命令", "search", "search")
        tools.addWidget(self.command_button)
        tools.addWidget(ActionButton(actions["studio.preferences"], symbol="settings", style="icon"))
        self.help_button = ActionButton(actions["studio.help"], symbol="help", style="icon")
        tools.addWidget(self.help_button)
        menu.setCornerWidget(shortcuts, Qt.TopRightCorner)

        self.project_strip = QToolBar("工程", self)
        self.project_strip.setObjectName("projectStrip")
        self.project_strip.setMovable(False)
        self.project_strip.setFloatable(False)
        self.addToolBar(self.project_strip)
        body = QWidget()
        body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        bar = row(body, 6, (12, 0, 10, 0))
        self.file_icon = _label()
        bar.addWidget(self.file_icon)
        self.project_name = ElidedLabel("heading")
        bar.addWidget(self.project_name, 1)
        self.unsaved = _label("未保存", "status")
        bar.addWidget(self.unsaved)
        self.open_button = ActionButton(actions["project.open"], "打开", "open")
        self.save_button = ActionButton(actions["project.save"], "保存", "save")
        self.edit_button = ActionButton(actions["project.edit"], "编辑设备图", "edit")
        self.manage_button = ActionButton(actions["project.manage"], "工程管理", "devices")
        self.plugins_button = ActionButton(actions["studio.plugins"], "插件中心", "plugins")
        for button in (self.open_button, self.save_button, self.edit_button,
                       self.manage_button, self.plugins_button):
            bar.addWidget(button)
        self.project_strip.addWidget(body)
        self.project_strip.hide()

    def _status(self):
        bar = self.statusBar()
        self.mode = _label("", "mode")
        self.info = ElidedLabel("note")
        self.info.setMinimumHeight(24)
        self.window_count = ActionButton(self.actions_by_id["view.recall"], style="tiny")
        self.access_button = ActionButton(self.actions_by_id["studio.access"], style="tiny")
        bar.addWidget(self.mode)
        bar.addWidget(self.info, 1)
        bar.addPermanentWidget(self.window_count)
        bar.addPermanentWidget(self.access_button)

    def createPopupMenu(self):
        if self.runtime is None:
            return None
        menu = QMenu(self)
        self._fill(menu, "view.nodes view.signals | view.recall view.reset_layout")
        return menu

    def paintEvent(self, event):
        super().paintEvent(event)
        self.diagnostics.painted()

    def show_diagnostics(self):
        from .diagnostics_ui import DiagnosticsDialog
        dialog = DiagnosticsDialog(self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "command_button"):
            self._resize_header()
        if hasattr(self, "layouts"):
            self.layouts.resize_default(event.oldSize().width())

    def _resize_header(self):
        small = self.width() < 840
        tiny = self.width() < 760
        key = self.actions_by_id["studio.commands"].shortcut().toString(QKeySequence.NativeText)
        signature = (small, tiny, key, self.compact)
        if getattr(self, "_header_size", None) == signature:
            return
        self._header_size = signature
        self.brand.setText("VVPulse" if small else "VVPulse Studio")
        self.command_button.caption = "" if tiny else "查找命令" + (f"       {key}" if key and not small else "")
        self.command_button.sync()
        for corner in (self._shortcut_corner, self._brand_corner):
            corner.setFixedSize(corner.sizeHint().width(), self.menuBar().height())
        # Recompute reserved space immediately at the compact breakpoint.
        self.menuBar().setCornerWidget(self._brand_corner, Qt.TopLeftCorner)
        self.menuBar().setCornerWidget(self._shortcut_corner, Qt.TopRightCorner)
        for button, full, short in ((self.open_button, "打开", ""), (self.save_button, "保存", ""),
                                    (self.edit_button, "编辑设备图", "编辑"),
                                    (self.manage_button, "工程管理", "管理")):
            button.caption = short if small else full
            button.sync()

    def _system_changed(self):
        if self.preferences.theme == "system":
            self.apply_preferences()

    def apply_preferences(self):
        t = self.theme = current_theme(self.preferences.theme)
        self.compact = self.preferences.density == "compact"
        self.setAnimated(not self.preferences.reduce_motion)
        self._sheet = surface(t, self.compact)
        self.setStyleSheet(f"""
            QMainWindow#studio {{ background: {t.paper}; }}
            QMainWindow#studio::separator {{ width: 3px; height: 3px; background: {t.line}; }}
            QMainWindow#studio::separator:hover {{ background: {t.focus}; }}
            QMainWindow#studio QTabBar::tab {{ background: {t.paper}; color: {t.text}; padding: 6px; }}
            QMainWindow#studio QTabBar::tab:selected {{ background: {t.selected}; color: {t.accent}; }}
        """)
        self.menuBar().setFixedHeight(40 if self.compact else 48)
        self.menuBar().setStyleSheet(self._sheet + f"""
            QMenuBar {{ background: {t.paper}; }}
            QMenuBar::item {{ padding: {11 if self.compact else 14}px 7px; }}
        """)
        self.project_strip.setStyleSheet(self._sheet + f"""
            QToolBar#projectStrip {{ background: {t.paper}; border-top: 1px solid {t.line};
                border-bottom: 1px solid {t.line}; padding: 3px 0; }}
        """)
        self.statusBar().setStyleSheet(self._sheet)
        self.home.setStyleSheet(self._sheet)
        self.home.set_theme(t, self.compact)
        self.panels.set_theme()
        for widget in (self.menuBar(), self.project_strip, self.statusBar(), self.home):
            sync_buttons(widget, t)
        for dock in self.layouts.docks:
            dock.theme = t
            dock.setStyleSheet(self._sheet)
            dock.update_icons()
        self.mark.setPixmap(logo(30, light=t.dark))
        self.file_icon.setPixmap(icon("file", t.accent).pixmap(18, 18))
        if self.runtime:
            self._theme_workspace()
        self._resize_header()

    def _theme_workspace(self):
        self.content.setStyleSheet(self._sheet)
        sync_buttons(self.content, self.theme)
        self.diagram.set_theme(self.theme)
        for view in (self.navigation.view, self.signals_view):
            delegate = view.itemDelegate()
            delegate.theme, delegate.compact = self.theme, self.compact
            view.doItemsLayout()
            view.viewport().update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and event.modifiers() == Qt.NoModifier:
            if self.layouts.focus:
                self.layouts.set_focus(False)
                return
            if self.isFullScreen():
                self.layouts.set_fullscreen(False)
                return
        super().keyPressEvent(event)

    def _search(self):
        self.layouts.set_focus(False)
        self.node_dock.show()
        self.node_dock.raise_()
        self.navigation.search.setFocus()
        self.navigation.search.selectAll()

    def _layout_changed(self):
        enabled = self.runtime is not None
        focus = self.layouts.focus
        self.project_strip.setVisible(enabled and not focus)
        actions = self.actions_by_id
        actions["view.focus"].setChecked(focus)
        actions["view.fullscreen"].setChecked(self.isFullScreen())
        for key, dock in zip(("view.nodes", "view.signals"), self.layouts.docks):
            actions[key].setEnabled(enabled and not focus)
            actions[key].setChecked(enabled and not dock.isHidden())
        count = len(self.layouts.floating())
        actions["view.recall"].setEnabled(enabled and count > 0)
        actions["view.save_layout"].setEnabled(enabled and not focus)
        actions["view.layouts"].setEnabled(enabled and bool(self.layouts.named))
        self.window_count.caption = f"浮动面板 {count}  ·  找回"
        self.window_count.sync()
        self.window_count.setVisible(bool(count))
        if enabled:
            if focus:
                self.content.hint.display("专注模式    ·    按 Esc 恢复面板")
            else:
                self.content.hint.display("滚轮缩放    ·    拖动平移    ·    点击设备查看节点信号")

    @property
    def providers(self):
        return tuple(p for p in self.discovered_providers if self.access.plugin_enabled(p.id))

    @property
    def discovered_providers(self):
        return self._capabilities.providers

    def plugin_changed(self, plugin_id):
        self._capabilities.revoke(plugin_id)
        self.panels.prune(plugin_id)
        if self.help_dialog is not None:
            self.help_dialog.close()
        self.files.plugin_status_changed()

    def closeEvent(self, event):
        if not self.access.active:
            self._calls.shutdown()
            self.panels.close_all()
            self._capabilities.close()
            event.accept()
            return
        if not self.files.maybe_save():
            event.ignore()
            return
        self.layouts.persist()
        super().closeEvent(event)
        if event.isAccepted():
            self._calls.shutdown()
            self.panels.close_all()
            self._capabilities.close()

    def permitted_plugins(self):
        order = {name: index for index, name in enumerate(PLUGIN_USES)}
        allowed = (p for p in self.providers if self.access.permits("plugin", p))
        return tuple(sorted(allowed, key=lambda item: order.get(item.id, len(order))))

    def show_help(self, key="studio", owner=None):
        if self.help_dialog is not None:
            self.help_dialog.raise_()
            return
        from .help_ui import HelpDialog
        dialog = HelpDialog(owner or self, self.permitted_plugins(), key)
        self.help_dialog = dialog
        dialog.setAttribute(Qt.WA_DeleteOnClose)

        def closed():
            # During QObject destruction Qt may expose a temporary QObject
            # wrapper as sender. Compare the original dialog instead.
            if self.help_dialog is dialog:
                self.help_dialog = None

        dialog.finished.connect(closed)
        dialog.destroyed.connect(closed)
        if owner is not None:
            owner.finished.connect(dialog.close)
        dialog.open()

    def _new_project(self):
        # Older directly injected providers only support the original open dialog.
        if not any(type(p) is sdk.Plugin and p.id == "designer" for p in self.providers):
            self.open_plugins(designer=True)
        else:
            self.files.new()

    def _access_state(self):
        self.panels.prune()
        self.files.refresh()

    def permissions(self):
        dialog = _Permissions(self)
        dialog.exec()
        self._access_state()
        dialog.deleteLater()

    def _project_updated(self):
        enabled = self.runtime is not None
        actions = self.actions_by_id
        title = "VVPulse Studio"
        self.unsaved.setVisible(self.files.dirty)
        if enabled:
            data = self.runtime.project
            name = data.name
            self.project_name.display(name)
            title = ("* " if self.files.dirty else "") + name + " · " + title
            self.mode.setText(MODES[self.runtime.mode])
            summary = f"{len(data.nodes)} 设备   ·   {len(data.links)} 连线   ·   {len(data.signals)} 信号"
            self.info.display(f"{summary}      {self.files.status}")
        else:
            self.project_name.display("")
            self.mode.setText("首页")
            self.info.display("准备就绪" if not self.discovery_error else "插件发现异常，请查看插件中心")
        self.setWindowTitle(title)
        can_new = self.access.permits("new") and self.files.allowed("edit")
        can_open_plugins = self.access.mode != "view"
        self.new_button.setVisible(can_new)
        self.plugins_button.setVisible(can_open_plugins)
        self.start_button.setVisible(can_open_plugins)
        self.edit_button.setVisible(self.files.can_edit)
        self.save_button.setVisible(self.files.can_write)
        self.access_button.caption = f"权限  ·  {self.access.role_title} / {ACCESS[self.access.mode]}"
        self.access_button.sync()
        actions["studio.plugins"].setEnabled(can_open_plugins)
        actions["project.new"].setEnabled(can_new)
        actions["project.import"].setEnabled(self.files.allowed("import"))
        actions["project.edit"].setEnabled(self.files.can_edit)
        actions["project.save"].setEnabled(self.files.can_write)
        actions["project.save_as"].setEnabled(self.files.can_write)
        actions["project.close"].setEnabled(enabled)
        for key in ("zoom_in", "zoom_out", "fit", "focus", "reset_layout", "search"):
            actions["view." + key].setEnabled(enabled)
        paths, recoveries = self.files.recent(), self.files.recovery_count
        actions["project.restore"].setEnabled(bool(recoveries))
        actions["project.clear_recent"].setEnabled(bool(paths))
        self.home.update_recent(paths, recoveries, allowed=self.files.allowed("recent"),
                                remember=self.preferences.remember_recent)
        self.recent_menu.clear()
        self.recent_menu.setEnabled(bool(paths))
        for path in paths:
            text = self.fontMetrics().elidedText(path, Qt.ElideMiddle, 460)
            action = self.recent_menu.addAction(text.replace("&", "&&"))
            action.triggered.connect(lambda checked=False, value=path: self.open_project(value))
        self.recent_menu.addSeparator()
        self.recent_menu.addAction(actions["project.clear_recent"])
        self._layout_changed()

    def open_project(self, path=None):
        return self.files.open(path)

    def set_runtime(self, runtime):
        return self.files.adopt(runtime)

    def _display_runtime(self, runtime, *, same_snapshot=False):
        """Commit a controller-approved change, retaining docks and layout."""
        if not same_snapshot:
            self._calls.replace()
        old = self.content
        previous = self.node_id if self.runtime and runtime and self.runtime.project == runtime.project else None
        if runtime is None:
            self.layouts.activate(False)
            self.runtime = self.node_id = None
            self.content = self.home
            self.pages.setCurrentWidget(self.home)
            self.node_indices = {}
            self.diagram = self.navigation = self.signals = None
            self.selector = self.model = self.signals_view = self.details = None
            for dock in self.layouts.docks:
                if dock.widget():
                    dock.widget().deleteLater()
                    dock.setWidget(None)
        else:
            page = MapPage(runtime, self.actions_by_id)
            navigation = Navigation(runtime)
            signals = Signals(runtime, navigation.model)
            self.runtime, self.node_id = runtime, None
            self.content = page
            self.pages.addWidget(page)
            self.pages.setCurrentWidget(page)
            self.diagram = page.diagram
            self.navigation = navigation
            self.signals = signals
            self.selector = signals.selector
            self.model = signals.model
            self.signals_view = signals.view
            self.details = signals.details
            self.node_indices = {node.id: i for i, node in enumerate(runtime.project.nodes)}
            for dock, pane in zip(self.layouts.docks, (navigation, signals)):
                if dock.widget():
                    dock.widget().deleteLater()
                dock.setWidget(pane)
                pane.show()
            self.diagram.node_clicked.connect(self.select_node)
            self.navigation.selected.connect(self.select_node)
            self.selector.currentIndexChanged.connect(self._choose)
            self._theme_workspace()
            self.layouts.activate(True)
            if runtime.project.nodes:
                self.select_node(previous or runtime.project.nodes[0].id)
        if old is not self.home:
            self.pages.removeWidget(old)
            old.deleteLater()
        if same_snapshot:
            self.panels.publish(reset=True)

    def _choose(self, index):
        if index >= 0 and self.sender() is self.selector:
            self.select_node(self.selector.itemData(index))

    def select_node(self, node_id):
        if self.runtime is None or node_id not in self.node_indices:
            raise ProjectError(f"找不到节点 {node_id!r}")
        if self.node_id == node_id:
            return
        start = perf_counter_ns()
        self.node_id = node_id
        index = self.node_indices[node_id]
        self.diagram.select(node_id)
        self.navigation.navigate(index)
        self.signals.select(index, node_id)
        self.diagnostics.last_node_selection_ns = perf_counter_ns() - start

    def locate_signal(self, document, key):
        """Reveal an exact signal in the same active project, never by its display name."""
        if (not self.runtime or not document or self.files.document is not document
                or not self.files.allowed("import") or self.runtime.project != document.project):
            return False
        signal = next((s for s in document.project.signals if s.id == key), None)
        if signal is None:
            return False
        self.layouts.set_focus(False)
        self.signal_dock.show()
        self.signal_dock.raise_()
        if self.node_id == signal.node:
            self.navigation.navigate(self.node_indices[signal.node])
            self.diagram.ensureVisible(self.diagram.current, 8, 8)
        else:
            self.select_node(signal.node)
        index = self.model.index(self.model.indices[key])
        self.signals_view.setCurrentIndex(index)
        self.signals_view.scrollTo(index, self.signals_view.ScrollHint.PositionAtCenter)
        self.signals_view.setFocus()
        return True

    def apply_samples(self, samples):
        """Apply a batch on the UI thread. No polling, no project reload."""
        start = perf_counter_ns()
        try:
            if self.runtime is None:
                raise ProjectError("请先打开工程")
            changed = self.runtime.apply(samples)
            self.diagram.refresh(changed)
            self.model.refresh(changed)
            if changed:
                self.panels.publish(changed)
        except Exception:
            self.diagnostics.rejected_batches += 1
            raise
        self.diagnostics.batch(perf_counter_ns() - start, len(changed))
        return changed

    def _warning(self, title, error):
        if not isValid(self) or not self._calls.available():
            return
        self.diagnostics.warnings += 1
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.PlainText)
        box.setText(str(error))
        box.exec()
        if isValid(box):
            box.deleteLater()

    @contextmanager
    def _plugin_context(self, provider):
        # Qt runs the most recently installed filter first. Leaving a nested
        # editor restores the parent's F1 scope, including on cancellation.
        app = QApplication.instance()
        context = _PluginHelp(self, provider.id)
        self._plugin_stack.append(provider)
        app.installEventFilter(context)
        try:
            yield
        finally:
            if isValid(app) and isValid(context):
                app.removeEventFilter(context)
            self._plugin_stack.pop()

    def _confirm_capability(self, key):
        caller = self._plugin_stack[-1].id if self._plugin_stack else None
        source = caller.title() if caller in PLUGIN_USES else ("当前插件" if caller else "Studio")
        plugin = key[0].title()
        spec = self.access.capabilities[key]
        owner = QApplication.activeModalWidget()
        if owner is None or not self.isAncestorOf(owner):
            owner = self
        return QMessageBox.question(
            owner, "确认插件功能",
            f"{source} 请求使用 {plugin} 的「{spec.title}」功能。\n{spec.purpose}\n\n"
            f"{plugin} 将以当前系统用户的权限运行。确认信任来源后，{source} 可在本窗口重复使用这项功能。"
            "收紧权限仍会限制后续调用。是否允许？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes

    def plugin_session(self) -> PluginSession:
        """Current modal call lifetime, available inside open and editor calls."""
        return self._calls.current()

    @contextmanager
    def _editor_scope(self, provider, caller):
        with self._calls.guard(provider, caller) as call:
            with self._plugin_context(provider), self._calls.expose(call):
                yield
            if not call.active:
                raise sdk._ExpiredCall("工程或授权已变化，已丢弃编辑结果")

    def request_capability(self, provider_id, feature, version):
        caller = self._plugin_stack[-1] if self._plugin_stack else None
        return self._capabilities.request(
            provider_id, feature, version, confirm=self._confirm_capability,
            editor_context=lambda plugin: self._editor_scope(plugin, caller),
            caller=caller,
        )

    def _open_provider(self, provider):
        if not self.access.permits("plugin", provider):
            self.access.audit("plugin", provider)
            return
        if type(provider) is not sdk.Plugin:
            # Directly injected providers have no SDK wrapper.
            if not self.access.audit("plugin", provider):
                return
        try:
            with self._calls.guard(provider) as call:
                with self._plugin_context(provider), self._calls.expose(call):
                    runtime = provider.open(self)
                if runtime is not None and call.active:
                    self.files.adopt(runtime, edited=type(provider) is sdk.Plugin and provider.id == "designer",
                                     valid=lambda: call.active)
                elif runtime is not None:
                    self.access.audit("plugin", provider)
        except Exception as exc:
            self._warning("插件打开失败", f"{provider.title}\n{exc}")

    def open_plugins(self, *, designer=False):
        if designer and not self.access.audit("new"):
            return
        if self.access.mode == "view":
            self.access.audit("plugin")
            return
        dialog = _Plugins(self, designer=designer)
        result = dialog.exec()
        if not isValid(dialog):
            return
        if not self._calls.available():
            dialog.deleteLater()
            return
        if dialog.providers and dialog.choices.currentRow() >= 0:
            selected = dialog.providers[dialog.choices.currentRow()]
            if result == QDialog.Accepted and dialog.open_panel:
                try:
                    with self._plugin_context(selected):
                        self.panels.open(selected)
                except Exception as exc:
                    self._warning("无法打开插件面板", f"{selected.title}\n{exc}")
            elif result == QDialog.Accepted:
                self._open_provider(selected)
            else:
                self.access.audit("plugin", selected, cancelled=True)
        if isValid(dialog):
            dialog.deleteLater()


def run(path=None, *, installer=None, access="engineering", startup_warning="") -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    from .startup import launch
    return launch(app, MainWindow, path=path, installer=installer, access=access,
                  startup_warning=startup_warning)
