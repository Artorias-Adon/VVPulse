"""Editor-owned diagnostic view. Workers never hold a widget, session or project."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from html import escape
from threading import Event
from weakref import ref

from shiboken6 import isValid
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QSizePolicy, QTabWidget, QTableView, QVBoxLayout, QWidget,
)

from .compiler import parse_json
from .diagram import OPS
from .inspection import Inspection, Trace, preview, preview_file


def _text(text="", role=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setObjectName(role)
    label.setText(text)
    label.setWordWrap(True)
    return label


def _action(text, callback):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(callback)
    return button


class _Table(QAbstractTableModel):
    """Format only visible cells. No per-row Qt items, even on a 100k series."""

    def __init__(self, parent):
        super().__init__(parent)
        self.headers, self.count, self.row_at = (), 0, None
        self._resetting = False
        self._revision = None

    def replace(self, headers=(), count=0, row_at=None):
        revision = self._revision = object()
        if self._resetting:
            # Synchronous invalidation during modelAboutToBeReset belongs
            # to the open reset. Drop the old reader before returning.
            self.headers, self.count, self.row_at = headers, count, row_at
            return
        self._resetting = True
        try:
            self.beginResetModel()
            if isValid(self) and self._revision is revision:
                self.headers, self.count, self.row_at = headers, count, row_at
        finally:
            self._resetting = False
            if isValid(self):
                self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.count

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self.headers):
            return self.headers[section]

    def data(self, index, role):
        if (not index.isValid() or index.row() >= self.count or index.column() >= len(self.headers)
                or role not in (Qt.DisplayRole, Qt.ToolTipRole, Qt.FontRole)):
            return None
        fields, attention = self.row_at(index.row())
        if role == Qt.FontRole:
            if attention:
                font = QFont()
                font.setBold(True)
                return font
            return None
        value = str(fields[index.column()])
        return escape(value) if role == Qt.ToolTipRole else value


def _table(name):
    table = QTableView()
    table.setModel(_Table(table))
    table.setAccessibleName(name)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(29)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    table.horizontalHeader().setStretchLastSection(True)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.setWordWrap(False)
    table.setMinimumHeight(65)
    return table


def _populate(table, headers, count, cells, widths):
    table.model().replace(headers, count, cells)
    if not isValid(table) or table.model().row_at is not cells:
        return
    for i, width in enumerate(widths):
        table.setColumnWidth(i, width)


def _dimensions(table, advice):
    def cells(i):
        row = advice[i]
        return (row.key, OPS[row.op], row.dimension if row.dimension is not None else "未核对",
                row.output_unit or "—", row.note), row.conflict
    _populate(table, ("原始 ID", "运算", "指数 (V, A, s)", "输出声明", "依据与提示"),
              len(advice), cells, [109, 65, 104, 74, 209])


def _series(table, trace: Trace):
    headers = ["拍", "相对时间 (ns)"]
    widths = [65, 168]
    if trace.reference:
        headers.append("原始输入")
        widths.append(98)
    headers.append("图 · 旧状态" if trace.updates else "图 · 本拍")
    widths.append(104)
    if trace.updates:
        headers.append("图 · 更新后")
        widths.append(108)
    if trace.reference:
        headers.extend(("参考 · 旧状态", "参考 · 更新后", "对照"))
        widths.extend((119, 119, 76))

    def cells(i):
        row = [i + 1, i * trace.period_ns]
        if trace.reference:
            row.append(trace.inputs[i])
        row.append(trace.values[i])
        if trace.updates:
            row.append(trace.updates[i])
        if trace.reference:
            row.extend((trace.reference[i], trace.reference[i + 1],
                        "差异" if trace.differs(i) else "相同"))
        return row, trace.differs(i)
    _populate(table, headers, len(trace.values), cells, widths)


class _Job:
    """Only one pending request per window. No callbacks into Qt after destruction."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="logic-preview")
        self.cancel = Event()
        self.future = None
        self.closed = False
        self.generation = 0

    def submit(self, work, info, key, data):
        self.generation += 1
        self.cancel = Event()
        self.future = self.pool.submit(work, info, key, data, self.cancel)
        return self.generation

    def stop(self):
        if not self.cancel.is_set():
            self.generation += 1
            self.cancel.set()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.stop()
        self.future = None
        self.pool.shutdown(wait=False, cancel_futures=True)


