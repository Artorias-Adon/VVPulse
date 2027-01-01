"""Interactive preview for one recording. Only a selected frame leaves this dialog."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTableView, QVBoxLayout,
)

from .identification import Estimate, fit
from .model import Reading, Trace, recording_origin, simulate
from .waveform import Plot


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
            if orientation == Qt.Vertical:
                return str(section + 1)
            key = self.trace.headers[section]
            if key == "measured_v" and self.trace.origin:
                return "合成参考 / V"
            return key

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            value = self.trace.points[index.row()].columns()[index.column()]
            if role == Qt.DisplayRole and isinstance(value, float):
                return f"{value:.9g}"
            return str(value)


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
        category = "合成数据  ·  " if recording_origin(rows) else ""
        self.setWindowTitle(f"RC 低通  ·  {category}{source.name}")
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
        self.fit_button = QPushButton("从参考列辨识 τ")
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
        self.plot = Plot()
        layout.addWidget(self.plot, 1)
        self.table = QTableView()
        self.plot.picked.connect(self.table.selectRow)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 1)
        layout.addWidget(QLabel(self.plot.help + "导出包含全部采样点。"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.submit = buttons.button(QDialogButtonBox.Ok)
        self.submit.setText("打开工作台")
        self.submit.setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.export = buttons.addButton("导出轨迹…", QDialogButtonBox.ActionRole)
        self.export.clicked.connect(self.save)
        self.verify = buttons.addButton("验证误差…", QDialogButtonBox.ActionRole)
        self.verify.clicked.connect(self.verify_interval)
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
            self.fit_button.setText("从参考列辨识 τ")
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
        self.fit_button.setText("从参考列辨识 τ")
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
        self.verify.setEnabled(False)
        self.summary.setText("参数已更改，请重新计算。")
        self.export.setEnabled(False)
        self.submit.setEnabled(False)
        self.table.setEnabled(False)
        self.table.setModel(None)
        self.model = self.trace = None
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
        self.table.selectionModel().currentRowChanged.connect(self.mark)
        self.table.setEnabled(True)
        self.table.selectRow(len(self.rows) - 1)
        self.table.scrollToBottom()
        source = "合成输入" if self.trace.origin else "输入"
        reference = "合成参考" if self.trace.origin else "实测"
        text = f"{len(self.rows):,} 点  ·  零阶保持"
        if self.trace.origin:
            text += "  ·  合成数据"
        if self.trace.rmse_v is not None:
            text += f"  ·  偏差 = 模型 − {reference}  ·  RMSE {self.trace.rmse_v:.6g} V"
        series = [("模型", [point.model_v for point in self.trace.points])]
        if self.trace.rmse_v is not None:
            series.append((reference, [row.measured_v for row in self.rows]))
        series.append((source, [row.input_v for row in self.rows]))
        self.plot.bind("rc", tuple(row.time_ns for row in self.rows), series, "V",
                       held=len(series) - 1, reset=True)
        self.plot.show()
        self.summary.setText(text)
        self.export.setEnabled(True)
        self.verify.setEnabled(self.trace.rmse_v is not None)
        self.submit.setEnabled(True)

    def verify_interval(self):
        from .analysis_ui import open_analysis
        if self.trace is not None and self.trace.rmse_v is not None:
            open_analysis(self, self.trace, self.source)

    def mark(self, index):
        self.plot.locate(index.row())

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
