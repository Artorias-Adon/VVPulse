"""The VVPulse Studio shell. Projects provide structure, never executable code."""

import sys
from contextlib import contextmanager
from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QObject, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QListView, QListWidget, QMainWindow, QMessageBox, QPushButton, QSizePolicy,
    QStyledItemDelegate, QVBoxLayout, QWidget,
)

from . import sdk
from .brand import icon, logo
from .core import Project, ProjectError, Runtime
from .diagram import Canvas, Diagram, SOURCE_TAGS
from .permissions import ACCESS, AccessSession

MODES = {"offline": "离线", "live": "实时", "replay": "回放", "simulation": "仿真"}
PLUGIN_USES = {
    "teaching": "教学实验与合成数据",
    "designer": "新建与编辑设备连接图",
    "simulation": "电路仿真、闭环实验与实测对照",
    "recordings": "查看本地录制数据",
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


def _label(text="", style=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    label.setObjectName(style)
    return label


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


def _stamp(ns):
    # A provider may use elapsed time, so never assume a Unix epoch.
    for scale, unit in ((9, "s"), (6, "ms"), (3, "µs")):
        if ns >= 10 ** scale:
            whole, rest = divmod(ns, 10 ** scale)
            fraction = f".{rest:0{scale}d}".rstrip("0").rstrip(".")
            return f"{whole}{fraction} {unit}"
    return f"{ns} ns"


def _fields(sample):
    if sample is None:
        return "—", "未采样", ""
    value = sample.value
    text = str(value) if isinstance(value, bool) else f"{value:.8g}"
    return text, SOURCE_TAGS.get(sample.quality, sample.quality), _stamp(sample.timestamp_ns)


def _reading(value, unit):
    return value if unit in ("", "1") else f"{value} {unit}"


class SignalList(QAbstractListModel):
    """One row per selected signal. Off-screen nodes require no repaint."""

    def __init__(self, runtime, parent):
        super().__init__(parent)
        self.runtime = runtime
        self.rows = ()
        self.indices = {}

    def select(self, node):
        self.beginResetModel()
        self.rows = self.runtime.signals_for(node)
        self.indices = {s.id: row for row, s in enumerate(self.rows)}
        self.endResetModel()

    def refresh(self, changes):
        visible = changes & self.indices.keys()
        if not visible:
            return
        if len(visible) == len(self.rows):
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))
            return
        rows = iter(sorted(map(self.indices.__getitem__, visible)))
        first = last = next(rows)
        for row in rows:
            if row != last + 1:
                self.dataChanged.emit(self.index(first), self.index(last))
                first = row
            last = row
        self.dataChanged.emit(self.index(first), self.index(last))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        signal = self.rows[index.row()]
        sample = self.runtime.latest(signal.id)
        if role == Qt.UserRole:
            return signal, sample
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            value, quality, when = _fields(sample)
            if role == Qt.ToolTipRole:
                if sample:
                    value, when = str(sample.value), f"{when} ({sample.timestamp_ns} ns)"
                    if sample.quality in SOURCE_TAGS:
                        quality = f"{quality} ({sample.quality})"
                return escape(f"{signal.name} · {signal.id}\n{_reading(value, signal.unit)}\n{quality}  {when}")
            return f"{signal.name}  {_reading(value, signal.unit)}  {quality}  {when}"
        return None


class _SignalDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(230, 84)

    def paint(self, painter, option, index):
        signal, sample = index.data(Qt.UserRole)
        value, quality, stamp = _fields(sample)
        painter.save()
        painter.translate(option.rect.topLeft())
        width = option.rect.width() - 4

        def draw(text, x, y, w, size, color, bold=False, align=Qt.AlignLeft):
            font = QFont(option.font)
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRect(x, y, w, 28), align | Qt.AlignVCenter,
                             QFontMetrics(font).elidedText(text, Qt.ElideRight, w))

        draw(signal.name, 2, 7, width - 96, 14, "#213f5c", True)
        if sample is None:
            ink = "#677f93"
        elif sample.quality in SOURCE_TAGS:
            ink = "#336487"
        else:
            ink = "#008074" if quality == "good" else "#a75b00"
        draw(quality, width - 90, 7, 90, 13, ink, align=Qt.AlignRight)
        draw(_reading(value, signal.unit), 2, 39, width - 159, 16, "#163b57", True)
        draw(stamp, width - 155, 39, 155, 12, "#5a7288", align=Qt.AlignRight)
        painter.setPen(QColor("#e5edf4"))
        painter.drawLine(0, 83, width, 83)
        painter.restore()


