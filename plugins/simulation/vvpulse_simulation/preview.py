"""Interactive preview for one recording. Only a selected frame leaves this dialog."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTableView, QVBoxLayout, QWidget,
)

from .identification import Estimate, fit
from .model import Reading, Trace, simulate


class Samples(QAbstractTableModel):
    def __init__(self, trace: Trace):
        super().__init__()
        self.trace = trace

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.trace.points)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.trace.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.trace.headers[section] if orientation == Qt.Horizontal else str(section + 1)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            value = self.trace.points[index.row()].columns()[index.column()]
            if role == Qt.DisplayRole and isinstance(value, float):
                return f"{value:.9g}"
            return str(value)


class Waveform(QWidget):
    """Draw all samples within the preview limit. Inputs are left-held."""

    trace: Trace | None = None

    def paintEvent(self, event):
        if self.trace is None:
            return
        points = self.trace.points
        lines = [
            ("输入", "#93bfff", [p.reading.input_v for p in points]),
            ("模型", "#50ead0", [p.model_v for p in points]),
        ]
        if self.trace.rmse_v is not None:
            lines.append(("实测", "#ffca77", [p.reading.measured_v for p in points]))

        area = QRectF(self.rect()).adjusted(92, 35, -18, -30)
        start, stop = points[0].reading.time_ns, points[-1].reading.time_ns
        times = [(p.reading.time_ns - start) / (stop - start) for p in points]
        low = min(min(values) for _, _, values in lines)
        high = max(max(values) for _, _, values in lines)
        scale = max(abs(high), abs(low)) or 1.0
        span = high / scale - low / scale

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.fillRect(self.rect(), QColor("#14334b"))
            painter.setPen(QColor("#36536c"))
            for tick in range(5):
                y = area.top() + tick * area.height() / 4
                painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            painter.setPen(QColor("#e0edf7"))
            painter.drawText(8, 21, "电压 / V")
            painter.drawText(8, 40, f"{high:.4g}")
            painter.drawText(QPointF(8, area.bottom()), f"{low:.4g}")
            painter.drawText(QPointF(area.left(), self.height() - 8), "0 s")
            painter.drawText(QPointF(area.right() - 145, self.height() - 8),
                             f"相对时间   {(stop - start) / 1e9:.6g} s")
            for i, (title, color, values) in enumerate(lines):
                painter.setPen(QPen(QColor(color), 2, Qt.DashLine if i == 2 else Qt.SolidLine))
                painter.drawText(105 + 85 * i, 21, "━  " + title)
                path = QPainterPath()
                for j, (ratio, value) in enumerate(zip(times, values, strict=True)):
                    x = area.left() + ratio * area.width()
                    fraction = (high / scale - value / scale) / span if span else 0.5
                    y = area.top() + fraction * area.height()
                    if j == 0:
                        path.moveTo(x, y)
                    else:
                        if i == 0:
                            path.lineTo(x, path.currentPosition().y())
                        path.lineTo(x, y)
                painter.drawPath(path)


class Preview(QDialog):
    def __init__(self, parent, source: Path, rows: list[Reading]):
        super().__init__(parent)
        self.setObjectName("simulationPreview")
        self.setStyleSheet("""
            QDialog#simulationPreview { background: white; }
            QPushButton:disabled { background: #eef2f5; color: #71869a; }
        """)
        self.rows = rows
        self.source = source
        self.setWindowTitle(f"RC 低通  ·  {source.name}")
        self.resize(780, 570)
        layout = QVBoxLayout(self)
        parameters = QHBoxLayout()
        self.tau = QLineEdit("0.01")
        self.initial = QLineEdit("0")
        for label, field in (("时间常数 τ / s", self.tau), ("初始输出 / V", self.initial)):
            parameters.addWidget(QLabel(label))
            parameters.addWidget(field)
            field.textChanged.connect(self.invalidate)
        recalculate = QPushButton("重新计算")
        recalculate.clicked.connect(self.calculate)
        recalculate.setDefault(True)
        parameters.addWidget(recalculate)
        layout.addLayout(parameters)
        self.estimate: Estimate | None = None
        self.worker = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_fit)
        self.finished.connect(self.cancel_fit)
        fit_row = QHBoxLayout()
        self.fit_button = QPushButton("从实测辨识 τ")
        self.fit_button.setAutoDefault(False)
        self.fit_button.clicked.connect(self.start_fit)
        fit_row.addWidget(self.fit_button)
        self.report = QLabel()
        self.report.setWordWrap(True)
        fit_row.addWidget(self.report, 1)
        self.apply_button = QPushButton("应用估计值")
        self.apply_button.setAutoDefault(False)
        self.apply_button.clicked.connect(self.apply_fit)
        fit_row.addWidget(self.apply_button)
        layout.addLayout(fit_row)
        self.initial.textChanged.connect(self.reset_fit)
        self.reset_fit()
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.plot = Waveform()
        self.plot.setMinimumHeight(160)
        layout.addWidget(self.plot, 1)
        self.table = QTableView()
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 1)
        layout.addWidget(QLabel("选中一行查看该时刻的工作台快照。导出包含全部采样点。"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.submit = buttons.button(QDialogButtonBox.Ok)
        self.submit.setText("打开工作台")
        self.submit.setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.export = buttons.addButton("导出轨迹…", QDialogButtonBox.ActionRole)
        self.export.clicked.connect(self.save)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.calculate()

    def reset_fit(self):
        self.cancel_fit()
        self.estimate = None
        self.apply_button.setEnabled(False)
        measured = self.rows[0].measured_v is not None
        self.fit_button.setEnabled(measured)
        self.report.setText("按时间顺序取前 70% 的点训练，其余验证。" if measured
                            else "需要 measured_v 列才能辨识。")

    def cancel_fit(self):
        if self.worker is not None:
            self.stop.set()
            self.timer.stop()
            self.worker = None
            self.fit_button.setText("从实测辨识 τ")
            self.report.setText("已取消辨识。")

    def start_fit(self):
        if self.worker is not None:
            self.cancel_fit()
            return
        self.reset_fit()
        try:
            initial = float(self.initial.text())
        except ValueError:
            self.report.setText("请先填写初始输出电压。")
            return
        self.stop = Event()
        # Poll from the GUI thread. Closing the dialog never leaves a callback
        # targeting a deleted Qt object, and cancellation never blocks the UI.
        pool = ThreadPoolExecutor(max_workers=1)
        self.worker = pool.submit(fit, self.rows, initial, cancel=self.stop)
        pool.shutdown(wait=False)
        self.fit_button.setText("取消辨识")
        self.report.setText("正在拟合训练段，当前仿真参数保持不变。")
        self.timer.start(40)

    def check_fit(self):
        if self.worker is None or not self.worker.done():
            return
        self.timer.stop()
        self.fit_button.setText("从实测辨识 τ")
        worker, self.worker = self.worker, None
        try:
            self.estimate = worker.result()
        except (CancelledError, ValueError) as exc:
            self.report.setText(str(exc))
            return
        self.report.setText(self.estimate.summary())
        self.apply_button.setEnabled(True)

    def apply_fit(self):
        if self.estimate is not None:
            self.tau.setText(str(self.estimate.tau_s))
            self.calculate()
            self.apply_button.setEnabled(False)

    def invalidate(self):
        self.summary.setText("参数已更改，请重新计算。")
        self.export.setEnabled(False)
        self.submit.setEnabled(False)
        self.table.setEnabled(False)
        self.plot.hide()

    def selected_index(self) -> int:
        return self.table.currentIndex().row()

    def calculate(self):
        self.invalidate()
        try:
            tau, initial = float(self.tau.text()), float(self.initial.text())
        except ValueError:
            self.summary.setText("请填写数值，例如 0.01 或 1e-2。")
            return
        try:
            self.trace = simulate(self.rows, tau, initial)
        except ValueError as exc:
            self.summary.setText(str(exc))
            return
        self.model = Samples(self.trace)
        self.table.setModel(self.model)
        self.table.setEnabled(True)
        self.table.selectRow(len(self.rows) - 1)
        self.table.scrollToBottom()
        text = f"{len(self.rows)} 点  ·  零阶保持"
        if self.trace.rmse_v is not None:
            text += f"  ·  偏差 = 模型 − 实测  ·  RMSE {self.trace.rmse_v:.6g} V"
        if len(self.rows) <= 5000:
            self.plot.trace = self.trace
            self.plot.show()
            self.plot.update()
        else:
            text += "  ·  超过 5000 点，仅显示表格"
        self.summary.setText(text)
        self.export.setEnabled(True)
        self.submit.setEnabled(True)

    def save(self):
        output = self.source.with_name(self.source.stem + "-rc.csv")
        name, _ = QFileDialog.getSaveFileName(self, "另存到新文件", str(output), "CSV (*.csv)")
        if name:
            try:
                self.trace.export(Path(name))
            except FileExistsError:
                QMessageBox.warning(self, "文件已存在", "请选择新文件名，避免覆盖原始测量。")
            except OSError as exc:
                QMessageBox.warning(self, "导出失败", str(exc))
