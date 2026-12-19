"""Settings dialogs are local to a single Studio window and session."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .commands import CommandDialog, KeyboardPage, Keymap, dialog_style
from .preferences import Preferences, project_path


def _choice(entries, current):
    combo = QComboBox()
    for key, text in entries:
        combo.addItem(text, key)
    combo.setCurrentIndex(combo.findData(current))
    return combo


def _note(text):
    label = QLabel(text)
    label.setObjectName("hint")
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class SettingsDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.host)
        self.controller = controller
        self.setWindowTitle("工作台设置")
        self.setStyleSheet(dialog_style(controller.host))
        self.resize(660, 510)
        self.tabs = QTabWidget()
        values = controller.values
        general = self._page("常规")
        self.remember = QCheckBox("记住最近打开的本地工程")
        self.remember.setChecked(values.remember_recent)
        general.addRow(self.remember)
        general.addRow(_note("最多保留 10 条记录。关闭并保存后清空记录，工程和恢复草稿会保留。"))
        self.prepare = QCheckBox("启动时在后台检查内置帮助")
        self.prepare.setChecked(values.prepare_help)
        general.addRow(self.prepare)
        general.addRow(_note("仅读取工作台帮助目录和配图、视频的文件头。启动时不会运行插件。"))
        general.addRow(_note("设置仅保存在此电脑上，工程文件不包含这些选项。"
                              if controller.host.settings is not None else "此窗口的设置仅在本次会话中生效。"))

        startup = self._page("启动")
        self.mode = _choice([("home", "显示工作台首页"), ("last", "打开上次使用的工程"),
                             ("specific", "打开指定的本地工程")], values.mode)
        startup.addRow("启动后", self.mode)
        row = QHBoxLayout()
        self.path = QLineEdit(values.project)
        self.path.setPlaceholderText("选择本地工程或输入完整路径")
        self.browse = QPushButton("浏览…")
        self.browse.setAutoDefault(False)
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.path)
        row.addWidget(self.browse)
        startup.addRow("指定工程", row)
        startup.addRow(_note("明确指定的打开路径优先。非工程模式或检测到恢复草稿时，跳过自动打开。"))
        self.animation = _choice([("first", "仅首次使用"), ("always", "每次启动"),
                                  ("never", "关闭")], values.animation)
        row = QHBoxLayout()
        row.addWidget(self.animation)
        self.preview = QPushButton("预览动画")
        self.preview.setAutoDefault(False)
        self.preview.clicked.connect(self._preview)
        row.addWidget(self.preview)
        startup.addRow("启动动画", row)
        startup.addRow(_note("启用减少动画后跳过播放。播放时可按 Esc 跳过，也可以直接使用工作台。"))

        appearance = self._page("外观")
        self.theme = _choice([("light", "浅色"), ("dark", "深色"), ("system", "跟随系统")], values.theme)
        self.density = _choice([("normal", "标准"), ("compact", "紧凑")], values.density)
        self.reduce = QCheckBox("减少动画")
        self.reduce.setChecked(values.reduce_motion)
        appearance.addRow("工作台主题", self.theme)
        appearance.addRow("界面密度", self.density)
        appearance.addRow(self.reduce)
        appearance.addRow(_note("主题和密度应用于工作台主窗口。插件可以保留自己的外观。"))

        self.keyboard = KeyboardPage(controller.keymap, values.shortcuts)
        self.tabs.addTab(self.keyboard, "键盘")
        self.error = _note("")
        self.error.setObjectName("status")
        self.error.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存设置")
        buttons.button(QDialogButtonBox.Save).setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        self.mode.currentIndexChanged.connect(self._dependents)
        self.remember.toggled.connect(self._dependents)
        self.reduce.toggled.connect(self._dependents)
        self._dependents()

    def _page(self, title):
        page = QWidget()
        layout = QFormLayout(page)
        layout.setContentsMargins(22, 24, 22, 18)
        layout.setSpacing(16)
        layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.tabs.addTab(page, title)
        return layout

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择启动工程", "", "VVPulse 工程 (*.vvp.json *.json)")
        if path:
            self.path.setText(path)

    def _preview(self):
        from .startup import show_intro
        show_intro(self, reduced=self.reduce.isChecked())

    def _dependents(self):
        from .startup import system_reduced_motion

        remember = self.remember.isChecked()
        self.mode.model().item(self.mode.findData("last")).setEnabled(remember)
        if not remember and self.mode.currentData() == "last":
            self.mode.setCurrentIndex(0)
        for field in (self.path, self.browse):
            field.setEnabled(self.mode.currentData() == "specific")
        reduced = self.reduce.isChecked() or system_reduced_motion()
        self.preview.setEnabled(not reduced)
        self.preview.setToolTip("当前使用减少动画" if reduced else "")

    def accept(self):
        mode = self.mode.currentData()
        try:
            project = project_path(self.path.text()) if mode == "specific" else ""
        except ValueError as exc:
            self.tabs.setCurrentIndex(1)
            self.path.setFocus()
            self.error.setText(str(exc))
            self.error.show()
            return
        try:
            self.controller.commit(Preferences(
                remember_recent=self.remember.isChecked(), prepare_help=self.prepare.isChecked(),
                mode=mode, project=project, animation=self.animation.currentData(),
                reduce_motion=self.reduce.isChecked(), theme=self.theme.currentData(),
                density=self.density.currentData(), shortcuts=dict(self.keyboard.overrides),
            ))
        except ValueError as exc:
            self.tabs.setCurrentWidget(self.keyboard)
            self.error.setText(str(exc))
            self.error.show()
            return
        except OSError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        super().accept()


class StudioSettings:
    def __init__(self, host):
        self.host = host
        self.values = Preferences.load(host.settings)
        self.keymap = Keymap(host.actions_by_id)

    @property
    def theme(self):
        return self.values.theme

    @property
    def density(self):
        return self.values.density

    @property
    def reduce_motion(self):
        return self.values.reduce_motion

    @property
    def remember_recent(self):
        return self.values.remember_recent

    def register_actions(self):
        self.keymap.actions = self.host.actions_by_id
        overrides = self.keymap.register(self.values.shortcuts)
        self.values = replace(self.values, shortcuts=overrides)

    def commit(self, values):
        if not self.host.access.active:
            raise OSError("会话已失效，请重新登录。")
        self.keymap.validate(values.shortcuts)
        values.save(self.host.settings)
        self.keymap.apply(values.shortcuts)
        self.values = values
        if not values.remember_recent:
            self.host.files.clear_recent()
        self.host.apply_preferences()

    def show_commands(self):
        dialog = CommandDialog(self.host)
        result = dialog.exec()
        dialog.deleteLater()
        if result and dialog.chosen and self.host.access.active:
            key, action = dialog.chosen
            if (self.host.actions_by_id.get(key) is action
                    and action.isEnabled() and action.isVisible()):
                action.trigger()

    def show_settings(self):
        dialog = SettingsDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def show_accounts(self):
        from .accounts_ui import show_accounts
        if self.host.access.active:
            show_accounts(self.host)
