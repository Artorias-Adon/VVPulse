"""Local review pages. Values and times shown here never feed the cursor."""
from html import escape

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSignalBlocker, QPointF, QSortFilterProxyModel, Qt, QTimer, QEvent
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSizePolicy, QTableView, QVBoxLayout, QWidget,
)

from shiboken6 import isValid

from .analysis import peaks
from .jobs import run_job


def note(text):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


def show_text(parent, title, content):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(520, 300)
    text = QPlainTextEdit(readOnly=True)
    text.setPlainText(content)
    QVBoxLayout(dialog).addWidget(text)
    dialog.exec()
    dialog.deleteLater()


def map_signals(parent, a, b):
    """No inferred binding, even if signal IDs or display names coincide."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("跨工程映射")
    dialog.resize(540, 350)
    column = QVBoxLayout(dialog)
    column.addWidget(note(f"B  {b.path.name} → A  {a.path.name}"))
    column.addWidget(note("逐个选择 B 的目标。仅列出单位已声明且完全相同的 A 信号。"))
    sources = {s.id: s for s in b.recording.project.signals if s.id in b.by_signal}
    selector = QComboBox()
    target = QComboBox()
    for box in (selector, target):
        box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        column.addWidget(box)
    for key, signal in sources.items():
        selector.addItem(f"B  {key} · {signal.name} · {signal.unit}", key)
    hint = note("")
    column.addWidget(hint)
    confirmed = QCheckBox("已确认两份 CSV 各自的工程归属和相同时间基准")
    column.addWidget(confirmed)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    column.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    pairs = {}

    def validate():
        complete = len(pairs) == len(sources)
        unique = len(set(pairs.values())) == len(pairs)
        hint.setText(f"已选 {len(pairs)} / {len(sources)}" +
                     (" · 目标不可重复" if not unique else ""))
        buttons.button(QDialogButtonBox.Ok).setEnabled(complete and unique and confirmed.isChecked())

    def choose():
        key = selector.currentData()
        if target.currentData() is None:
            pairs.pop(key, None)
        else:
            pairs[key] = target.currentData()
        validate()

    def options():
        key = selector.currentData()
        unit = sources[key].unit
        target.clear()
        target.addItem("请选择对应的 A 信号")
        for s in a.recording.project.signals:
            if unit.strip() and s.unit == unit:
                target.addItem(f"A  {s.id} · {s.name} · {s.unit}", s.id)
        target.setCurrentIndex(target.findData(pairs[key]) if key in pairs else 0)
        validate()

    target.activated.connect(choose)
    selector.currentIndexChanged.connect(options)
    confirmed.toggled.connect(validate)
    options()
    try:
        return tuple(pairs.items()) if dialog.exec() else None
    finally:
        dialog.deleteLater()


class Rows(QAbstractTableModel):
    def __init__(self, headers, rows):
        super().__init__()
        self.headers, self.rows = headers, rows

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and index.row() < len(self.rows) and role in (Qt.DisplayRole, Qt.ToolTipRole):
            text = self.rows[index.row()][index.column()]
            return text if role == Qt.DisplayRole else escape(text)

    def headerData(self, section, orientation, role):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section]


class _ReportProxy(QSortFilterProxyModel):
    """Mask Qt's cached mappings until the outer model reset can detach."""
    retired = False

    def rowCount(self, parent=QModelIndex()):
        return 0 if self.retired else super().rowCount(parent)

    def data(self, index, role=Qt.DisplayRole):
        if not self.retired:
            return super().data(index, role)


