"""Local circuit analysis and cancellable preview. Only the chosen frame enters Studio."""

from bisect import bisect_left
from collections import OrderedDict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QProgressBar, QTableView, QVBoxLayout, QWidget,
)

from .circuit import Circuit, load_circuit
from .circuit_io import Analysis, analyze, seconds


class ProbeTable(QAbstractTableModel):
    def __init__(self, result: Analysis, key: str):
        super().__init__()
        self.times = result.trace.times_ns
        self.key = key
        self.unit = next(probe.unit for probe in result.circuit.probes if probe.id == key)
        self.headers = ["时刻 / s", "模型"]
        self.columns = [result.trace.values[key]]
        if key in result.record.measured:
            self.headers.extend(("实测", "模型 − 实测"))
            self.columns.extend((result.record.measured[key], result.trace.errors[key]))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.times)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.headers[section] if orientation == Qt.Horizontal else str(section + 1)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            if index.column() == 0:
                return seconds(self.times[index.row()])
            value = self.columns[index.column() - 1][index.row()]
            return f"{value:.9g}" if role == Qt.DisplayRole else str(value)


def visible_indices(times, values, pixels: int):
    """Retain each occupied pixel's endpoints and both extrema, in timestamp order."""
    if len(times) <= 4 * pixels:
        return range(len(times))
    result = []
    first, duration = times[0], times[-1] - times[0]
    start = 0
    for pixel in range(1, pixels + 1):
        # The first time at or beyond the next pixel boundary starts its own bucket.
        next_ns = first + (duration * pixel + pixels - 1) // pixels
        end = len(times) if pixel == pixels else bisect_left(times, next_ns, start)
        if end - start <= 4:
            result.extend(range(start, end))
        else:
            indexes = range(start, end)
            trough = min(indexes, key=values.__getitem__)
            peak = max(indexes, key=values.__getitem__)
            result.extend(sorted({start, trough, peak, end - 1}))
        start = end
    return result


class Plot(QWidget):
    picked = Signal(int)
    model: ProbeTable | None = None
    selected = -1

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CrossCursor)
        self.setToolTip("点击波形定位到最近的原始采样点")
        self.cache = OrderedDict()

    def area(self):
        return QRectF(self.rect()).adjusted(92, 39, -28, -35)

    def curves(self, width):
        # The recording is fixed for the lifetime of this preview. Cache normalized
        # paths so cursor moves and vertical resizing never rescan the recording.
        key = self.model.key, width
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        times, columns = self.model.times, self.model.columns[:2]
        lo = min(map(min, columns))
        hi = max(map(max, columns))
        scale = max(abs(lo), abs(hi)) or 1.0
        span = hi / scale - lo / scale
        paths = []
        for values in columns:
            path = QPainterPath()
            for index in visible_indices(times, values, width):
                x = (times[index] - times[0]) / (times[-1] - times[0])
                y = (hi / scale - values[index] / scale) / span if span else 0.5
                if index == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            paths.append(path)
        self.cache[key] = (lo, hi, paths)
        if len(self.cache) > 8:
            self.cache.popitem(last=False)
        return self.cache[key]

    def mousePressEvent(self, event):
        area = self.area()
        if self.model is None or not area.contains(event.position()):
            return
        times = self.model.times
        fraction = (event.position().x() - area.left()) / area.width()
        ns = times[0] + round(fraction * (times[-1] - times[0]))
        index = min(bisect_left(times, ns), len(times) - 1)
        if index and ns - times[index - 1] < times[index] - ns:
            index -= 1
        self.picked.emit(index)

    def paintEvent(self, event):
        area = self.area()
        if self.model is None or area.isEmpty():
            return
        times = self.model.times
        lo, hi, paths = self.curves(max(1, round(area.width() * self.devicePixelRatioF())))
        duration = times[-1] - times[0]
        colors = (QColor("#50ead0"), QColor("#ffca77"))
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), QColor("#112e45"))
            for tick in range(5):
                fraction = tick / 4
                x = area.left() + fraction * area.width()
                y = area.top() + fraction * area.height()
                p.setPen(QColor("#325168"))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                p.setPen(QColor("#c0d4e2"))
                voltage = (1 - fraction) * hi + fraction * lo
                if lo != hi or tick == 2:
                    p.drawText(QRectF(4, y - 10, 78, 20), Qt.AlignRight | Qt.AlignVCenter,
                               f"{voltage:.5g}")
                p.drawText(QRectF(x - 42, area.bottom() + 6, 84, 22), Qt.AlignCenter,
                           f"{fraction * duration / 1e9:.5g}")
            p.drawText(QPointF(10, area.bottom() + 22), "相对秒")
            p.drawText(QPointF(14, 23), self.model.unit)
            transform = QTransform.fromTranslate(area.left(), area.top())
            transform.scale(area.width(), area.height())
            selected = (times[self.selected] - times[0]) / duration
            x = area.left() + selected * area.width()
            p.setPen(QPen(QColor("#d5e4ee"), 1, Qt.DotLine))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            for i, path in enumerate(paths):
                p.setPen(QPen(colors[i], 1.7, Qt.DashLine if i else Qt.SolidLine))
                p.drawText(95 + i * 100, 23, "━  " + self.model.headers[i + 1])
                p.drawPath(transform.map(path))
            p.setPen(QColor("#e8f3fa"))
            p.drawText(QRectF(295, 4, self.width() - 325, 27), Qt.AlignRight | Qt.AlignVCenter,
                       f"第 {self.selected + 1:,} 点    ·    {seconds(times[self.selected])} s")


