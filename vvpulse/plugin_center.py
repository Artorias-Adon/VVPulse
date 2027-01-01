"""Optional components and explicit provider selection for Studio."""

import json
import sys
from pathlib import Path
from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QListWidget, QMessageBox, QPushButton, QVBoxLayout,
)

from . import sdk
from .brand import icon
from .permissions import ACCESS
from .workspace import label as _label


def _disabled_ids(settings):
    raw = settings.value("plugins/disabled", "[]")
    try:
        items = json.loads(raw) if isinstance(raw, str) and len(raw) <= 65536 else None
    except (ValueError, RecursionError):
        items = None
    if type(items) is list and all(type(item) is str and 0 < len(item) <= 128 for item in items):
        return set(items)
    return set()


def load_disabled(access, settings):
    if settings is not None:
        access.disable_plugins(_disabled_ids(settings))


PLUGIN_USES = {
    "teaching": "教学实验与合成数据",
    "designer": "新建与编辑设备连接图",
    "simulation": "电路仿真、闭环实验与实测对照",
    "recordings": "录制回放与信号观察面板",
    "logic": "绘制控制图、单步计算与导出 C99",
    "bridge": "读取本机 VVPhmi 快照",
}

STYLE = """
QWidget#studio, QDialog#plugins { background: #ffffff; }
QWidget#bar {background: #142c47;}
QLabel {color: #183650; font-size: 14px; background: transparent;}
QLabel#wordmark {color: white; font-size: 19px; font-weight: 700;}
QLabel#tag {color: #aec6dd; font-size: 13px;}
QLabel#mode {background: #25445e; color: #8de5d5; border-radius: 5px; padding: 5px 10px;}
QLabel#title {font-size: 24px; font-weight: 700;}
QLabel#heading {font-size: 16px; font-weight: 600;}
QLabel#note {font-size: 13px; color: #577087;}
QLabel#warning {font-size: 13px; color: #805200; background: #fff5dc; padding: 12px; border-radius: 6px;}
QLabel#command {color: #204361; background: #edf3f8; padding: 10px; border-radius: 5px;}
QPushButton {
    color: #244862; background: white; border: 1px solid #cfdae5; border-radius: 6px;
    padding: 7px 13px; font-size: 14px; min-height: 19px;
}
QPushButton:hover, QPushButton:focus { background: #eef6fb; border-color: #729ab3; }
QPushButton#primary {color: white; background: #007f77; border-color: #007f77;}
QPushButton#primary:hover, QPushButton#primary:focus {background: #006b63;}
QPushButton#dark {color: #f4faff; background: #203d59; border-color: #42617c;}
QPushButton#dark:hover, QPushButton#dark:focus {background: #315672;}
QPushButton#small {padding: 4px 6px;}
QFrame#rail {border-left: 1px solid #d9e3ed; background: white;}
QWidget#toolbar {background: white; border-bottom: 1px solid #dce6ee;}
QComboBox, QListWidget {
    font-size: 14px; background: white; color: #183650; border: 1px solid #ccd9e4;
    border-radius: 5px; padding: 6px; selection-background-color: #d7f3ee;
    selection-color: #00675f;
}
QListWidget::item {padding: 5px;}
QComboBox QAbstractItemView {background: white; color: #183650;}
QListView#signals {background: white; border: none;}
"""


def _button(title, callback, style="", symbol=None):
    button = QPushButton(title)
    button.setObjectName(style)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(callback)
    if symbol:
        color = "#ffffff" if style in ("dark", "primary") else "#35506c"
        button.setIcon(icon(symbol, color))
        button.setIconSize(QSize(18, 18))
    return button


def _row(parent=None, margin=0, gap=10):
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(margin, 0, margin, 0)
    layout.setSpacing(gap)
    return layout


def _commands(names):
    commands = _label("\n".join(f"python -m pip install ./plugins/{name}" for name in names), "command")
    commands.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return commands