class Report(QWidget):
    def __init__(self, headers):
        super().__init__()
        self.headers = headers
        self.retired = False
        layout = QVBoxLayout(self)
        self.summary = note("")
        layout.addWidget(self.summary)
        self.search = QLineEdit(placeholderText="筛选当前表格")
        self.proxy = _ReportProxy(self)
        # Install one empty source before connecting consumers. Never swap
        # source pointers from inside a proxy reset or a filter change.
        self._store = Rows(headers, ())
        self.proxy.setSourceModel(self._store)
        self._publishing = False
        self.proxy.setFilterKeyColumn(-1)
        self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        layout.addWidget(self.search)
        self.grid = QTableView()
        self.grid.setModel(self.proxy)
        self.grid.setSelectionBehavior(QTableView.SelectRows)
        self.grid.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        self.grid.setAlternatingRowColors(True)
        layout.addWidget(self.grid, 1)
        self.grid.setToolTip("双击或按回车查看完整字段")
        self.grid.activated.connect(self.describe)
        layout.setContentsMargins(8, 2, 8, 3)
        layout.setSpacing(3)
        self.grid.setMinimumHeight(56)
        self.grid.verticalHeader().hide()
        self.summary.setMaximumHeight(44)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def _live(self):
        return not self.retired and isValid(self) and self.window().review_active()

    def retire(self):
        self.retired = True
        # Wipe the payload synchronously, including externally held indices.
        # Let the outer Qt reset finish before detaching the empty source.
        self.proxy.retired = True
        self._store.rows = ()
        if self._publishing or hasattr(self, "model"):
            self.model = None
        self.summary.clear()
        self.summary.setToolTip("")
        with QSignalBlocker(self.search):
            self.search.setText("")
        if not self._publishing:
            self._detach()

    def _detach(self):
        if self.proxy.sourceModel() is not None:
            self.proxy.setSourceModel(None)
        self.proxy.setFilterFixedString("")

    def describe(self, current):
        if current.isValid() and getattr(self, "model", None) is not None and self.window().review_active():
            row = self.proxy.mapToSource(current).row()
            if not self._live() or not 0 <= row < len(self.model.rows):
                return
            show_text(self, "完整字段", "\n".join(
                f"{name}  {value}" for name, value in zip(self.headers, self.model.rows[row])))

    def display(self, title, rows):
        """Every Qt setter may synchronously revoke the current publication."""
        if self._publishing or not self._live():
            return False
        self._publishing = True
        try:
            self.search.clear()
            if not self._live():
                return False
            self.summary.setText(title)
            if not self._live():
                return False
            self.summary.setFixedHeight(self.summary.fontMetrics().height() * (2 if "差异" in title else 1) + 3)
            if not self._live():
                return False
            self.summary.setToolTip(escape(title))
            if not self._live():
                return False
            self._store.beginResetModel()
            try:
                if not self._live():
                    return False
                self._store.headers, self._store.rows = self.headers, rows
                self.model = self._store
            finally:
                self._store.endResetModel()
            if not self._live():
                return False
            for i, header in enumerate(self.headers):
                self.grid.setColumnWidth(i, 185 if "ns" in header else 120)
                if not self._live():
                    return False
            return True
        finally:
            self._publishing = False
            if self.retired and isValid(self):
                self.retire()


class Plot(QWidget):
    def __init__(self, cursor):
        super().__init__()
        self.cursor = cursor
        self._layer = None
        self.points = ()
        self.message = ""
        self.setMinimumHeight(65)

    @property
    def points(self):
        return self._points

    @points.setter
    def points(self, points):
        self._points = points
        self._layer = None

    def paintEvent(self, event):
        dark = self.window().dark
        dpr = self.devicePixelRatioF()
        geometry = (self.width(), self.height(), dpr, dark)
        if self._layer is None or self._geometry != geometry:
            self._layer = QPixmap(self.size() * dpr)
            self._layer.setDevicePixelRatio(dpr)
            self._geometry = geometry
            self._render_points()
        with QPainter(self) as painter:
            painter.drawPixmap(0, 0, self._layer)
            if self.points:
                painter.setPen(QPen(QColor("#dcebf7" if dark else "#163451"), 1))
                times = self.cursor.recording.times
                now = 8 + (times[self.cursor.index] - times[0]) * max(1, self.width()-16) / max(1, times[-1]-times[0])
                painter.drawLine(QPointF(now, 21), QPointF(now, self.height()))

    def _render_points(self):
        with QPainter(self._layer) as painter:
            palette = self.palette()
            dark = self.window().dark
            painter.fillRect(self.rect(), QColor("#19293b" if dark else "#f5f8fb"))
            painter.setPen(QColor("#dcebf7" if dark else "#163451"))
            if not self.points:
                painter.drawText(self.rect(), Qt.AlignCenter, self.message)
                return
            times = self.cursor.recording.times
            width = max(1, self.width() - 16)
            height = self.height() - 36
            start, span = times[0], max(1, times[-1] - times[0])

            def x(ns):
                return 8 + (ns - start) * width / span

            low, high = self.bounds
            # Scale first to avoid overflowing high-low at +/-1e308.
            scale = max(abs(low), abs(high)) or 1
            base, top = low / scale, high / scale

            def y(value):
                ratio = (value / scale - base) / (top - base) if top != base else 0.5
                return self.height() - 9 - height * ratio

            painter.drawText(8, 16, f"最小 {low:g}    最大 {high:g}")
            painter.setPen(QPen(palette.mid().color(), 1, Qt.DashLine))
            painter.drawLine(8, 23, width + 8, 23)
            painter.drawLine(8, self.height() - 8, width + 8, self.height() - 8)
            painter.setPen(QPen(QColor("#65e1cd" if dark else "#007c73"), 3, Qt.SolidLine, Qt.RoundCap))
            painter.drawPoints(QPolygonF([QPointF(x(s.timestamp_ns), y(s.value)) for s in self.points]))