class Preview(QDialog):
    def __init__(self, parent, circuit: Circuit, source: Path):
        super().__init__(parent)
        self.setObjectName("circuitPreview")
        self.setStyleSheet("QDialog#circuitPreview { background: white; }")
        self.setWindowTitle("电路响应  ·  " + circuit.name)
        self.resize(820, 590)
        self.source = source
        self.analysis = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(self.stop_work)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("探针"))
        self.probes = QComboBox()
        for probe in circuit.probes:
            target = probe.element if probe.element else f"{probe.p} − {probe.n}"
            self.probes.addItem(f"{probe.id}  ·  {target}  /  {probe.unit}", probe.id)
        self.probes.currentIndexChanged.connect(self.choose_probe)
        row.addWidget(self.probes, 1)
        self.metrics = QLabel()
        row.addWidget(self.metrics)
        layout.addLayout(row)
        self.progress = QProgressBar()
        layout.addWidget(self.progress)
        self.plot = Plot()
        self.plot.setMinimumHeight(160)
        self.plot.hide()
        layout.addWidget(self.plot, 1)
        self.table = QTableView()
        self.plot.picked.connect(self.table.selectRow)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.open_frame = buttons.button(QDialogButtonBox.Ok)
        self.open_frame.setText("打开选中帧")
        self.open_frame.setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.export = buttons.addButton("导出所有探针…", QDialogButtonBox.ActionRole)
        self.export.clicked.connect(self.save)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.start(partial(analyze, circuit, source), "正在读取记录并计算电路响应…")

    def start(self, job, message):
        self.status.setText(message)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.probes.setEnabled(False)
        self.export.setEnabled(False)
        self.open_frame.setEnabled(False)
        self.cancel = Event()
        # The worker has no Qt references. Polling coalesces fast progress updates.
        counter = [0, 0]
        self.counter = counter

        def update(done, total):
            counter[:] = done, total

        pool = ThreadPoolExecutor(max_workers=1)
        self.worker = pool.submit(job, cancel=self.cancel, progress=update)
        pool.shutdown(wait=False)
        self.timer.start(40)

    def stop_work(self):
        self.timer.stop()
        self.cancel.set()

    def poll(self):
        if not self.worker.done():
            done, total = self.counter
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            return
        self.timer.stop()
        self.progress.hide()
        try:
            result = self.worker.result()
        except CancelledError:
            self.reject()
            return
        except FileExistsError:
            self.status.setText("文件已存在，请选择新的导出文件名。")
        except (OSError, ValueError, ArithmeticError) as exc:
            self.status.setText(str(exc))
        else:
            if result is not None:
                self.analysis = result
                self.choose_probe()
                self.status.setText("点击波形或选择表格行定位原始采样点。导出包含所有探针和驱动。")
            else:
                self.status.setText("已导出全部轨迹。")
        if self.analysis is not None:
            self.probes.setEnabled(True)
            self.open_frame.setEnabled(True)
            self.export.setEnabled(True)

    def choose_probe(self):
        key = self.probes.currentData()
        row = self.table.currentIndex().row()
        self.model = ProbeTable(self.analysis, key)
        self.table.setModel(self.model)
        self.table.selectionModel().currentRowChanged.connect(self.mark)
        self.table.selectRow(row if row >= 0 else self.model.rowCount() - 1)
        self.table.scrollTo(self.table.currentIndex())
        text = f"{self.model.rowCount():,} 点"
        if key in self.analysis.trace.rmse:
            unit = self.analysis.circuit.probes[self.probes.currentIndex()].unit
            text += f"   ·   RMSE {self.analysis.trace.rmse[key]:.6g} {unit}"
        self.plot.model = self.model
        self.plot.show()
        self.metrics.setText(text)
        self.plot.update()

    def mark(self, index):
        self.plot.selected = index.row()
        self.plot.update()

    def save(self):
        output = self.source.with_name(self.source.stem + "-circuit.csv")
        name, _ = QFileDialog.getSaveFileName(self, "另存为新文件", str(output), "CSV (*.csv)")
        if name:
            self.start(partial(self.analysis.export, Path(name)), "正在导出所有探针…")

    def snapshot(self):
        return self.analysis.runtime_at(self.table.currentIndex().row(), self.probes.currentData())


def open_circuit(parent, path: Path):
    circuit = load_circuit(path)
    channels = ", ".join(circuit.channels) or "仅需 time_s"
    name, _ = QFileDialog.getOpenFileName(
        parent, "选择驱动记录  ·  " + channels, "", "CSV (*.csv)"
    )
    if not name:
        return None
    dialog = Preview(parent, circuit, Path(name))
    try:
        return dialog.snapshot() if dialog.exec() else None
    finally:
        dialog.stop_work()
        dialog.deleteLater()
