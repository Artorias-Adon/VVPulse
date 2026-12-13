"""The VVPulse Studio shell. Projects provide structure, never executable code."""

import sys
from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QListView, QListWidget, QMainWindow, QMessageBox, QPushButton, QSizePolicy,
    QStyledItemDelegate, QVBoxLayout, QWidget,
)

from . import sdk
from .brand import icon, logo
from .core import Project, ProjectError, Runtime
from .diagram import Canvas, Diagram

MODES = {"offline": "离线", "live": "实时", "replay": "回放", "simulation": "仿真"}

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
QListWidget::item {padding: 8px;}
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
    return text, sample.quality, _stamp(sample.timestamp_ns)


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
        for key in changes & self.indices.keys():
            index = self.index(self.indices[key])
            self.dataChanged.emit(index, index)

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
                return escape(f"{signal.name} · {signal.id}\n{value} {signal.unit}\n{quality}  {when}")
            return f"{signal.name}  {value} {signal.unit}  {quality}  {when}"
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
        ink = "#677f93" if sample is None else "#008074" if quality == "good" else "#a75b00"
        draw(quality, width - 90, 7, 90, 13, ink, align=Qt.AlignRight)
        draw(f"{value} {signal.unit}", 2, 39, width - 159, 16, "#163b57", True)
        draw(stamp, width - 155, 39, 155, 12, "#5a7288", align=Qt.AlignRight)
        painter.setPen(QColor("#e5edf4"))
        painter.drawLine(0, 83, width, 83)
        painter.restore()


class _Plugins(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("VVPulse 插件中心")
        self.setObjectName("plugins")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        layout.addWidget(_label("插件中心", "title"))
        if parent.discovery_error:
            warning = _label(parent.discovery_error, "warning")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        if parent.providers:
            self.choices = QListWidget()
            for provider in parent.providers:
                self.choices.addItem(f"{provider.title}    ·    {provider.id}")
            self.choices.setCurrentRow(0)
            self.choices.setMaximumHeight(160)
            layout.addWidget(self.choices)
            warning = _label("插件将以当前用户权限运行。请确认你信任该插件的来源。"
                             "打开新工作台后，当前工程和内存中的采样将被替换。", "warning")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        else:
            layout.addWidget(_label("暂无可用插件", "heading"))
        frozen = getattr(sys, "frozen", False)
        self.installer = parent.installer if frozen else None
        if self.installer:
            hint = "可添加与安装程序同一次构建的离线插件。移除插件请重新运行安装程序。"
        elif frozen:
            hint = "关闭 VVPulse，重新运行安装程序，在自定义安装中增减插件。"
        else:
            hint = "在源码根目录使用 Studio 的 Python 环境，按需安装并重启。"
        note = _label(hint, "note")
        note.setWordWrap(True)
        layout.addWidget(note)
        if not frozen:
            commands = _label("\n".join(f"python -m pip install ./plugins/{name}"
                                        for name in ("teaching", "simulation", "recordings", "logic")),
                              "command")
            commands.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            layout.addWidget(commands)
        actions = _row()
        if self.installer:
            actions.addWidget(_button("添加离线插件…", self.add_component))
        actions.addStretch()
        actions.addWidget(_button("关闭", self.reject))
        if parent.providers:
            actions.addWidget(_button("信任并打开", self.accept, "primary"))
        layout.addLayout(actions)

    def confirm_component(self, name):
        buttons = QMessageBox.Yes | QMessageBox.No
        return QMessageBox.question(
            self, "确认添加插件",
            f"{name.title()} 已通过本次构建的文件校验。\n"
            "是否添加到当前安装目录？重启后可在插件中心手动打开。",
            buttons, QMessageBox.No,
        ) == QMessageBox.Yes

    def add_component(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "添加离线插件", "", "VVPulse 离线插件 (*.vvpplugin)"
        )
        if not path:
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


class MainWindow(QMainWindow):
    def __init__(self, runtime=None, providers=None, *, installer=None):
        super().__init__()
        self.installer = installer
        self.setObjectName("studio")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("VVPulse Studio")
        self.setWindowIcon(QIcon(logo(96)))
        self.resize(1200, 760)
        self.setMinimumSize(830, 500)
        self.discovery_error = ""
        try:
            self.providers = tuple(sdk.discover() if providers is None else providers)
        except sdk.PluginError as exc:
            self.providers = ()
            self.discovery_error = str(exc)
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
        self.project_name = _label("", "tag")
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
        row.addWidget(_button("插件中心", self.open_plugins, "dark", "plugins"))
        return bar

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
        buttons.addWidget(_button("从插件开始", self.open_plugins, "", "plugins"))
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addStretch()
        return canvas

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
        self.project_name.setText(runtime.project.name)
        self.project_name.setToolTip(escape(runtime.project.name))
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

    def open_plugins(self):
        dialog = _Plugins(self)
        if dialog.exec() == QDialog.Accepted and self.providers:
            provider = self.providers[dialog.choices.currentRow()]
            try:
                runtime = provider.open(self)
                if runtime is not None:
                    self.set_runtime(runtime)
            except Exception as exc:
                self._warning("插件打开失败", f"{provider.title}\n{exc}")
        dialog.deleteLater()


def run(path=None, *, installer=None) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow(installer=installer)
    window.show()
    if path:
        window.open_project(path)
    return app.exec()
