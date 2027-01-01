"""Graphical editor for offline sampled-data controllers and legacy graph preview."""

from copy import deepcopy
from html import escape
import json
from pathlib import Path
from weakref import ref

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QSizePolicy,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from shiboken6 import isValid
from vvpulse.sdk import PluginError

from . import runtime_at
from .compiler import (
    DISCRETE, MAX_FILE_BYTES, MAX_SLOTS, SCHEMA, UNITS, _id, _number, compile_graph,
    export_c99, parse_json, read_json,
)
from .diagram import Diagram, OPS, expression
from .preview import Preview


_STYLE = """
QDialog#logicEditor, QDialog#logicForm, QDialog#logicDiagnostics, QWidget#panel,
QWidget#graphPanel {background: white;}
QFrame#header {background: #142e49;}
QLabel, QCheckBox {font-size: 13px; color: #294762; background: transparent;}
QLabel#title {font-size: 17px; color: white; font-weight: 600;}
QLabel#heading {font-size: 15px; font-weight: 600;}
QLabel#hint {color: #55708a;}
QLabel#error {color: #a13c15;}
QLabel#time {font-weight: 600; color: #00766d;}
QPushButton {background: white; color: #244662; border: 1px solid #cad9e4;
    border-radius: 5px; padding: 5px 9px; min-height: 19px; font-size: 13px;}
QPushButton:focus, QPushButton:hover {background: #eff7fb; border-color: #648faa;}
QPushButton#dark {color: white; background: #22425f; border-color: #476582;}
QPushButton#dark:hover, QPushButton#dark:focus {background: #315677;}
QPushButton#dark:disabled {color: #8da8be; background: #193752; border-color: #32526b;}
QPushButton#action {background: #007f76; color: white; border-color: #007f76;}
QPushButton#action:hover, QPushButton#action:focus {background: #006c62;}
QPushButton#remove:enabled {color: #a54835;}
QPushButton:disabled {color: #91a6b6; background: #eff4f7; border-color: #e6edf3;}
QWidget#graphPanel QPushButton {padding-left: 5px; padding-right: 5px;}
QComboBox, QLineEdit, QTableView {
    font-size: 13px; background: white; color: #183650; border: 1px solid #ccd9e4;
    padding: 5px; border-radius: 5px; selection-background-color: #d7f3ee;
    selection-color: #00675f;}
QComboBox QAbstractItemView {background: white; color: #183650;}
QTableView {padding: 0; alternate-background-color: #f6f9fb;}
QTableWidget QLineEdit {padding: 0;}
QTabWidget::pane {background: white; border: 1px solid #cad9e4;}
QTabBar::tab {background: #eef4f8; color: #294762; padding: 7px 16px;}
QTabBar::tab:selected {background: #00766d; color: white;}
QHeaderView::section {color: #4a677f; background: #eef4f8; border: none; padding: 6px 4px;}
QSplitter::handle {background: #e1eaf1;}
"""

_NIGHT = """
QDialog#logicEditor, QDialog#logicForm, QDialog#logicDiagnostics, QWidget#panel,
QTabWidget::pane, QWidget#graphPanel {background: #162637;}
QLabel, QCheckBox {color: #e4eef8;}
QLabel#hint {color: #b5c9db;}
QLabel#error, QPushButton#remove:enabled {color: #ffac8a;}
QLabel#time {color: #69e1d0;}
QPushButton, QTabBar::tab {background: #233d54; color: #eef6fc; border-color: #486782;}
QPushButton:focus, QPushButton:hover {background: #315677; border-color: #72d8ca;}
QPushButton:disabled {background: #1b2d3e; color: #8ea6ba; border-color: #2b4056;}
QComboBox, QComboBox QAbstractItemView, QLineEdit, QTableView, QPlainTextEdit {
    color: #e2edf6; background: #101e2c; border-color: #405973;
    selection-background-color: #174e50; selection-color: #c9fff6;}
QTableView {alternate-background-color: #1a2d40;}
QHeaderView::section {background: #253e55; color: #bfd9ee;}
QSplitter::handle {background: #405973;}
"""