class PluginsDialog(QDialog):
    def __init__(self, parent, *, designer=False):
        super().__init__(parent)
        self.open_panel = False
        self.access = parent.access
        self.providers = [p for p in parent.permitted_plugins() if not designer or p.id == "designer"]
        manage = not designer and self.access.permits("plugin_settings")
        if manage:
            self.providers.extend(p for p in parent.discovered_providers
                                  if p.id in self.access.disabled_plugins)
        can_install = self.access.permits("install")
        self.setWindowTitle("VVPulse 插件中心")
        self.setObjectName("plugins")
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(510)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        heading = _row()
        heading.addWidget(_label("新建工程" if designer else "插件中心", "title"))
        heading.addStretch()
        heading.addWidget(_label(ACCESS[self.access.mode], "note"))
        layout.addLayout(heading)
        if parent.discovery_error:
            warning = _label(parent.discovery_error, "warning")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        if self.providers:
            self.choices = QListWidget(self)
            self.labels = []
            for provider in self.providers:
                use = PLUGIN_USES.get(provider.id)
                title = provider.title if provider.title.casefold() == provider.id.casefold() else (
                    f"{provider.title}  /  {provider.id}")
                self.labels.append(f"{use}    ·    {title}" if use else title)
                self.choices.addItem(self.labels[-1])
            self.choices.setCurrentRow(0)
            self.choices.ensurePolished()
            rows = min(6, len(self.providers))
            self.choices.setFixedHeight(min(218, rows * max(30, self.choices.sizeHintForRow(0)) + 16))
            layout.addWidget(self.choices)
            self.source = _label("", "note")
            self.source.setWordWrap(True)
            self.source.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            layout.addWidget(self.source)
            warning = _label("插件将以当前用户权限运行。请确认你信任该插件的来源。"
                             + ("普通打开可能替换当前工程和读数。面板使用当前工程，需插件支持。"
                                if parent.runtime else ""), "warning")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        else:
            empty = "请先安装 Designer 工程设计器" if designer else "暂无可用插件"
            layout.addWidget(_label(empty if can_install else "当前权限下没有可用插件", "heading"))
        frozen = getattr(sys, "frozen", False)
        self.installer = parent.installer if frozen and can_install else None
        if not can_install:
            hint = "本次会话不允许安装插件。仅列出符合当前权限的插件。"
        elif self.installer:
            hint = "可添加与安装程序同一次构建的离线插件。移除插件请重新运行安装程序。"
        elif frozen:
            hint = "关闭 VVPulse，重新运行安装程序，在自定义安装中增减插件。"
        else:
            hint = "在源码根目录使用 Studio 的 Python 环境，按需安装并重启。"
        if not self.providers or (frozen and not designer) or not can_install:
            note = _label(hint, "note")
            note.setWordWrap(True)
            layout.addWidget(note)
        if can_install and not frozen and not self.providers:
            layout.addWidget(_commands(("designer",) if designer else PLUGIN_USES))
        actions = _row()
        if self.installer:
            actions.addWidget(_button("添加离线插件…", self.add_component))
        elif can_install and not frozen and self.providers and not designer:
            actions.addWidget(_button("安装说明", self.install_help))
        self.help_button = _button("插件帮助" if self.providers else "帮助", self.context_help)
        self.help_button.setAutoDefault(False)
        self.help_button.setShortcut(QKeySequence("F1"))
        self.help_button.setToolTip("查看所选插件的离线帮助 · F1")
        actions.addWidget(self.help_button)
        self.toggle = None
        self.panel_button = None
        if self.providers and manage:
            self.toggle = _button("停用", self.toggle_selected)
            self.toggle.setAutoDefault(False)
            actions.addWidget(self.toggle)
        actions.addStretch()
        actions.addWidget(_button("关闭", self.reject))
        layout.addLayout(actions)
        if self.providers:
            launch = _row()
            launch.addStretch()
            if parent.runtime and not designer:
                self.panel_button = _button("信任并打开面板", self.accept_panel)
                self.panel_button.setAutoDefault(False)
                launch.addWidget(self.panel_button)
            self.launch = _button("信任并打开", self.accept, "primary")
            launch.addWidget(self.launch)
            layout.addLayout(launch)
            self.choices.currentRowChanged.connect(self.refresh_choices)
            self.refresh_choices()

    def refresh_choices(self):
        index = self.choices.currentRow()
        for row, provider in enumerate(self.providers):
            disabled = not self.access.plugin_enabled(provider.id)
            self.choices.item(row).setText(("已停用  ·  " if disabled else "") + self.labels[row])
        selected = self.providers[index] if index >= 0 else None
        meta = selected.metadata() if type(selected) is sdk.Plugin else {}
        if meta.get("entry"):
            def brief(value):
                return " ".join(str(value or "未知").split())[:96]

            self.source.setText(f"包  {brief(meta['distribution'])}  ·  {brief(meta['version'])}\n"
                                f"入口  {brief(meta['entry'])}")
        self.source.setVisible(bool(meta.get("entry")))
        allowed = selected is not None and self.access.permits("plugin", selected)
        self.launch.setEnabled(allowed)
        self.help_button.setEnabled(allowed)
        if self.panel_button:
            compatible = (allowed and type(selected) is sdk.Plugin
                          and (selected.id in ("recordings", "teaching") or selected.id not in PLUGIN_USES))
            self.panel_button.setEnabled(compatible)
            self.panel_button.setToolTip("在当前工程中打开面板" if compatible else "所选插件未启用或不提供面板")
        if self.toggle:
            self.toggle.setEnabled(selected is not None and self.access.permits("plugin_settings"))
            self.toggle.setText("停用" if allowed else "启用")

    def accept_panel(self):
        self.open_panel = True
        self.accept()

    def toggle_selected(self):
        index = self.choices.currentRow()
        if index < 0 or self.toggle is None:
            return
        name = self.providers[index].id
        enable = not self.access.plugin_enabled(name)
        if not self.access.set_plugin_enabled(name, enable):
            return
        host = self.parentWidget()
        host.plugin_changed(name)
        self.refresh_choices()
        if host.settings is not None:
            # Preserve unrelated choices made in another window since startup.
            host.settings.sync()
            disabled = _disabled_ids(host.settings)
            if enable:
                disabled.discard(name)
            else:
                disabled.add(name)
            host.settings.setValue("plugins/disabled", json.dumps(sorted(disabled)))
            host.settings.sync()
            if host.settings.status() != QSettings.NoError:
                QMessageBox.warning(self, "插件设置", "修改已在当前窗口生效，无法保存到本机设置。")

    def context_help(self):
        index = self.choices.currentRow() if self.providers else -1
        key = self.providers[index].id if index >= 0 else "studio"
        self.parentWidget().show_help(key, self)

    def install_help(self):
        help_box = QDialog(self)
        help_box.setObjectName("plugins")
        help_box.setWindowTitle("安装可选插件")
        layout = QVBoxLayout(help_box)
        layout.addWidget(_label("仅安装信任的包。使用运行 Studio 的 Python 环境，安装后重启。", "note"))
        layout.addWidget(_label("自己的插件（开发包）", "heading"))
        layout.addWidget(_label("python -m vvpulse plugin new my-meter\n"
                                "python -m pip install -e ./my-meter\n"
                                "python -m vvpulse plugin check my-meter", "command"))
        layout.addWidget(_label("官方组件（在完整源码根目录运行）", "heading"))
        layout.addWidget(_commands(PLUGIN_USES))
        layout.addWidget(_button("关闭", help_box.reject), 0, Qt.AlignRight)
        help_box.exec()
        help_box.deleteLater()

    def confirm_component(self, name):
        if not self.access.permits("install"):
            return self.access.audit("install")
        buttons = QMessageBox.Yes | QMessageBox.No
        confirmed = QMessageBox.question(
            self, "确认添加插件",
            f"{name.title()} 已通过本次构建的文件校验。\n"
            "是否添加到当前安装目录？重启后可在插件中心手动打开。",
            buttons, QMessageBox.No,
        ) == QMessageBox.Yes
        return self.access.audit("install", cancelled=not confirmed)

    def add_component(self):
        if not self.access.permits("install"):
            self.access.audit("install")
            return
        if self.installer is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "添加离线插件", "", "VVPulse 离线插件或合集 (*.vvpplugin *.zip)"
        )
        if not path:
            return
        if not self.access.permits("install"):
            self.access.audit("install")
            return
        try:
            if Path(path).suffix.lower() == ".zip":
                names = self.install_bundle(Path(path))
            else:
                name = self.installer.add(Path(path), self.confirm_component)
                names = (name,) if name else ()
        except (OSError, ValueError) as exc:
            box = QMessageBox(QMessageBox.Warning, "无法添加插件", "", parent=self)
            box.setTextFormat(Qt.PlainText)
            box.setText(str(exc))
            box.exec()
            box.deleteLater()
            return
        if names:
            titles = "、".join(name.title() for name in names)
            QMessageBox.information(self, "插件已添加", f"{titles} 将在重启 VVPulse 后可用。")

    def install_bundle(self, path):
        packages = self.installer.inspect_bundle(path)
        installed = set(self.installer.verified_ids())
        installed.update(p.id for p in self.parentWidget().discovered_providers)
        dialog = QDialog(self)
        dialog.setWindowTitle("选择离线插件")
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label("合集已通过本次构建的校验。勾选后逐个确认，取消将放弃整批添加。", "note"))
        choices = []
        for package in packages:
            exists = package.name in installed
            choice = QCheckBox(f"{package.name.title()}   ·   {PLUGIN_USES[package.name]}"
                               + ("（已安装）" if exists else ""))
            choice.setEnabled(not exists)
            choice.setToolTip(f"SHA-256  {package.fingerprint}")
            layout.addWidget(choice)
            choices.append((choice, package))
        actions = _row()
        actions.addStretch()
        actions.addWidget(_button("取消", dialog.reject))
        confirm = _button("继续", dialog.accept, "primary")
        confirm.setEnabled(False)
        for choice, _ in choices:
            choice.toggled.connect(lambda: confirm.setEnabled(any(c.isChecked() for c, _ in choices)))
        actions.addWidget(confirm)
        layout.addLayout(actions)
        try:
            if not dialog.exec():
                return ()
            selected = [p for c, p in choices if c.isEnabled() and c.isChecked()]
            return self.installer.add_selected(
                selected, lambda p: self.confirm_component(p.name),
                allowed=lambda: self.access.permits("install"))
        finally:
            dialog.deleteLater()
