"""Modal, offline Simulation analysis. The worker never touches Qt or Studio."""

from bisect import bisect_left, bisect_right
from concurrent.futures import CancelledError, ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QTableView,
    QVBoxLayout, QWidget,
)

from .analysis import FIELDS, FLAGS, ROLES, Request, Source, analyze


def line(text="", hint=""):
    field = QLineEdit()
    field.setMaxLength(2**31 - 1)
    field.setText(text)
    field.setPlaceholderText(hint)
    field.setMinimumWidth(85)
    return field


class Evidence(QAbstractTableModel):
    headers = ("原行 0 起", "原始 ns", "数值", "标记", "质量", "CSV 行", "时间原文 / s",
               "数值原文", "来源与求解参数", "校正 ns")

    def __init__(self, result, channel):
        super().__init__()
        self.result = result
        self.channel = channel
        self.rows = result.series[channel].rows

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else (10 if self.result.task == "S01" else 9)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role != Qt.DisplayRole:
            return None
        i = index.row()
        r = self.rows[i]
        if index.column() == 9:
            return str(self.result.metrics.corrected_ns[i])
        return (str(i), str(r.ns), repr(r.value), self.result.status(self.channel, i),
                r.quality if r.quality is not None else "未知", str(r.line or "—"),
                r.raw_time or "—", r.raw_value or "—", r.origin or "未标注")[index.column()]