def _label(text="", style=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setObjectName(style)
    label.setText(text)
    return label


def _button(text, action, style="", key=None):
    button = QPushButton(text)
    button.setObjectName(style)
    button.setAutoDefault(False)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(lambda: action())
    if key:
        shortcut = QKeySequence(key)
        button.setShortcut(shortcut)
        button.setToolTip(shortcut.toString(QKeySequence.NativeText))
    return button


def _row(parent=None, margin=0):
    row = QHBoxLayout(parent)
    row.setContentsMargins(margin, 0, margin, 0)
    row.setSpacing(7)
    return row


def _table(headers, name):
    table = QTableWidget(0, len(headers))
    table.setAccessibleName(name)
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(29)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setMinimumHeight(76)
    return table


def _cell(text, editable=False):
    cell = QTableWidgetItem(text)
    if not editable:
        cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
        cell.setToolTip(escape(text))
    return cell


def _numeric(text, label):
    try:
        return _number(parse_json(text))
    except ValueError as exc:
        raise ValueError(f"{label}需要有限数字，例如 0.25 或 1e-3") from exc


def _unit_picker(unit):
    combo = QComboBox()
    for key in UNITS:
        combo.addItem("1  ·  无量纲" if key == "1" else key, key)
    combo.setCurrentIndex(combo.findData(unit))
    return combo


def _entries(graph):
    return [*({"op": "input", "id": name} for name in graph["inputs"]), *graph["nodes"]]


class NodeForm(QDialog):
    """Apply an edit only on confirmation. Input and node IDs share one namespace."""

    def __init__(self, parent, graph, node, *, creating=False):
        super().__init__(parent)
        self.setWindowTitle(("添加" if creating else "编辑") + ("输入" if node["op"] == "input" else "节点"))
        self.setObjectName("logicForm")
        self.resize(394, 220)
        self.graph = graph
        self.original = None if creating else node["id"]
        entries = _entries(graph)
        names = [entry["id"] for entry in entries]
        self.names = set(names)
        op = node["op"]
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 17, 18, 17)
        outer.setSpacing(12)
        self.form = form = QFormLayout()
        form.setSpacing(9)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        outer.addLayout(form)
        self.identifier = QLineEdit(node.get("id", ""))
        self.identifier.setPlaceholderText("唯一 ID，最多 128 个字符")
        form.addRow("标识符", self.identifier)
        self.op = QComboBox()
        for key, title in OPS.items():
            if (key == "input") == (op == "input"):
                self.op.addItem(f"{title}  ·  {key}", key)
        self.op.setCurrentIndex(self.op.findData(op))
        form.addRow("类型", self.op)
        self.unit = _unit_picker(graph["input_units"].get(self.original, "V"))
        form.addRow("输入单位", self.unit)
        self.args = []
        for i in range(2):
            combo = QComboBox()
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            combo.addItems(names)
            if i < len(node.get("args", ())):
                combo.setCurrentText(node["args"][i])
            elif len(names) > i:
                combo.setCurrentIndex(i)
            self.args.append(combo)
            form.addRow("左操作数" if i == 0 else "右操作数", combo)
        self.numbers = {}
        for field, label, default in [("value", "数值", 0), ("initial", "初值", 0),
                                      ("min", "下限", 0), ("max", "上限", 1)]:
            edit = QLineEdit(str(node.get(field, default)))
            self.numbers[field] = edit
            form.addRow(label, edit)
        self.output = QCheckBox("设为输出")
        self.output.setChecked(self.original in graph["outputs"])
        form.addRow("", self.output)
        self.output_unit = _unit_picker(graph["output_units"].get(self.original, "V"))
        form.addRow("输出单位", self.output_unit)
        self.hint = _label("", "hint")
        self.hint.setWordWrap(True)
        outer.addWidget(self.hint)
        self.error = _label("", "error")
        self.error.setWordWrap(True)
        self.error.hide()
        outer.addWidget(self.error)
        actions = _row()
        actions.addStretch()
        actions.addWidget(_button("取消", self.reject))
        ok = _button("确定", self.accept, "action")
        ok.setDefault(True)
        actions.addWidget(ok)
        outer.addLayout(actions)
        self.op.currentIndexChanged.connect(self._update)
        self.output.toggled.connect(self._update)
        self._update()
        self.identifier.setFocus()
        self.identifier.selectAll()

    def _update(self):
        op = self.op.currentData()
        binary = op in ("add", "sub", "mul", "div")
        self.form.setRowVisible(self.unit, op == "input")
        self.form.setRowVisible(self.args[0], binary or op in ("clamp", "delay"))
        self.form.labelForField(self.args[0]).setText("左操作数" if binary else "来源节点")
        self.form.setRowVisible(self.args[1], binary)
        for field, edit in self.numbers.items():
            self.form.setRowVisible(edit, field in {"const": ("value",), "delay": ("initial",),
                                                    "clamp": ("min", "max")}.get(op, ()))
        self.form.setRowVisible(self.output_unit, op != "input" and self.output.isChecked())
        self.hint.setText({
            "delay": "第一拍输出初值，此后输出来源节点在上一拍的值。",
            "input": "输入值在主窗口填写。直通输出沿用输入单位。",
            "clamp": "将来源节点的值限制在下限和上限之间。",
        }.get(op, "端口单位由你指定。无量纲量选择 1。"))

    def accept(self):
        try:
            key = _id(self.identifier.text())
            if key != self.original and key in self.names:
                raise ValueError("ID 已存在，请换一个名称")
            op = self.op.currentData()
            result = {"id": key, "op": op}
            if op not in ("const", "input"):
                count = 1 if op in ("delay", "clamp") else 2
                args = [combo.currentText() for combo in self.args[:count]]
                if not all(args):
                    raise ValueError("请先添加输入或常量，再选择操作数")
                if op != "delay" and self.original in args:
                    raise ValueError("只有延时节点可以直接引用自己")
                result["args"] = [key if arg == self.original else arg for arg in args]
            for field, edit in self.numbers.items():
                if self.form.isRowVisible(edit):
                    result[field] = _numeric(edit.text(), self.form.labelForField(edit).text())
            if op == "clamp" and result["min"] > result["max"]:
                raise ValueError("下限不能大于上限")
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.node = result
        super().accept()

    def discard(self):
        self.graph = self.node = self.original = None
        self.names.clear()
        self.identifier.clear()
        self.error.clear()
        for edit in self.numbers.values():
            edit.clear()
        for combo in self.args:
            combo.clear()
        self.reject()