def _pending(info, key, texts, cancel):
    row = {}
    for name, text in texts.items():
        try:
            row[name] = parse_json(text)
        except ValueError:
            raise ValueError(f"输入 {name!r} 格式错误，请填写有限数字") from None
    return preview(info, key, [row], cancel)


class Diagnostics(QDialog):
    def __init__(self, parent, info: Inspection, pending):
        super().__init__(parent)
        self.setObjectName("logicDiagnostics")
        self.setWindowTitle("离线诊断 · 逻辑计算图")
        self.resize(900, 510)
        self.info, self.pending = info, pending
        self._starting = self._reset_token = None
        job = self.job = _Job()
        window = ref(self)

        def destroyed():
            # The C++ object may already be gone. No Qt calls here.
            job.close()
            dialog = window()
            if dialog is not None:
                dialog.trace = dialog.pending = dialog.info = None

        self.destroyed.connect(destroyed)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.trace = None
        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        advice_page = QWidget()
        self.tabs.addTab(advice_page, "量纲建议")
        layout = QVBoxLayout(advice_page)
        layout.addWidget(_text("仅作量纲代数建议，不验证数值、控制逻辑或安全性，不换算单位。", "heading"))
        count = sum(x.conflict for x in info.advice)
        unknown = sum(x.dimension is None and not x.conflict for x in info.advice)
        self.counts = _text(f"{count} 项需核对  ·  {unknown} 项未推导  ·  端口单位 1 表示无量纲", "hint")
        layout.addWidget(self.counts)
        self.units = _table("量纲检查结果")
        _dimensions(self.units, info.advice)
        layout.addWidget(self.units, 1)
        if count:
            self.units.selectRow(next(i for i, row in enumerate(info.advice) if row.conflict))

        page = QWidget()
        self.tabs.addTab(page, "多拍预览")
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(_text("观察 ID"))
        self.target = QComboBox()
        self.target.setAccessibleName("观察节点的原始 ID")
        self.target.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.target.setMinimumWidth(80)
        self.target.addItems(list(dict.fromkeys(
            [*info.loops, *info.delays, *info.program.outputs, *info.program._names])))
        row.addWidget(self.target, 1)
        self.current = _action("当前输入", self._current)
        self.demo = _action("示例四拍", self._demo)
        self.demo.setToolTip("以 2、2、-5、0 依次驱动唯一输入")
        self.demo.setVisible(len(info.program.inputs) == 1)
        self.load = _action("多拍文件…", self._choose)
        for button in (self.current, self.demo, self.load):
            row.addWidget(button)
        self.tip = _text("", "hint")
        self.tip.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.tip)
        self.series = _table("多拍预览结果")
        layout.addWidget(self.series, 1)
        self.summary = _text("", "time")
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.summary)
        self.status = QLineEdit()
        self.status.setReadOnly(True)
        self.status.setAccessibleName("预览进度与诊断")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        outer.addLayout(buttons)
        self.jump = _action("首个差异", self._jump)
        self.clear = _action("重置预览", self.reset)
        self.stop = _action("取消计算", self.cancel)
        buttons.addStretch()
        for button in (self.jump, self.clear, self.stop, _action("关闭", self.reject)):
            buttons.addWidget(button)
        self.tabs.currentChanged.connect(self._tab)
        self.target.currentIndexChanged.connect(self.reset)
        self._tab(0)
        self.reset()

    def _tab(self, index):
        for button in (self.jump, self.clear, self.stop):
            button.setVisible(index == 1)

    def _live(self):
        return (isValid(self) and not self.job.closed and self.info is not None
                and self.parentWidget() is not None and self.parentWidget()._live())

    def _message(self, text):
        if not self._live():
            return
        self.status.setText(text)
        if not self._live() or self.status.text() != text:
            return
        self.status.setToolTip(escape(text))
        self.status.setCursorPosition(0)

    def _busy(self, active):
        for widget in (self.target, self.current, self.demo, self.load):
            widget.setEnabled(not active)
        self.stop.setEnabled(active)

    def reset(self):
        if not self._live():
            return
        token = self._reset_token = object()
        self.cancel()
        if not self._live() or self._reset_token is not token:
            return
        self.trace = None
        self.series.model().replace()
        if not self._live() or self._reset_token is not token:
            return
        self.summary.clear()
        self.summary.setToolTip("")
        self.jump.setEnabled(False)
        key = self.target.currentText()
        self.target.setToolTip(escape(repr(key)))
        loop = self.info.loops.get(key)
        if loop:
            note = "L02 限幅累加环  ·  图按双精度计算，参考保留原始数值。悬停可查输入和参数。"
            self.tip.setToolTip(escape(
                f"输入 {loop.driver!r}  ·  增益 {loop.gain}  ·  初值 {loop.initial}"
                f"  ·  限幅 [{loop.lower}, {loop.upper}]"))
        elif key in self.info.delays:
            note = "延时先输出旧状态，整拍成功后同步更新。此连线不适用 L02 对照。"
        else:
            note = "仅预览本拍图值。选择带限幅累加反馈的延时节点可查看 L02 对照。"
        self.tip.setText(note)
        if not loop:
            self.tip.setToolTip("")
        self._message("每次从初值重算，当前输入只算一拍。多拍文件须为输入对象数组。")
        self._busy(self.job.future is not None)
        self.stop.setEnabled(False)

    def _current(self):
        self._start("当前输入", _pending, self.pending)

    def _demo(self):
        if not self._live():
            return
        name, = self.info.program.inputs
        self._start("合成示例", preview, [{name: n} for n in (2, 2, -5, 0)])

    def _choose(self):
        if not self._live():
            return
        path, _ = QFileDialog.getOpenFileName(self, "打开离线多拍输入", "", "输入文件 (*.json)")
        if path:
            self._start("多拍文件", preview_file, path)

    def _start(self, source, work, data):
        if not self._live() or self.job.future is not None or self._starting is not None:
            return
        # A button or status notification may synchronously cancel this launch
        # before there is a future. Never submit a superseded request.
        token = self._starting = object()
        self._reset_token = None
        self._source = source
        self._busy(True)
        if not self._live() or self._starting is not token:
            return
        self._message("正在计算…  表中保留上次完成的预览")
        if not self._live() or self._starting is not token:
            return
        self._starting = None
        self.timer.start(25)
        # Do all widget work before the worker starts contending for the GIL.
        try:
            self._ticket = self.job.submit(work, self.info, self.target.currentText(), data)
        except RuntimeError:
            self.timer.stop()
            self._busy(False)
            self._message("无法启动预览，未替换预览。")

    def cancel(self):
        if self._starting is not None:
            self._starting = None
            self._busy(False)
            self._message("已取消，未替换预览")
            return
        if self.job.future is not None and not self.job.cancel.is_set():
            self.job.stop()
            self.timer.start(5)
            self.stop.setEnabled(False)
            self._message("已取消，未替换预览")

    def _poll(self):
        if not self._live():
            return
        future = self.job.future
        if future is None or not future.done():
            return
        ticket = self._ticket
        self.timer.stop()
        self.job.future = None
        self._busy(False)
        if not self._live() or self.job.cancel.is_set() or ticket != self.job.generation:
            return
        try:
            trace = future.result()
        except CancelledError:
            return
        except ValueError as exc:
            self._message(f"未替换预览 · {exc}")
            return
        except OSError:
            self._message("读取失败，请检查文件与权限。未替换预览。")
            return
        except Exception:
            self._message("预览失败，请检查图和输入后重试。未替换预览。")
            return
        self.trace = trace
        _series(self.series, trace)
        if not self._live() or self.trace is not trace:
            return
        self.series.scrollToTop()
        summary = f"{self._source}  ·  {len(trace.values)} 拍"
        if trace.reference:
            summary += f"  ·  {trace.differences} 拍有差异  ·  参考末状态 {trace.reference[-1]}"
        self.summary.setText(summary)
        self.summary.setToolTip(escape(summary))
        self.jump.setEnabled(trace.first_difference is not None)
        self._message("完成。时间从 0 ns 起算，结果仅供离线对照，未推进编辑器单步状态。")

    def _jump(self):
        if self._live() and self.trace and self.trace.first_difference is not None:
            self.series.selectRow(self.trace.first_difference - 1)

    def _dispose(self):
        self._starting = self._reset_token = None
        self.job.close()
        if self.info is None:
            return
        self.timer.stop()
        self.trace = self.pending = self.info = None
        self.setEnabled(False)
        for picker in self.findChildren(QFileDialog):
            picker.reject()
        self.series.model().replace()
        self.units.model().replace()
        self.target.clear()
        self.target.setToolTip("")
        for label in (self.counts, self.tip, self.summary, self.status):
            label.clear()
            label.setToolTip("")

    def deleteLater(self):
        self._dispose()
        super().deleteLater()

    def done(self, result):
        self._dispose()
        super().done(result)