class EvidenceTable(QTableView):
    """Keep one whole sample visible. Let the enclosing page absorb overflow."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        page.verticalScrollBar().rangeChanged.connect(self._reveal_end)

    def _reveal_end(self):
        bar = self.verticalScrollBar()
        if self.hasFocus() or (bar.maximum() and bar.value() == bar.maximum()):
            self.reveal_table()

    def reveal_table(self):
        # The table is the last widget. Include its horizontal scrollbar and
        # the page's bottom margin, even if Qt only exposes the cursor rect.
        outer = self.page.verticalScrollBar()
        outer.setValue(outer.maximum())

    def resizeEvent(self, event):
        bars = self.horizontalScrollBar(), self.verticalScrollBar()
        pinned = [bar for bar in bars if bar.maximum() and bar.value() == bar.maximum()]
        super().resizeEvent(event)
        for bar in pinned:
            bar.setValue(bar.maximum())

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.reveal_table()

    def keyPressEvent(self, event):
        super().keyPressEvent(event)
        if event.key() == Qt.Key_End and event.modifiers() & Qt.ControlModifier:
            self.scrollTo(self.currentIndex())
            self.reveal_table()

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        header = self.horizontalHeader().sizeHint().height()
        bar = self.horizontalScrollBar().sizeHint().height()
        row = max(self.verticalHeader().defaultSectionSize(), self.verticalHeader().minimumSectionSize())
        size.setHeight(max(size.height(), 2 * self.frameWidth() + header + row + bar + 1))
        return size

    def currentChanged(self, current, previous):
        # Measure only the selected sample, never scan a large model for widths.
        if current.isValid() and current.row() != previous.row():
            for col in (1, 2, 6, 7, 8, 9):
                cell = current.siblingAtColumn(col)
                if cell.isValid():
                    width = self.sizeHintForIndex(cell).width() + 1
                    if width > self.columnWidth(col):
                        self.setColumnWidth(col, width)
        super().currentChanged(current, previous)


class RowPlot(QWidget):
    """A bounded raw row window, even for reversed or duplicate timestamps."""
    picked = Signal(int)
    span = 128

    def __init__(self):
        super().__init__()
        # Leave room for the table without scrolling the sample caption away.
        self.setMinimumHeight(80)
        self.rows = ()
        self.current = 0
        self.setAccessibleName("原行散点图，使用下方表格逐行定位")

    def locate(self, index):
        self.current = index.row() if index.isValid() else 0
        self.update()

    def window(self):
        start = self.current // self.span * self.span
        return start, self.rows[start:start + self.span]

    def mousePressEvent(self, event):
        start, rows = self.window()
        if rows and event.button() == Qt.LeftButton:
            x = (event.position().x() - 12) / max(1, self.width() - 24)
            self.picked.emit(start + round(max(0., min(1., x)) * (len(rows) - 1)))

    def paintEvent(self, event):
        start, rows = self.window()
        if not rows:
            return
        palette = self.palette()
        values = [Fraction(r.value) for r in rows]
        low, high = min(values), max(values)
        with QPainter(self) as p:
            p.fillRect(self.rect(), palette.base())
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(palette.text().color())
            p.drawText(10, 18, f"原行 {start}–{start+len(rows)-1}    选中 {self.current}"
                       f"    时间 {self.rows[self.current].ns} ns    值 {self.rows[self.current].value!r}")
            for i, v in enumerate(values):
                x = 12 + (self.width()-24) * i / max(1, len(rows)-1)
                f = float((v-low)/(high-low)) if high != low else .5
                y = self.height()-10 - (self.height()-42)*f
                selected = start+i == self.current
                p.setBrush(palette.highlight() if selected else palette.text())
                radius = 5 if selected else 2
                p.drawEllipse(QPointF(x, y), radius, radius)


class AnalysisDialog(QDialog):
    def __init__(self, parent=None, trace=None, path=None):
        super().__init__(parent)
        self.setWindowTitle("仿真与测量 · 数据核查")
        self.resize(790, 520)
        self._preferred = self.size()
        self._fitted = None
        self._screen_connections = []
        self._refit = QTimer(self)
        self._refit.setSingleShot(True)
        self._refit.timeout.connect(self._fit_screen)
        self.trace = trace
        self.paths = [path, path, None]
        self.result = self.job = self.model = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="simulation-analysis")
        self.stop = Event()
        self.closed = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(self.dispose)
        if isinstance(parent, QDialog):
            parent.finished.connect(self.revoke)
        pool = self.pool
        self.shutdown = lambda: pool.shutdown(wait=False, cancel_futures=True)
        self.destroyed.connect(self.shutdown)
        layout = QVBoxLayout(self)
        self.task = QComboBox()
        self.task.addItems(["S01　时钟与量程预检", "S02　独立验证误差", "S03　步长误差对照"])
        self.task.setAccessibleName("分析任务")
        self.task.setCurrentIndex(1 if trace else 0)
        self.task.setEnabled(trace is None)
        layout.addWidget(self.task)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        panel = QWidget()
        self.form = QFormLayout(panel)
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        scroll.setWidget(panel)
        self.tabs.addTab(scroll, "数据与参数")
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.tabs.addTab(self.report, "指标报告")
        page = QWidget()
        raw = QVBoxLayout(page)
        self.channel = QComboBox()
        self.channel.setAccessibleName("查看来源")
        self.channel.setMinimumContentsLength(10)
        self.channel.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.channel.currentIndexChanged.connect(self.show_series)
        navigation = QHBoxLayout()
        navigation.addWidget(self.channel, 1)
        self.flag = QComboBox()
        self.flag.addItems(FLAGS)
        self.flag.setAccessibleName("异常类型")
        navigation.addWidget(self.flag)
        self.jump = QPushButton()
        self.jump.setAutoDefault(False)
        self.jump.clicked.connect(self.locate_event)
        navigation.addWidget(self.jump)
        raw.addLayout(navigation)
        self.plot = RowPlot()
        raw.addWidget(self.plot, 1)
        raw_scroll = QScrollArea()
        self.table = EvidenceTable(raw_scroll)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        self.table.setVerticalScrollMode(QTableView.ScrollPerPixel)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setDefaultSectionSize(132)
        self.plot.picked.connect(self.table.selectRow)
        raw.addWidget(self.table, 2)
        raw_scroll.setWidgetResizable(True)
        raw_scroll.setWidget(page)
        self.tabs.addTab(raw_scroll, "原行图表")
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.form.addRow(self.hint)
        self.inputs = []
        for i in range(3):
            group = QHBoxLayout()
            role = QLabel()
            browse = QPushButton("选 CSV…")
            browse.setProperty("sourceIndex", i)
            browse.clicked.connect(self.choose_source)
            name = line(path.name if path else "", "未选择")
            name.setReadOnly(True)
            key = line("", "完整数值列 ID")
            quality = line("", "质量列 ID（可选）")
            for w in ((name, key) if trace else (browse, name, key, quality)):
                group.addWidget(w)
            if trace:
                quality.setParent(panel)
                quality.hide()
            key.setReadOnly(trace is not None)
            self.form.addRow(role, group)
            self.inputs.append((role, name, key, quality))
        self.unit, self.clock = line("V"), line("", "例如 同一触发沿为 0 s")
        if trace:
            self.unit.setReadOnly(True)
            self.clock.setText("同一 RC 预览时间轴")
        self.form.addRow("共同单位", self.unit)
        self.form.addRow("共同时间基准", self.clock)
        self.params = []
        for _ in range(4):
            label, field = QLabel(), line()
            self.form.addRow(label, field)
            self.params.append((label, field))
        self.confirm = QCheckBox("已核对来源、物理量、单位、时基、方向和各列角色")
        self.form.addRow(self.confirm)
        actions = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions.addStretch()
        self.run = QPushButton("开始核查")
        self.run.clicked.connect(self.start)
        self.cancel = QPushButton("取消计算")
        self.cancel.clicked.connect(self.abort)
        self.cancel.setEnabled(False)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        for button in (self.run, self.cancel, close):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.task.currentIndexChanged.connect(self.configure)
        for field in panel.findChildren(QLineEdit):
            field.textChanged.connect(self.changed)
        self.confirm.toggled.connect(self.clear_result)
        self.configure()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.closed:
            self._watch_screen(self.screen())
            self._fit_screen()

    def _disconnect_screen(self):
        for connection in self._screen_connections:
            self.disconnect(connection)
        self._screen_connections.clear()

    def _watch_screen(self, screen):
        self._disconnect_screen()
        if self.closed:
            return
        self._screen_connections.append(self.windowHandle().screenChanged.connect(self._watch_screen))
        if screen is not None:
            for signal in (screen.availableGeometryChanged, screen.geometryChanged,
                           screen.logicalDotsPerInchChanged):
                self._screen_connections.append(signal.connect(self._schedule_fit))
        self._schedule_fit()

    def _schedule_fit(self):
        # Windows can report the new non-client margins after the DPI signal.
        if not self.closed:
            self._refit.start(0)

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.DevicePixelRatioChange and hasattr(self, "_refit"):
            self._schedule_fit()
        return handled

    def _fit_screen(self):
        screen = self.screen()
        if screen is not None and self.isVisible() and not self.closed and not self.isMaximized():
            self._fit_area(screen.availableGeometry())

    def _fit_area(self, area):
        # Qt already reports both rectangles in logical pixels. Preserve manual
        # sizes when moving to a smaller work area and back.
        if self.size() != self._fitted:
            self._preferred = self.size()
        # Leave one layout gap for fractional scaling and delayed frame moves.
        gap = max(0, self.layout().spacing())
        area = area.adjusted(gap, gap, -gap, -gap)
        frame = self.frameGeometry()
        decoration = frame.size() - self.size()
        self.resize(self._preferred.boundedTo(area.size() - decoration))
        self._fitted = self.size()
        frame = self.frameGeometry()
        x = max(area.left(), min(frame.left(), area.right() + 1 - frame.width()))
        y = max(area.top(), min(frame.top(), area.bottom() + 1 - frame.height()))
        if (x, y) != (frame.x(), frame.y()):
            self.move(x, y)

    @property
    def code(self):
        return tuple(ROLES)[self.task.currentIndex()]

    def configure(self):
        code = self.code
        self.hint.setText({
            "S01": "按原行检查 time_s 和数值列。偏移仅作预览，量程含边界。",
            "S02": "实测列 − 参考。填写独立验证闭区间和稳态起点，仅用完全相同的 ns。",
            "S03": "请指定解析参考、粗步和细步三条轨迹。只比较三方共同 ns。"
        }[code])
        defaults = {"S01": ("input_v",), "S02": ("model_v", "measured_v"),
                    "S03": ("measured_v", "model_v", "model_v")}[code]
        for i, (role, name, key, quality) in enumerate(self.inputs):
            visible = i < len(defaults)
            self.form.setRowVisible(role, visible)
            if self.trace is None:
                self.paths[i] = None
                name.clear()
                quality.clear()
            if visible:
                role.setText(ROLES[code][i])
                key.setText(defaults[i])
                key.setAccessibleName(role.text() + "数值列 ID")
                quality.setAccessibleName(role.text() + "质量列 ID")
        for i, (label, field) in enumerate(self.params):
            visible = i < len(FIELDS[code])
            self.form.setRowVisible(label, visible)
            field.clear()
            if visible:
                label.setText(FIELDS[code][i])
                field.setAccessibleName(label.text())
        if self.trace:
            self.params[0][1].setText(str(self.trace.points[0].reading.time_ns))
            self.params[1][1].setText(str(self.trace.points[-1].reading.time_ns))
        if code == "S01":
            self.params[1][1].setText("0")
        self.changed()
        self.tabs.setCurrentIndex(0)

    def choose_source(self):
        self.browse(self.sender().property("sourceIndex"))

    def browse(self, i):
        name, _ = QFileDialog.getOpenFileName(self, "选择本地测量或轨迹", "", "CSV (*.csv)")
        if name and not self.closed:
            self.paths[i] = Path(name)
            self.inputs[i][1].setText(self.paths[i].name)
            self.changed()

    def changed(self):
        self.confirm.setChecked(False)
        self.clear_result()

    def clear_result(self):
        self.abort()
        self.result = None
        self.report.clear()
        self.channel.clear()
        self.table.setModel(None)
        self.model = None
        self.plot.rows = ()
        self.plot.update()
        self.status.clear()
        for i in (1, 2):
            self.tabs.setTabEnabled(i, False)

    def busy(self, active):
        self.run.setEnabled(not active)
        self.cancel.setEnabled(active)
        self.task.setEnabled(not active and self.trace is None)
        self.tabs.widget(0).setEnabled(not active)

    def abort(self):
        if self.job is not None:
            self.stop.set()
            self.destroyed.disconnect(self.stop.set)
            job, self.job = self.job, None
            self.timer.stop()
            job.cancel()
            if self.closed:
                return
            self.busy(False)
            self.status.setText("已取消。")

    def start(self):
        if self.closed or self.job is not None:
            return
        code = self.code
        sources = []
        for i, role in enumerate(ROLES[code]):
            if self.paths[i] is None:
                self.status.setText(f"请选择{role} CSV")
                return
            _, _, key, quality = self.inputs[i]
            sources.append(Source(self.paths[i], key.text(), quality.text()))
        req = Request(code, tuple(sources), tuple(f.text() for _, f in self.params[:len(FIELDS[code])]),
                      self.unit.text(), self.clock.text(), self.confirm.isChecked(), self.trace)
        self.stop = Event()
        self.destroyed.connect(self.stop.set)
        self.job = self.pool.submit(analyze, req, self.stop)
        self.busy(True)
        self.status.setText("正在核查…")
        self.timer.start(30)

    def poll(self):
        if self.closed or self.job is None or not self.job.done():
            return
        token = self.stop
        job, self.job = self.job, None
        self.destroyed.disconnect(self.stop.set)
        self.timer.stop()
        self.busy(False)
        try:
            result = job.result()
        except CancelledError:
            return
        except ValueError as exc:
            self.clear_result()
            self.status.setText(str(exc))
            return
        except Exception:
            self.clear_result()
            self.status.setText("核查失败，请检查数据格式及范围。")
            return
        self.clear_result()
        if token.is_set() or self.stop is not token:
            return
        self.result = result
        self.report.setPlainText(result.report)
        if self.result is not result:
            return
        code_is_audit = result.task == "S01"
        self.flag.setVisible(code_is_audit)
        self.flag.setCurrentIndex(0)
        self.jump.setVisible(result.task != "S03")
        self.jump.setText("下一处异常" if code_is_audit else "定位最早峰值")
        self.jump.setEnabled(code_is_audit or result.metrics.get("peak_time_ns") is not None)
        for role, item in zip(ROLES[result.task], result.series):
            self.channel.addItem(f"{role}　{item.source.key} / {self.unit.text()}")
            if self.result is not result:
                return
        for i in (1, 2):
            self.tabs.setTabEnabled(i, True)
        self.tabs.setCurrentIndex(1)
        if self.result is result:
            self.status.setText("完成。原行图表可逐点核对。")

    def show_series(self, i):
        if self.result is None or i < 0:
            return
        self.model = Evidence(self.result, i)
        self.table.setModel(self.model)
        self.table.updateGeometry()
        self.plot.rows = self.model.rows
        self.plot.current = 0
        self.plot.update()
        self.table.selectionModel().currentRowChanged.connect(self.plot.locate)
        if self.model.rows:
            self.table.selectRow(0)

    def locate_event(self):
        if self.result.task == "S01":
            hits = self.result.metrics[1 + self.flag.currentIndex()]
            if not hits:
                self.status.setText("没有该类异常。")
                return
            index = hits[bisect_right(hits, self.plot.current) % len(hits)]
        else:
            index = bisect_left(self.plot.rows, self.result.metrics["peak_time_ns"], key=lambda r: r.ns)
        self.table.selectRow(index)
        self.table.scrollTo(self.model.index(index, 0), QTableView.PositionAtCenter)
        self.table.reveal_table()
        self.status.setText(f"已定位原行 {index}。")

    def dispose(self):
        if self.closed:
            return
        self.closed = True
        self.stop.set()
        self.timer.stop()
        self._refit.stop()
        self._disconnect_screen()
        self.run.setEnabled(False)
        self.cancel.setEnabled(False)
        self.tabs.setEnabled(False)
        self.task.setEnabled(False)
        self.clear_result()
        self.destroyed.disconnect(self.shutdown)
        self.shutdown()
        self.trace = None
        self.paths.clear()
        for edit in self.findChildren(QLineEdit):
            edit.clear()

    def reject(self):
        # A lifecycle rejection is terminal, unlike cancelling a calculation.
        self.dispose()
        super().reject()

    def revoke(self):
        if not self.closed:
            self.reject()


def open_analysis(parent, trace=None, path=None):
    dialog = AnalysisDialog(parent, trace, path)
    destroyed = Event()
    dialog.destroyed.connect(destroyed.set)
    try:
        dialog.exec()
    finally:
        # A parent can disappear inside the modal event loop.
        if not destroyed.is_set():
            dialog.dispose()
            dialog.deleteLater()