class _Scope:
    """One UI call. QObject destruction must be able to stop work without Qt."""

    def __init__(self, grant):
        self.grant = grant
        self.generation = grant.generation if grant is not None else None
        self.job = self.unsubscribe = None
        self.closed = False

    def authorized(self):
        return self.grant is None or (
            self.grant.active and self.grant.generation is self.generation)

    def close(self):
        if self.closed:
            return
        self.closed = True
        job, self.job = self.job, None
        if job is not None:
            job.close()
        unsubscribe, self.unsubscribe = self.unsubscribe, None
        if unsubscribe is not None:
            unsubscribe()


def _capture_session(parent):
    # The caller can be a nested Simulation dialog. Never search other windows
    # or borrow a grant from an earlier call to this editor.
    while parent is not None:
        capture = getattr(parent, "plugin_session", None)
        if callable(capture):
            grant = capture()
            if grant is None or not grant.active:
                raise PluginError("逻辑编辑会话不可用")
            return grant
        parent = parent.parentWidget()
    return None


def run_editor(parent, graph=None, *, embedded=False):
    grant = _capture_session(parent)
    dialog = LogicEditor(parent, graph, embedded=embedded, grant=grant)
    try:
        if dialog.exec() and isValid(dialog) and dialog.scope.authorized():
            return dialog.applied_graph if embedded else dialog.runtime
        return None
    finally:
        # exec can throw or exit because an ancestor has already been deleted.
        if isValid(dialog):
            dialog.deleteLater()


