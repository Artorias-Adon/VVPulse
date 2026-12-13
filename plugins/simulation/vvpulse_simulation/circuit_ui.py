"""Local circuit analysis and cancellable preview. Only the chosen frame enters Studio."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QProgressBar, QPushButton, QTableView, QVBoxLayout,
)

from .circuit import Circuit, load_circuit
from .circuit_io import Analysis, analyze, seconds
from .excitation import Excitation
from .run_config import METHOD_LABELS, RunConfig
from .waveform import Plot


class ProbeTable(QAbstractTableModel):
    def __init__(self, result: Analysis, key: str):
        super().__init__()
        self.times = result.trace.times_ns
        self.key = key
        self.unit = next(probe.unit for probe in result.circuit.probes if probe.id == key)
        self.headers = ["时刻 / s", "模型"]
        self.columns = [result.trace.values[key]]
        if key in result.record.measured:
            reference = "合成参考" if result.record.synthetic else "实测"
            self.headers.extend((reference, "模型 − " + reference))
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


class Preview(QDialog):
    ADJUST = 2

    def __init__(self, parent, circuit: Circuit, source: Path | Excitation, *, substeps=None, method=None):
        super().__init__(parent)
        self.setObjectName("circuitPreview")
        self.setStyleSheet("QDialog#circuitPreview { background: white; }")
        self.setWindowTitle("电路响应  ·  " + circuit.name)
        self.resize(820, 590)
        self.source = source
        self.analysis = None
        self.mapped = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(self.stop_work)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("探针"))
        self.probes = QComboBox()
        self.probes.setAccessibleName("探针")
        self.probes.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.probes.setMinimumContentsLength(12)
        for probe in circuit.probes:
            target = probe.element if probe.element else f"{probe.p} − {probe.n}"
            self.probes.addItem(f"{probe.id}  ·  {target}  /  {probe.unit}", probe.id)
        self.probes.currentIndexChanged.connect(self.choose_probe)
        row.addWidget(self.probes, 1)
        self.adjust = QPushButton("调整设置…")
        self.adjust.setAutoDefault(False)
        self.adjust.clicked.connect(self.adjust_settings)
        row.addWidget(self.adjust)
        layout.addLayout(row)
        self.metrics = QLabel()
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        self.progress = QProgressBar()
        layout.addWidget(self.progress)
        self.plot = Plot()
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
        self.map_button = buttons.addButton("映射到工程…", QDialogButtonBox.ActionRole)
        self.map_button.clicked.connect(self.map_frame)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.start(partial(analyze, circuit, source, substeps=substeps, method=method),
                   "正在准备驱动并计算电路响应…")

    def adjust_settings(self):
        self.done(self.ADJUST)

    def start(self, job, message):
        self.status.setText(message)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.probes.setEnabled(False)
        self.adjust.setEnabled(False)
        self.export.setEnabled(False)
        self.map_button.setEnabled(False)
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
        self.adjust.setEnabled(True)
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
                self.status.setText(self.plot.help)
            else:
                self.status.setText("已导出全部轨迹。" + self.plot.help)
        if self.analysis is not None:
            self.probes.setEnabled(True)
            self.open_frame.setEnabled(True)
            self.export.setEnabled(True)
            self.map_button.setEnabled(True)

    def choose_probe(self):
        key = self.probes.currentData()
        self.probes.setToolTip(self.probes.currentText())
        row = self.table.currentIndex().row()
        self.model = ProbeTable(self.analysis, key)
        self.table.setModel(self.model)
        self.table.selectionModel().currentRowChanged.connect(self.mark)
        self.table.selectRow(row if row >= 0 else self.model.rowCount() - 1)
        self.table.scrollTo(self.table.currentIndex())
        origin = "合成激励" if self.analysis.record.synthetic else "CSV 驱动"
        count = self.model.rowCount()
        text = f"{origin}  ·  {count:,} 点"
        if isinstance(self.source, Excitation) and self.source.align_edges:
            extra = count - (self.source.duration_ns // self.source.step_ns + 1)
            text += f"（补齐 {extra:,} 点）"
        text += f"  ·  {METHOD_LABELS[self.analysis.method]}  ·  {self.analysis.substeps} 子步"
        if key in self.analysis.trace.rmse:
            unit = self.analysis.circuit.probes[self.probes.currentIndex()].unit
            text += f"   ·   RMSE {self.analysis.trace.rmse[key]:.6g} {unit}"
        series = list(zip(self.model.headers[1:3], self.model.columns[:2], strict=True))
        self.plot.bind(key, self.model.times, series, self.model.unit)
        self.plot.show()
        self.metrics.setText(text)
        self.plot.update()

    def mark(self, index):
        self.plot.locate(index.row())

    def map_frame(self):
        from .binding_ui import map_to_project
        self.mapped = map_to_project(self, self.analysis, self.table.currentIndex().row())
        if self.mapped is not None:
            self.accept()

    def save(self):
        output = (self.source.with_name(self.source.stem + "-circuit.csv")
                  if isinstance(self.source, Path) else Path("synthetic-circuit.csv"))
        name, _ = QFileDialog.getSaveFileName(self, "另存为新文件", str(output), "CSV (*.csv)")
        if name:
            self.start(partial(self.analysis.export, Path(name)), "正在导出所有探针…")

    def snapshot(self):
        if self.mapped is not None:
            return self.mapped
        return self.analysis.runtime_at(self.table.currentIndex().row(), self.probes.currentData())


def run_circuit(parent, circuit: Circuit, *, prefer_csv=False):
    settings = RunConfig(parent, circuit, prefer_csv=prefer_csv)
    try:
        while settings.exec() and settings.source is not None:
            dialog = Preview(parent, circuit, settings.source, substeps=settings.steps.value() or None,
                             method=settings.method.currentData())
            try:
                result = dialog.exec()
                if result != Preview.ADJUST:
                    return dialog.snapshot() if result == QDialog.Accepted else None
            finally:
                dialog.stop_work()
                dialog.deleteLater()
        return None
    finally:
        settings.deleteLater()


def open_circuit(parent, path: Path):
    return run_circuit(parent, load_circuit(path), prefer_csv=True)