class Wave(QWidget):
    def __init__(self, cursor):
        super().__init__()
        self.cursor = cursor
        self.retired = False
        self.key = None
        self.busy = False
        self.pending = QTimer(self, interval=120, singleShot=True)
        self.pending.timeout.connect(self.calculate)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.pick = QComboBox()
        self.pick.setAccessibleName("波形信号")
        self.pick.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.pick.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for signal in cursor.project.signals:
            self.pick.addItem(f"{signal.id} · {signal.name} · {signal.unit or '无单位'}", signal.id)
        row.addWidget(self.pick, 1)
        self.info = note("")
        self.info.setWordWrap(False)
        row.addWidget(self.info)
        refresh = QPushButton("重算", autoDefault=False)
        refresh.clicked.connect(self.invalidate)
        row.addWidget(refresh)
        layout.addLayout(row)
        self.plot = Plot(cursor)
        layout.addWidget(self.plot, 1)
        self.reading = note("")
        self.reading.setMaximumHeight(42)
        self.reading.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.reading)
        layout.addWidget(note("全段采样点 · 保峰仅用于显示，含所有质量。竖线为当前帧，读数来自回放。"))
        self.pick.currentIndexChanged.connect(self.invalidate)

    def retire(self):
        self.retired = True
        self.pending.stop()
        self.key = None
        self.plot.points = ()
        self.plot.bounds = None
        self.plot.message = ""
        self.reading.clear()
        self.reading.setToolTip("")
        self.info.clear()
        self.pick.clear()

    def request_key(self):
        return self.pick.currentData(), max(1, round((self.plot.width() - 16) * self.devicePixelRatioF()))

    def invalidate(self):
        if self.retired:
            return
        self.key = None
        self.plot.points = ()
        self.plot.message = "正在准备波形…"
        self.info.clear()
        self.update_reading()
        if not self.retired and self.window().review_active():
            self.pending.start()

    def showEvent(self, event):
        super().showEvent(event)
        if self.retired:
            return
        self.update_reading()
        if not self.retired and self.window().review_active():
            self.pending.start()

    def hideEvent(self, event):
        self.pending.stop()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.retired and self.window().review_active():
            self.pending.start()

    def event(self, event):
        if event.type() == QEvent.DevicePixelRatioChange and hasattr(self, "pending") and not self.retired:
            self.pending.start()
        return super().event(event)

    def calculate(self):
        if self.retired:
            return
        key = self.request_key()
        if not self.isVisible() or not self.window().review_active() or self.busy or key == self.key:
            return
        channel = self.cursor.recording.samples.get(key[0], ())
        times = self.cursor.recording.times
        self.busy = True
        try:
            result = run_job(self.window(), "选择显示峰值", lambda check:
                             peaks(channel, times[-1] - times[0], key[1], check))
        finally:
            self.busy = False
        if not isValid(self) or not self.isVisible() or not self.window().review_active():
            return
        if self.request_key() != key:
            self.pending.start()
            return
        if result is None:
            self.pending.stop()
            self.key = key
            self.plot.points = ()
            self.info.clear()
            if self.retired or not self.window().review_active():
                return
            self.plot.message = "已取消，可点击重算"
            self.plot.update()
            return
        self.key = key
        width, selected = result
        self.plot.points = [channel[i] for i in selected] if selected else ()
        if self.plot.points:
            values = [s.value for s in self.plot.points]
            self.plot.bounds = min(values), max(values)
            self.info.setText(f"{len(selected)} / {len(channel)} 点  ·  桶宽 {width} ns")
        else:
            self.plot.message = "含布尔样本，请查看数据表" if selected is None else "未采样"
        if not self.retired and self.window().review_active():
            self.plot.update()

    def update_reading(self):
        if self.retired:
            return
        sample = self.cursor.latest(self.pick.currentData())
        text = "未采样"
        if sample is not None:
            held = sample.timestamp_ns != self.cursor.recording.times[self.cursor.index]
            text = f"{'保持' if held else '采样'}  {sample.value}   ·   {sample.timestamp_ns} ns   ·   {sample.quality}"
        self.reading.setText(text)
        if not self.retired and self.window().review_active():
            self.reading.setToolTip(escape(text))
        if not self.retired and self.window().review_active():
            self.plot.update()
