"""Choose a target project and map individual simulated probes to signals."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from vvpulse.core import Project, Runtime
from vvpulse.studio import MainWindow
from .binding import Binding
from .circuit_io import Analysis, seconds


def _workspace(widget) -> Project | None:
    while widget is not None:
        if isinstance(widget, MainWindow):
            return widget.runtime.project if widget.runtime else None
        widget = widget.parentWidget()
    return None


def _label(text=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class BindingDialog(QDialog):
    def __init__(self, parent, analysis: Analysis, index: int):
        super().__init__(parent)
        self.setWindowTitle("将仿真结果映射到工程")
        self.resize(870, 470)
        self.analysis = analysis
        self.index = index
        self.workspace = _workspace(parent)
        self.project = None
        self.mapped = None
        self.boxes = {}
        self.models = {}
        self.future = None
        self.cancel = Event()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.collect)
        layout = QVBoxLayout(self)
        origin = "合成驱动" if analysis.record.synthetic else "CSV 驱动"
        layout.addWidget(_label(
            f"{origin}  ·  仿真输出  ·  选中时刻 {seconds(analysis.trace.times_ns[index])} s\n"
            "只传入选中探针的模型值。未映射信号将显示未采样，原工程文件保持不变。"
        ))
        targets = QHBoxLayout()
        self.title = _label("请选择目标工程。")
        targets.addWidget(self.title, 1)
        self.current = QPushButton("当前工作台")
        self.current.clicked.connect(self.use_current)
        self.other = QPushButton("选择其他工程…")
        self.other.clicked.connect(self.choose)
        targets.addWidget(self.current)
        targets.addWidget(self.other)
        layout.addLayout(targets)
        probes = analysis.circuit.probes
        self.table = QTableWidget(len(probes), 3)
        self.table.setHorizontalHeaderLabels(("探针与方向", "选中帧的仿真值", "目标设备和信号 · ID"))
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.setColumnWidth(2, 390)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(42)
        for i, probe in enumerate(probes):
            direction = f"{probe.p} − {probe.n}" if probe.kind == "voltage" else f"{probe.element} · p → n"
            self.table.setItem(i, 0, QTableWidgetItem(f"{probe.id}  ·  {direction}"))
            value = analysis.trace.values[probe.id][index]
            self.table.setItem(i, 1, QTableWidgetItem(f"{value:.10g} {probe.unit}"))
            box = QComboBox()
            box.setAccessibleName(f"探针 {probe.id} 的目标信号")
            self.boxes[probe.id] = box
            self.table.setCellWidget(i, 2, box)
        layout.addWidget(self.table)
        layout.addWidget(_label("仅允许 V 对 V、A 对 A。请自行核对信号含义和方向。进入工作台会替换当前内存读数。"))
        self.status = _label()
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.load_button = QPushButton("载入映射…")
        self.load_button.clicked.connect(self.load_mapping)
        actions.addWidget(self.load_button)
        self.save_button = QPushButton("保存映射…")
        self.save_button.clicked.connect(self.save_mapping)
        actions.addWidget(self.save_button)
        self.export = QPushButton("导出整段记录…")
        self.export.clicked.connect(self.save)
        actions.addWidget(self.export)
        actions.addStretch()
        self.close_button = QPushButton("取消")
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        self.open_frame = QPushButton("映射选中帧并打开")
        self.open_frame.clicked.connect(self.apply_frame)
        actions.addWidget(self.open_frame)
        layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.use_current()
        for box in self.boxes.values():
            box.currentIndexChanged.connect(self.refresh)

    def use_current(self):
        self.set_project(self.workspace)

    def choose(self):
        name, _ = QFileDialog.getOpenFileName(self, "选择目标工程", "", "VVPulse (*.vvp.json)")
        if not name:
            return
        try:
            project = Project.load(name)
        except (OSError, ValueError):
            self.status.setText("无法载入所选工程，请检查文件格式和读取权限。原有选择已保留。")
            return
        self.set_project(project)

    def set_project(self, project):
        self.project = project
        self.title.setText("目标工程 · " + project.name if project else "请选择目标工程。")
        models = {unit: QStandardItemModel(self) for unit in ("V", "A")}
        for model in models.values():
            model.appendRow(QStandardItem("不映射"))
        if project:
            names = {n.id: n.name for n in project.nodes}
            for s in project.signals:
                if s.unit in models:
                    item = QStandardItem(f"{names[s.node]} · {s.name}  [{s.id}]")
                    item.setData(s.id, Qt.UserRole)
                    models[s.unit].appendRow(item)
        for probe in self.analysis.circuit.probes:
            box = self.boxes[probe.id]
            model = models[probe.unit]
            box.blockSignals(True)
            box.setModel(model)
            box.setCurrentIndex(0)
            box.setEnabled(model.rowCount() > 1)
            box.blockSignals(False)
        for old in self.models.values():
            old.deleteLater()
        self.models = models
        self.refresh()

    def selection(self):
        chosen = {k: box.currentData() for k, box in self.boxes.items() if box.currentIndex() > 0}
        return Binding.create(self.analysis, self.project, chosen)

    def refresh(self):
        busy = self.future is not None
        self.current.setEnabled(not busy and self.workspace is not None and self.project is not self.workspace)
        self.other.setEnabled(not busy)
        self.table.setEnabled(not busy)
        self.load_button.setEnabled(not busy and self.project is not None)
        self.save_button.setEnabled(False)
        self.open_frame.setEnabled(False)
        self.export.setEnabled(False)
        if busy or self.project is None:
            return
        if not any(b.isEnabled() for b in self.boxes.values()):
            self.status.setText("工程中没有与当前探针单位相同的信号。")
            return
        try:
            mapping = self.selection()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.open_frame.setEnabled(True)
        self.save_button.setEnabled(True)
        message = f"已选 {len(mapping.pairs)} 个探针，整段共 {mapping.sample_count:,} 条记录。"
        try:
            mapping.check_export()
        except ValueError as exc:
            message += f"{exc}选中帧仍可打开。"
        else:
            self.export.setEnabled(True)
        self.status.setText(message)

    def apply_frame(self):
        if self.open_frame.isEnabled():
            self.mapped = self.selection().runtime_at(self.index)
            self.accept()

    def save_mapping(self):
        if not self.save_button.isEnabled():
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "另存映射（含探针和信号 ID）", "simulation.binding.json", "映射 (*.binding.json)",
            options=QFileDialog.DontConfirmOverwrite,
        )
        if not name:
            return
        try:
            self.selection().save(Path(name))
        except FileExistsError:
            self.status.setText("映射文件已存在，请另选新文件名。")
        except OSError:
            self.status.setText("无法保存映射，请检查写入权限。")
        except ValueError as exc:
            self.status.setText(str(exc))
        else:
            self.status.setText("映射已保存。文件含探针和信号 ID，分享前请检查。")

    def load_mapping(self):
        if not self.load_button.isEnabled():
            return
        name, _ = QFileDialog.getOpenFileName(self, "载入映射", "", "映射 (*.binding.json)")
        if not name:
            return
        try:
            mapping = Binding.load(Path(name), self.analysis, self.project)
        except OSError:
            self.status.setText("无法读取映射文件，请检查读取权限。")
            return
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        targets = dict(mapping.pairs)
        rows = {}
        summary = []
        for key, box in self.boxes.items():
            rows[key] = 0
            if key in targets:
                row = box.findData(targets[key])
                if row < 1 or box.itemData(row) != targets[key]:
                    self.status.setText("无法确认目标信号，请重新选择。")
                    return
                rows[key] = row
                summary.append(f"{key} → {targets[key]}")
        confirm = QMessageBox(self)
        confirm.setWindowTitle("确认载入映射")
        confirm.setTextFormat(Qt.PlainText)
        confirm.setText("请核对探针与信号 ID，载入将替换当前全部选择。\n\n" + "\n".join(summary))
        confirm.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        confirm.setDefaultButton(QMessageBox.No)
        try:
            if confirm.exec() != QMessageBox.Yes:
                return
        finally:
            confirm.deleteLater()
        for key, row in rows.items():
            box = self.boxes[key]
            box.blockSignals(True)
            box.setCurrentIndex(row)
            box.blockSignals(False)
        self.refresh()

    def save(self):
        if not self.export.isEnabled():
            return
        mapping = self.selection()
        if QMessageBox.question(
            self, "导出全部采样时刻",
            f"将导出 {mapping.sample_count:,} 条仿真记录。信号 ID、时标和读数可能敏感。"
            "请用 Recordings 和对应的目标工程回放。继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        name, _ = QFileDialog.getSaveFileName(self, "保存为新记录", "simulation.csv", "CSV (*.csv)",
                                             options=QFileDialog.DontConfirmOverwrite)
        if not name:
            return
        self.cancel = Event()
        pool = ThreadPoolExecutor(max_workers=1)
        self.future = pool.submit(mapping.export, Path(name), cancel=self.cancel)
        pool.shutdown(wait=False)
        self.refresh()
        self.status.setText("正在导出所有采样时刻…")
        self.timer.start(40)

    def collect(self):
        if not self.future.done():
            return
        self.timer.stop()
        future, self.future = self.future, None
        self.refresh()
        try:
            future.result()
        except FileExistsError:
            self.status.setText("记录文件已存在，请选择新文件。")
        except (OSError, ValueError, CancelledError):
            self.status.setText("导出未完成，请检查目录权限和文件扩展名。")
        else:
            self.status.setText("已导出完整记录。请保留具有相同信号 ID 的目标工程。")

    def done(self, result):
        self.cancel.set()
        self.timer.stop()
        super().done(result)


def map_to_project(parent, analysis: Analysis, selected_index: int) -> Runtime | None:
    if not 0 <= selected_index < len(analysis.trace.times_ns):
        return None
    dialog = BindingDialog(parent, analysis, selected_index)
    try:
        return dialog.mapped if dialog.exec() else None
    finally:
        dialog.cancel.set()
        dialog.timer.stop()
        dialog.deleteLater()