class LogicEditor(QDialog):
    """Author /2 on a private copy. Run /1 only through its existing Preview."""

    def __init__(self, parent=None, graph=None, *, embedded=False, grant=None):
        super().__init__(parent)
        scope = self.scope = _Scope(grant)
        editor = ref(self)

        def destroyed():
            scope.close()
            window = editor()
            if window is not None:
                # Only drop Python references. QWidget children are tearing down.
                window._drop_state()
                window.diagnostics = None

        self.destroyed.connect(destroyed)
        self.setObjectName("logicEditor")
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        self.setWindowTitle("VVPulse · 逻辑计算图")
        self.diagnostics = None
        self.dark = self.palette().color(QPalette.Window).lightness() < 128
        self.setMinimumSize(620, 400)
        screen = self.screen().availableGeometry()
        self.resize(min(1190, screen.width() - 50), min(745, screen.height() - 75))
        self.runtime = None
        self.embedded = embedded
        self.applied_graph = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName("header")
        header.setFixedHeight(56)
        head = _row(header, 14)
        head.addWidget(_label("逻辑计算图", "title"))
        head.addStretch()
        self.undo_button = _button("撤销", lambda: self._restore(False), "dark", QKeySequence.Undo)
        self.redo_button = _button("重做", lambda: self._restore(True), "dark", QKeySequence.Redo)
        head.addWidget(self.undo_button)
        head.addWidget(self.redo_button)
        head.addSpacing(9)
        head.addWidget(_button("新建", self.new, "dark", QKeySequence.New))
        head.addWidget(_button("打开…", self.open_file, "dark", QKeySequence.Open))
        head.addWidget(_button("另存为…", self.save, "dark", QKeySequence.SaveAs))
        head.addWidget(_button("导出 C99…", self.export, "dark"))
        self.scheme = _button("", lambda: self.set_dark(not self.dark), "dark")
        head.addWidget(self.scheme)
        outer.addWidget(header)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.addWidget(self._workspace())
        split.addWidget(self._readings())
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([840, 320])
        outer.addWidget(split, 1)
        controls = _row()
        controls.setContentsMargins(12, 7, 12, 10)
        self.message = _label("", "hint")
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        controls.addWidget(self.message, 1)
        self.inspect_button = _button("离线诊断…", self.inspect, key="Ctrl+D")
        controls.addWidget(self.inspect_button)
        controls.addWidget(_button("复位", self.reset))
        single = _button("单步", self.step, "action")
        single.setToolTip("计算一拍  Ctrl+Enter")
        controls.addWidget(single)
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.step)
        self.submit = _button("应用到实验" if embedded else "在工作台查看", self.publish)
        controls.addWidget(self.submit)
        controls.addWidget(_button("关闭", self.reject))
        if parent is not None and grant is None:
            warning = _label("宿主不支持实时撤权和工程切换通知，请先关闭此窗口再切换工程。", "error")
            warning.setContentsMargins(12, 0, 12, 0)
            outer.addWidget(warning)
        outer.addLayout(controls)
        if graph is not None and compile_graph(graph).schema != DISCRETE:
            raise ValueError("编辑器需要 vvpulse.logic/2 离散控制图")
        self._replace(graph)
        self.set_dark(self.dark)
        if grant is not None:
            def invalidate():
                window = editor()
                if window is not None and isValid(window):
                    window._invalidate()

            try:
                scope.unsubscribe = grant.on_invalidated(invalidate)
            except Exception:
                self.deleteLater()
                raise

    def _live(self):
        if self.scope.closed:
            return False
        if not self.scope.authorized():
            self._invalidate()
            return False
        return True

    def _drop_state(self):
        self.runtime = self.applied_graph = self.session = self.program = None
        self.ticks, self.snapshot = 0, {}
        self.graph = {}
        self._saved = {}
        self._undo, self._redo = [], []
        self.dirty = False
        self.entries, self.indices, self.selected = {}, {}, None

    def _invalidate(self):
        if self.scope.closed:
            return
        self.scope.close()
        self._close_diagnostics()
        self.setEnabled(False)
        self._drop_state()
        self.diagram.load(dict(inputs=[], nodes=[], input_units={}, output_units={}), None)
        self.inputs.setRowCount(0)
        self.results.setRowCount(0)
        for widget in (self.name, self.period, self.detail, self.clock, self.message):
            widget.clear()
            widget.setToolTip("")
        # Cancel nested event loops, including a dirty confirmation. Do not
        # open a second confirmation while the Studio is expiring this call.
        for dialog in self.findChildren(QDialog, options=Qt.FindDirectChildrenOnly):
            if isinstance(dialog, (NodeForm, Preview)):
                dialog.discard()
            elif isinstance(dialog, (QMessageBox, QFileDialog)):
                dialog.reject()
        super().done(QDialog.Rejected)

    def set_dark(self, dark):
        if self.scope.closed:
            return
        self.dark = dark
        self.scheme.setText("浅色" if dark else "深色")
        self.setStyleSheet(_STYLE + (_NIGHT if dark else ""))
        self.diagram.set_dark(dark)
        for key in self.graph["outputs"]:
            for col in range(3):
                self.results.item(self.indices[key], col).setForeground(self._output_color())

    def _output_color(self):
        return QColor("#69e1d0" if self.dark else "#00786e")

    def inspect(self):
        from .diagnostics import Diagnostics
        from .inspection import inspect_graph

        if not self._live():
            return
        if self.diagnostics is not None:
            self.diagnostics.raise_()
            return
        self._finish_input()
        try:
            info = inspect_graph(self._candidate())
        except ValueError as exc:
            self._status(f"结构检查失败，{exc}", True)
            return
        dialog = Diagnostics(self, info, self._pending())
        if not self._live():
            dialog.deleteLater()
            return
        self.diagnostics = dialog
        self.scope.job = dialog.job
        dialog.finished.connect(self._diagnostics_finished)
        dialog.destroyed.connect(self._diagnostics_destroyed)
        dialog.open()

    def _diagnostics_destroyed(self):
        self.diagnostics = None
        self.scope.job = None

    def _diagnostics_finished(self):
        dialog, self.diagnostics = self.diagnostics, None
        self.scope.job = None
        dialog.finished.disconnect(self._diagnostics_finished)
        dialog.destroyed.disconnect(self._diagnostics_destroyed)
        dialog.deleteLater()

    def _close_diagnostics(self):
        if self.diagnostics is not None and isValid(self.diagnostics):
            self.diagnostics.reject()

    def deleteLater(self):
        # Stop as soon as deletion is requested, before DeferredDelete and
        # before Qt starts tearing down the editor's many child objects.
        self.scope.close()
        self._close_diagnostics()
        self.runtime = self.applied_graph = None
        super().deleteLater()

    def done(self, result):
        if not self._live():
            return
        self.scope.close()
        self._close_diagnostics()
        super().done(result)

    def _workspace(self):
        panel = QWidget()
        panel.setObjectName("graphPanel")
        panel.setAttribute(Qt.WA_StyledBackground)
        panel.setMinimumWidth(360)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        form = _row()
        form.setContentsMargins(11, 11, 11, 0)
        self.name = QLineEdit()
        self.name.setPlaceholderText("控制图名称（可选）")
        self.name.setAccessibleName("控制图名称")
        self.period = QLineEdit()
        self.period.setAccessibleName("采样周期，单位为纳秒")
        self.period.setMaximumWidth(186)
        self.period.setMinimumWidth(173)
        for field in (self.name, self.period):
            field.textChanged.connect(self._changed)
        form.addWidget(self.name, 1)
        form.addWidget(_label("采样周期"))
        form.addWidget(self.period)
        form.addWidget(_label("ns"))
        layout.addLayout(form)
        tools = _row(margin=6)
        tools.setSpacing(3)
        tools.addWidget(_button("＋ 输入", lambda: self.edit(op="input")))
        tools.addWidget(_button("＋ 节点", lambda: self.edit(op="const")))
        self.edit_button = _button("编辑", self.edit, key="F2")
        self.remove_button = _button("删除", self.remove, "remove")
        tools.addWidget(self.edit_button)
        tools.addWidget(self.remove_button)
        tools.addStretch()
        self.diagram = Diagram()
        for symbol, title, factor in (("−", "缩小", 1 / 1.25), ("＋", "放大", 1.25)):
            zoom = _button(symbol, lambda f=factor: self.diagram.zoom(f))
            zoom.setAccessibleName(title)
            zoom.setToolTip(title)
            zoom.setFixedWidth(30)
            zoom.setStyleSheet("padding: 3px; min-height: 23px;")
            tools.addWidget(zoom)
        tools.addWidget(_button("适应画面", self.diagram.fit))
        layout.addLayout(tools)
        self.diagram.selected.connect(self.select)
        self.diagram.edit_requested.connect(self.edit)
        self.diagram.add_requested.connect(lambda: self.edit(op="const" if self.entries else "input"))
        layout.addWidget(self.diagram, 1)
        self.detail = _label("", "hint")
        self.detail.setContentsMargins(12, 0, 12, 6)
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.detail)
        return panel

    def _readings(self):
        panel = QWidget()
        panel.setObjectName("panel")
        panel.setMinimumWidth(230)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(11, 11, 11, 8)
        layout.setSpacing(8)
        top = _row()
        top.addWidget(_label("下一拍输入", "heading"))
        top.addStretch()
        top.addWidget(_button("导入输入…", self.load_inputs))
        layout.addLayout(top)
        self.inputs = _table(["输入", "数值", "单位"], "下一拍输入")
        self.inputs.setMinimumHeight(98)
        self.inputs.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self.inputs.setColumnWidth(2, 52)
        self.inputs.setEditTriggers(QAbstractItemView.AllEditTriggers)
        layout.addWidget(self.inputs, 1)
        stats = _row()
        stats.addWidget(_label("本拍结果", "heading"))
        stats.addStretch()
        self.clock = _label("", "time")
        self.clock.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.clock.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        stats.addWidget(self.clock, 2)
        layout.addLayout(stats)
        self.results = _table(["名称", "类型", "数值"], "本拍节点值")
        self.results.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.results.setColumnWidth(1, 60)
        self.results.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.results.currentCellChanged.connect(self._row_selected)
        self.results.cellDoubleClicked.connect(lambda *_: self.edit())
        layout.addWidget(self.results, 3)
        layout.addWidget(_label("绿色为输出项   ·   虚线表示跨拍反馈", "hint"))
        return panel

    def _status(self, text, error=False):
        self.message.setObjectName("error" if error else "hint")
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setText(text)
        self.message.setToolTip(escape(text))

    def _confirm(self):
        if not self._live():
            return False
        confirmed = not self.dirty or QMessageBox.question(
            self, "尚未保存", "控制图有未保存的改动。要放弃这些改动并继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes
        return self._live() and confirmed

    def reject(self):
        if self._confirm():
            super().reject()

    def _replace(self, graph):
        self.graph = deepcopy(graph) if graph is not None else {
            "schema": DISCRETE, "sample_ns": 1_000_000, "inputs": [], "nodes": [],
            "outputs": [], "input_units": {}, "output_units": {},
        }
        for edit, text in ((self.name, self.graph.get("name", "")),
                           (self.period, str(self.graph["sample_ns"]))):
            edit.blockSignals(True)
            edit.setText(text)
            edit.blockSignals(False)
        self._undo = []
        self._redo = []
        self.undo_button.setEnabled(False)
        self.redo_button.setEnabled(False)
        self._saved = deepcopy(self.graph)
        self.dirty = False
        self._refresh({}, next(iter(self.graph["outputs"]), None))
        self._status("输入数值后点「单步」，双击节点可编辑" if graph else "先添加输入，或打开已有计算图")

    def _refresh(self, pending, active):
        self.entries = {item["id"]: item for item in _entries(self.graph)}
        outputs = self.graph["output_units"]
        keys = self.graph["outputs"] + [key for key in self.entries if key not in outputs]
        self.indices = {key: index for index, key in enumerate(keys)}
        self.selected = active if active in self.entries else next(iter(self.entries), None)
        self.diagram.load(self.graph, self.selected)
        self.inputs.setRowCount(len(self.graph["inputs"]))
        for index, key in enumerate(self.graph["inputs"]):
            self.inputs.setItem(index, 0, _cell(key))
            self.inputs.setItem(index, 1, _cell(pending.get(key, "0"), True))
            self.inputs.setItem(index, 2, _cell(self.graph["input_units"][key]))
        self.results.blockSignals(True)
        self.results.setRowCount(len(self.entries))
        for key, index in self.indices.items():
            output = key in self.graph["output_units"]
            for col, text in enumerate((key, "输出" if output else OPS[self.entries[key]["op"]], "—")):
                item = _cell(text)
                if output:
                    item.setForeground(self._output_color())
                self.results.setItem(index, col, item)
        self.results.blockSignals(False)
        self.select(self.selected)
        self.program = None
        self.session = None
        self.reset()

    def select(self, key):
        self.selected = key
        self.edit_button.setEnabled(key is not None)
        self.remove_button.setEnabled(key is not None)
        if key is None:
            detail = "双击空白处添加   ·   滚轮缩放   ·   拖动画布平移"
        else:
            row = self.indices[key]
            if self.results.currentRow() != row:
                self.results.setCurrentCell(row, 0)
            self.diagram.select(key)
            node = self.entries[key]
            detail = f"{key}   ·   {OPS[node['op']]}   ·   {expression(node)}"
            if key in self.graph["output_units"]:
                unit = self.graph["output_units"][key]
                detail += "   ·   无量纲输出" if unit == "1" else f"   ·   输出单位 {unit}"
        self.detail.setText(detail)
        self.detail.setToolTip(escape(detail))

    def _row_selected(self, row, *_):
        if row >= 0:
            self.select(self.results.item(row, 0).text())

    def _pending(self):
        return {key: self.inputs.item(i, 1).text() for i, key in enumerate(self.graph["inputs"])}

    def _changed(self):
        if not self._live():
            return
        self._close_diagnostics()
        self.dirty = (
            self.name.text() != self._saved.get("name", "")
            or self.period.text() != str(self._saved["sample_ns"])
            or any(self.graph[k] != self._saved[k]
                   for k in ("inputs", "nodes", "outputs", "input_units", "output_units"))
        )
        self.program = None
        self.session = None
        if self.ticks:
            self.reset()
        if not self.graph["outputs"]:
            self._status("双击节点勾选「设为输出」")
        else:
            self._status("单步或保存时会重新校验控制图")

    def _snapshot_edit(self):
        # History contains only authored structure and the pending test inputs.
        # Completed samples and delay state are never restored by undo.
        return deepcopy(self.graph), self._pending(), self.selected

    def _remember(self):
        self._undo.append(self._snapshot_edit())
        limit = min(50, 20_000 // max(len(self.entries), 1))
        del self._undo[:-limit]
        self._redo.clear()
        self.undo_button.setEnabled(True)
        self.redo_button.setEnabled(False)

    def _restore(self, redo):
        if not self._live():
            return
        source, dest = (self._redo, self._undo) if redo else (self._undo, self._redo)
        if not source:
            return
        dest.append(self._snapshot_edit())
        self.graph, pending, active = source.pop()
        self._refresh(pending, active)
        self._changed()
        self.undo_button.setEnabled(bool(self._undo))
        self.redo_button.setEnabled(bool(self._redo))

    def edit(self, key=None, *, op=None):
        if not self._live():
            return
        creating = op is not None
        key = None if creating else key or self.selected
        if creating and len(self.entries) >= MAX_SLOTS:
            self._status(f"输入和节点合计不能超过 {MAX_SLOTS} 项", True)
            return
        if not creating and key is None:
            return
        form = NodeForm(self, self.graph, {"op": op} if creating else self.entries[key], creating=creating)
        try:
            if form.exec() and self._live() and isValid(form):
                self._apply(form)
        finally:
            if isValid(form):
                form.deleteLater()

    def _apply(self, form):
        self._remember()
        pending = self._pending()
        old, node = form.original, form.node
        key = node["id"]
        graph = self.graph
        if node["op"] == "input":
            if old is None:
                graph["inputs"].append(key)
            else:
                graph["inputs"][graph["inputs"].index(old)] = key
                pending[key] = pending.pop(old)
                graph["input_units"].pop(old)
            graph["input_units"][key] = form.unit.currentData()
        elif old is None:
            graph["nodes"].append(node)
        else:
            graph["nodes"][graph["nodes"].index(self.entries[old])] = node
        if old and key != old:
            for item in graph["nodes"]:
                if "args" in item:
                    item["args"] = [key if arg == old else arg for arg in item["args"]]
        outputs = graph["outputs"]
        if old in outputs:
            index = outputs.index(old)
            outputs.pop(index)
            graph["output_units"].pop(old)
        else:
            index = len(outputs)
        if form.output.isChecked():
            outputs.insert(index, key)
            unit = form.unit if node["op"] == "input" else form.output_unit
            graph["output_units"][key] = unit.currentData()
        self._refresh(pending, key)
        self._changed()

    def remove(self):
        if not self._live():
            return
        key = self.selected
        if key is None:
            return
        for node in self.graph["nodes"]:
            if node["id"] != key and key in node.get("args", ()):
                self._status(f"请先修改引用此项的节点 {node['id']!r}", True)
                return
        self._remember()
        pending = self._pending()
        if key in self.graph["inputs"]:
            self.graph["inputs"].remove(key)
            self.graph["input_units"].pop(key)
        else:
            self.graph["nodes"].remove(self.entries[key])
        if key in self.graph["outputs"]:
            self.graph["outputs"].remove(key)
            self.graph["output_units"].pop(key)
        self._refresh(pending, None)
        self._changed()

    def new(self):
        if self._confirm():
            self._replace(None)

    def open_file(self):
        if not self._live():
            return
        path, _ = QFileDialog.getOpenFileName(self, "打开逻辑计算图", "", "计算图 (*.logic.json *.json)")
        if not self._live() or not path:
            return
        try:
            graph = read_json(path)
            program = compile_graph(graph)
        except (ValueError, OSError) as exc:
            self._status(str(exc), True)
            return
        if program.schema == SCHEMA:
            if self.embedded:
                self._status("闭环实验需要 vvpulse.logic/2 控制图。单次算术图请在 Logic 插件中打开", True)
                return
            dialog = Preview(self, program)
            try:
                if dialog.exec() and self._confirm() and isValid(dialog):
                    self.runtime = dialog.runtime
                    self.accept()
            finally:
                if isValid(dialog):
                    dialog.deleteLater()
        elif self._confirm():
            self._replace(graph)
            self.program = program

    def load_inputs(self):
        if not self._live():
            return
        path, _ = QFileDialog.getOpenFileName(self, "导入单拍输入", "", "输入文件 (*.json)")
        if not self._live() or not path:
            return
        try:
            data = read_json(path)
            if not isinstance(data, dict) or set(self.graph["inputs"]) != data.keys():
                raise ValueError("输入文件须为对象，键与输入 ID 完全一致")
            values = [_number(data[key]) for key in self.graph["inputs"]]
        except (ValueError, OSError) as exc:
            self._status(str(exc), True)
            return
        for row, value in enumerate(values):
            self.inputs.item(row, 1).setText(str(value))
        self._status("下一拍输入已更新，点「单步」计算")

    def _candidate(self):
        if not self.graph["inputs"]:
            raise ValueError("请添加至少一个输入")
        if not self.graph["outputs"]:
            raise ValueError("请编辑节点并勾选「设为输出」")
        if not self.graph["nodes"]:
            raise ValueError("请添加至少一个运算或常量节点")
        period = self.period.text().strip()
        if not period.isascii() or not period.isdigit() or len(period) > 19:
            raise ValueError("采样周期须为正整数纳秒")
        candidate = self.graph | {"sample_ns": int(period)}
        if self.name.text():
            candidate["name"] = self.name.text()
        else:
            candidate.pop("name", None)
        return candidate

    def _compile(self):
        if self.program is None:
            candidate = self._candidate()
            self.program = compile_graph(candidate)
            self.graph = candidate
        return self.program

    def save(self):
        self._write(False)

    def export(self):
        self._write(True)

    def _write(self, c99):
        if not self._live():
            return
        try:
            program = self._compile()
            caption = "导出 C99 到新文件" if c99 else "另存为新计算图"
            pattern = "C99 源文件 (*.c)" if c99 else "计算图 (*.logic.json)"
            path, _ = QFileDialog.getSaveFileName(
                self, caption, "", pattern, options=QFileDialog.DontConfirmOverwrite)
            if not self._live() or not path:
                return
            dest = Path(path)
            if not dest.suffix:
                dest = dest.with_suffix(".c" if c99 else ".logic.json")
            if c99:
                export_c99(program, dest)
            else:
                if not dest.name.lower().endswith(".logic.json"):
                    raise ValueError("请选择新的 .logic.json 文件名")
                text = json.dumps(self.graph, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
                if len(text.encode("utf-8")) > MAX_FILE_BYTES:
                    raise ValueError("计算图超过 16 MiB，请减小后再保存")
                with dest.open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(text)
                self._saved = deepcopy(self.graph)
                self.dirty = False
        except FileExistsError:
            self._status("目标已存在，请换一个新文件名", True)
            return
        except (ValueError, OSError) as exc:
            self._status(str(exc), True)
            return
        self._status(f"已保存 {dest.name}")

    def _finish_input(self):
        # A shortcut can fire while the value is still inside the cell editor.
        if self.focusWidget() is not None and self.inputs.isAncestorOf(self.focusWidget()):
            self.inputs.setFocus(Qt.ShortcutFocusReason)

    def step(self):
        if not self._live():
            return
        self._finish_input()
        try:
            program = self._compile()
            if self.session is None:
                self.session = program.new_session()
            values = {key: _numeric(text, f"输入 {key!r} ") for key, text in self._pending().items()}
            self.session.step(values)
        except ValueError as exc:
            self._status(f"第 {self.ticks + 1} 拍未执行，{exc}", True)
            return
        if not self._live():
            return
        self.ticks += 1
        self.snapshot = self.session.snapshot()
        self.diagram.set_values(self.snapshot)
        units = program.output_units
        for key, row in self.indices.items():
            value = self.snapshot[key]
            unit = units.get(key, program.input_units.get(key, ""))
            suffix = " " + unit if unit and unit != "1" else ""
            cell = self.results.item(row, 2)
            cell.setText(f"{value:.8g}{suffix}")
            cell.setToolTip(f"{value}{suffix}")
        self.clock.setText(f"第 {self.ticks} 拍   ·   {self._time()} ns")
        self.clock.setToolTip(self.clock.text())
        self.submit.setEnabled(True)
        self._status("可修改下一拍输入，或复位回到初值")

    def _time(self):
        return (self.ticks - 1) * self.program.sample_ns

    def reset(self):
        if self.scope.closed:
            return
        self._close_diagnostics()
        if self.session is not None:
            self.session.reset()
        self.ticks = 0
        self.snapshot = {}
        self.runtime = None
        self.diagram.set_values({})
        self.submit.setEnabled(self.embedded)
        self.clock.setText("待计算")
        self.clock.setToolTip("")
        for row in self.indices.values():
            cell = self.results.item(row, 2)
            cell.setText("—")
            cell.setToolTip("")
        self._status("已复位，下一拍从初值开始")

    def publish(self):
        if not self._live():
            return
        if self.embedded:
            try:
                self._compile()
            except ValueError as exc:
                self._status(str(exc), True)
                return
            self.applied_graph = deepcopy(self.graph)
            self.accept()
        elif self.ticks and self._confirm():
            self.runtime = runtime_at(self.program, self.snapshot, self._time())
            self.accept()
