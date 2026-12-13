"""Interactive preview for one recording. Only a selected frame leaves this dialog."""

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTableView, QVBoxLayout, QWidget,
)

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