def _commands(names):
    commands = _label("\n".join(f"python -m pip install ./plugins/{name}" for name in names), "command")
    commands.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return commands


class _Permissions(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("VVPulse 会话权限")
        self.setObjectName("plugins")
        self.setMinimumWidth(518)
        self.session = parent.access
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        heading = _row()
        heading.addWidget(_label("会话权限", "title"))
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
        row = _row()
        self.choice = QComboBox()
        self.choice.setAccessibleName("会话权限")
        levels = list(ACCESS)
        for mode in levels[levels.index(self.session.mode):]:
            self.choice.addItem(ACCESS[mode], mode)
        self.choice.setEnabled(self.choice.count() > 1)
        row.addWidget(self.choice, 1)
        row.addWidget(_button("关闭", self.reject))
        submit = _button("收紧权限", self.confirm, "primary")
        submit.setEnabled(False)
        self.choice.currentIndexChanged.connect(lambda index: submit.setEnabled(index > 0))
        row.addWidget(submit)
        layout.addLayout(row)

    def confirm(self):
        selected = self.choice.currentData()
        if QMessageBox.question(
            self, "确认收紧权限", f"切换到「{ACCESS[selected]}」？本次会话不能恢复原权限。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes:
            self.session.tighten(selected)
            self.accept()


class _Plugins(QDialog):
    def __init__(self, parent, *, designer=False):
        super().__init__(parent)
        self.access = parent.access
        self.providers = [p for p in parent.permitted_plugins() if not designer or p.id == "designer"]
        can_install = self.access.permits("install")
        self.setWindowTitle("VVPulse 插件中心")
        self.setObjectName("plugins")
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
            for provider in self.providers:
                use = PLUGIN_USES.get(provider.id)
                title = provider.title if provider.title.casefold() == provider.id.casefold() else (
                    f"{provider.title}  /  {provider.id}")
                self.choices.addItem(f"{use}    ·    {title}" if use else title)
            self.choices.setCurrentRow(0)
            self.choices.ensurePolished()
            rows = min(6, len(self.providers))
            self.choices.setFixedHeight(min(218, rows * max(30, self.choices.sizeHintForRow(0)) + 16))
            layout.addWidget(self.choices)
            warning = _label("插件将以当前用户权限运行。请确认你信任该插件的来源。"
                             + ("打开新工作台后，当前工程和内存中的采样将被替换。"
                                if parent.runtime else ""), "warning")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        else:
            empty = "请先安装 Designer 工程设计器" if designer else "暂无可用插件"
            layout.addWidget(_label(empty if can_install else "当前权限下没有可用插件", "heading"))
        frozen = getattr(sys, "frozen", False)
        self.installer = parent.installer if frozen and can_install else None
        if not can_install:
            hint = "本次会话不允许安装插件或编辑工程。仅列出符合当前权限的插件。"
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
        actions.addStretch()
        actions.addWidget(_button("关闭", self.reject))
        if self.providers:
            actions.addWidget(_button("信任并打开", self.accept, "primary"))
        layout.addLayout(actions)

    def context_help(self):
        index = self.choices.currentRow() if self.providers else -1
        key = self.providers[index].id if index >= 0 else "studio"
        self.parentWidget().show_help(key, self)

    def install_help(self):
        help_box = QDialog(self)
        help_box.setObjectName("plugins")
        help_box.setWindowTitle("安装可选插件")
        layout = QVBoxLayout(help_box)
        layout.addWidget(_label("在源码根目录使用 Studio 的 Python 环境，按需安装并重启。", "note"))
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
            self, "添加离线插件", "", "VVPulse 离线插件 (*.vvpplugin)"
        )
        if not path:
            return
        if not self.access.permits("install"):
            self.access.audit("install")
            return
        try:
            name = self.installer.add(Path(path), self.confirm_component)
        except (OSError, ValueError) as exc:
            box = QMessageBox(QMessageBox.Warning, "无法添加插件", "", parent=self)
            box.setTextFormat(Qt.PlainText)
            box.setText(str(exc))
            box.exec()
            box.deleteLater()
            return
        if name:
            QMessageBox.information(self, "插件已添加", f"{name.title()} 将在重启 VVPulse 后可用。")


class _ProjectName(QLabel):
    def resizeEvent(self, event):
        self.setText(self.fontMetrics().elidedText(self.full_name, Qt.ElideRight, self.width()))
        super().resizeEvent(event)

    def display(self, name):
        self.full_name = name
        self.setToolTip(escape(name))
        self.setText(self.fontMetrics().elidedText(name, Qt.ElideRight, self.width()))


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
                 capabilities=None):
        super().__init__()
        self.access = AccessSession(access, capabilities=capabilities)
        self.installer = installer
        self.setObjectName("studio")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("VVPulse Studio")
        self.setWindowIcon(QIcon(logo(96)))
        self.resize(1200, 760)
        self.setMinimumSize(830, 500)
        self.discovery_error = ""
        self.help_dialog = None
        try:
            available = () if access == "view" else tuple(
                sdk.discover() if providers is None else providers)
        except sdk.PluginError as exc:
            available = ()
            self.discovery_error = str(exc)
        self._capabilities = sdk.CapabilitySession(self.access, available)
        self.destroyed.connect(self._capabilities.close)
        self._plugin_stack = []
        self.runtime = None
        self.node_id = None
        body = QWidget()
        self.setCentralWidget(body)
        self.layout_body = QVBoxLayout(body)
        self.layout_body.setSpacing(0)
        self.layout_body.setContentsMargins(0, 0, 0, 0)
        self.layout_body.addWidget(self._header())
        self.content = self._welcome()
        self.layout_body.addWidget(self.content, 1)
        if runtime is not None:
            self.set_runtime(runtime)
        self._access_state()

    def _header(self):
        bar = QWidget()
        bar.setObjectName("bar")
        bar.setFixedHeight(66)
        row = _row(bar, 22)
        mark = _label()
        mark.setPixmap(logo(40, light=True))
        row.addWidget(mark)
        row.addWidget(_label("VVPulse", "wordmark"))
        row.addWidget(_label("STUDIO   2.0", "tag"))
        self.project_name = _ProjectName()
        self.project_name.setObjectName("tag")
        self.project_name.setTextFormat(Qt.PlainText)
        self.project_name.display("")
        self.project_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addSpacing(12)
        row.addWidget(self.project_name, 1)
        self.mode = _label("", "mode")
        self.mode.hide()
        row.addWidget(self.mode, 0, Qt.AlignVCenter)
        self.open_button = _button("打开工程", self.open_project, "dark", "open")
        self.open_button.setShortcut(QKeySequence.Open)
        self.open_button.setToolTip(QKeySequence(QKeySequence.Open).toString(QKeySequence.NativeText))
        row.addWidget(self.open_button)
        self.plugins_button = _button("插件中心", self.open_plugins, "dark", "plugins")
        row.addWidget(self.plugins_button)
        self.access_button = _button("权限", self.permissions, "dark")
        row.addWidget(self.access_button)
        self.help_button = _button("帮助", lambda: self.show_help(), "dark")
        self.help_button.setShortcut(QKeySequence("F1"))
        self.help_button.setToolTip("离线帮助中心 · F1")
        row.addWidget(self.help_button)
        return bar

    @property
    def providers(self):
        return self._capabilities.providers

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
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

    def _welcome(self):
        canvas = Canvas()
        layout = QVBoxLayout(canvas)
        layout.setSpacing(16)
        layout.addStretch()
        mark = _label()
        mark.setPixmap(logo(84))
        layout.addWidget(mark, 0, Qt.AlignCenter)
        layout.addWidget(_label("打开你的工作台", "title"), 0, Qt.AlignCenter)
        layout.addWidget(_label("打开工程查看连接图，点击节点查看对应信号。", "note"), 0, Qt.AlignCenter)
        layout.addSpacing(4)
        buttons = _row()
        buttons.addStretch()
        buttons.addWidget(_button("打开工程", self.open_project, "primary", "open"))
        self.new_button = _button("新建工程", lambda: self.open_plugins(designer=True), "", "plus")
        self.new_button.setShortcut(QKeySequence.New)
        self.new_button.setToolTip("使用 Designer 插件新建空白工程")
        buttons.addWidget(self.new_button)
        self.start_button = _button("从插件开始", self.open_plugins, "", "plugins")
        buttons.addWidget(self.start_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addStretch()
        return canvas

    def _access_state(self):
        self.access_button.setText("权限 · " + ACCESS[self.access.mode])
        self.plugins_button.setVisible(self.access.mode != "view")
        if self.runtime is None:
            self.new_button.setVisible(self.access.permits("new"))
            self.start_button.setVisible(self.access.mode != "view")

    def permissions(self):
        dialog = _Permissions(self)
        dialog.exec()
        self._access_state()
        dialog.deleteLater()

    def _workspace(self, runtime):
        widget = QWidget()
        row = _row(widget, gap=0)
        left = QVBoxLayout()
        left.setSpacing(0)
        row.addLayout(left, 1)
        self.diagram = Diagram(runtime)
        self.diagram.node_clicked.connect(self.select_node)
        bar = QWidget()
        bar.setObjectName("toolbar")
        bar.setFixedHeight(56)
        tools = _row(bar, 16, 6)
        tools.addWidget(_label("连接图", "heading"))
        nodes = runtime.project.nodes
        links = runtime.project.links
        tools.addWidget(_label(f"  {len(nodes)} 节点  ·  {len(links)} 连线", "note"))
        tools.addStretch()
        for symbol, name, action in [
            ("minus", "缩小", lambda: self.diagram.zoom(1 / 1.2)),
            ("plus", "放大", lambda: self.diagram.zoom(1.2)),
            ("fit", "适应画面", self.diagram.fit),
        ]:
            button = _button("" if symbol != "fit" else name, action, "small", symbol)
            button.setToolTip(name)
            button.setAccessibleName(name)
            tools.addWidget(button)
            if symbol == "minus":
                percent = _label("100%", "note")
                percent.setFixedWidth(45)
                percent.setAlignment(Qt.AlignCenter)
                tools.addWidget(percent)
                self.diagram.zoom_changed.connect(lambda zoom: percent.setText(f"{zoom}%"))
        left.addWidget(bar)
        left.addWidget(self.diagram, 1)
        hint = "滚轮缩放    ·    拖动空白处平移    ·    点击节点查看信号" if nodes else "该工程没有节点"
        legend = _label(hint, "note")
        legend.setContentsMargins(16, 9, 10, 9)
        left.addWidget(legend)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(364)
        row.addWidget(rail)
        details = QVBoxLayout(rail)
        details.setContentsMargins(20, 18, 16, 8)
        details.setSpacing(12)
        heading = _row()
        symbol = _label()
        symbol.setPixmap(icon("scope", "#00857a").pixmap(22, 22))
        heading.addWidget(symbol)
        heading.addWidget(_label("节点数据", "heading"))
        heading.addStretch()
        heading.addWidget(_label("质量  /  采样时间", "note"))
        details.addLayout(heading)
        self.selector = QComboBox()
        self.selector.setAccessibleName("选择节点")
        self.selector.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.node_indices = {}
        for index, node in enumerate(nodes):
            self.node_indices[node.id] = index
            self.selector.addItem(node.name, node.id)
        self.selector.currentIndexChanged.connect(
            lambda index: self.select_node(self.selector.itemData(index)) if index >= 0 else None)
        self.selector.setEnabled(bool(nodes))
        details.addWidget(self.selector)
        self.details = _label("无可用节点", "note")
        self.details.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        details.addWidget(self.details)
        self.model = SignalList(runtime, rail)
        self.signals_view = QListView()
        self.signals_view.setObjectName("signals")
        self.signals_view.setModel(self.model)
        self.signals_view.setItemDelegate(_SignalDelegate(self.signals_view))
        self.signals_view.setSelectionMode(QListView.NoSelection)
        self.signals_view.setUniformItemSizes(True)
        self.signals_view.setVerticalScrollMode(QListView.ScrollPerPixel)
        details.addWidget(self.signals_view, 1)
        return widget

    def set_runtime(self, runtime):
        if not isinstance(runtime, Runtime):
            raise ProjectError("工作台需要有效的 Runtime 数据源")
        workspace = self._workspace(runtime)
        old = self.content
        self.layout_body.replaceWidget(old, workspace)
        old.hide()
        old.deleteLater()
        self.content = workspace
        self.runtime = runtime
        self.node_id = None
        self.project_name.display(runtime.project.name)
        self.mode.setText(MODES[runtime.mode])
        self.mode.show()
        self.setWindowTitle(f"{runtime.project.name} · VVPulse Studio")
        if runtime.project.nodes:
            self.select_node(runtime.project.nodes[0].id)

    def select_node(self, node_id):
        if self.runtime is None or node_id not in self.node_indices:
            raise ProjectError(f"找不到节点 {node_id!r}")
        if self.node_id == node_id:
            return
        self.node_id = node_id
        self.selector.setCurrentIndex(self.node_indices[node_id])
        self.diagram.select(node_id)
        self.model.select(node_id)
        self.details.setText(f"{self.model.rowCount()} 个信号   ·   {node_id}")
        self.details.setToolTip(escape(node_id))
        self.signals_view.scrollToTop()

    def apply_samples(self, samples):
        """Apply a batch on the UI thread. No polling, no project reload."""
        if self.runtime is None:
            raise ProjectError("请先打开工程")
        changed = self.runtime.apply(samples)
        self.diagram.refresh(changed)
        self.model.refresh(changed)
        return changed

    def _warning(self, title, error):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.PlainText)
        box.setText(str(error))
        box.exec()

    def open_project(self, path=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "打开工程", "", "VVPulse 工程 (*.vvp.json *.json);;所有文件 (*)")
        if path:
            try:
                self.set_runtime(Runtime(Project.load(path)))
            except (OSError, ProjectError) as exc:
                self._warning("无法打开工程", exc)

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

    def request_capability(self, provider_id, feature, version):
        return self._capabilities.request(
            provider_id, feature, version, confirm=self._confirm_capability,
            editor_context=self._plugin_context,
            caller=self._plugin_stack[-1] if self._plugin_stack else None,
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
            with self._plugin_context(provider):
                runtime = provider.open(self)
            if runtime is not None:
                if self.access.permits("plugin", provider):
                    self.set_runtime(runtime)
                else:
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
        if dialog.providers and dialog.choices.currentRow() >= 0:
            selected = dialog.providers[dialog.choices.currentRow()]
            if result == QDialog.Accepted:
                self._open_provider(selected)
            else:
                self.access.audit("plugin", selected, cancelled=True)
        dialog.deleteLater()


def run(path=None, *, installer=None, access="engineering", startup_warning="") -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow(providers=[] if startup_warning else None, installer=installer, access=access)
    window.show()
    if startup_warning:
        window._warning("离线插件已停用", startup_warning)
    if path:
        window.open_project(path)
    return app.exec()
