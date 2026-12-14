"""Choose a target project and map individual simulated probes to signals."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from html import escape
from pathlib import Path
from threading import Event

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout,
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


def _only_positions_changed(before: Project, after: Project) -> bool:
    """Require the same ordered device, connection and signal definitions."""
    return (before.name == after.name and before.links == after.links
            and before.signals == after.signals and len(before.nodes) == len(after.nodes)
            and all(replace(a, x=b.x, y=b.y) == b for a, b in zip(before.nodes, after.nodes)))


class BindingDialog(QDialog):
    def __init__(self, parent, analysis: Analysis | None, index: int, *, circuit=None, embedded=None,
                 program=None, edit_project=None):
        super().__init__(parent)
        self.design = analysis is None
        self.circuit = circuit if self.design else analysis.circuit
        self.program = program
        self.edit_project = edit_project
        self.setWindowTitle("为闭环实验配置设备图" if self.design else "将仿真结果映射到工程")
        self.resize(min(870, self.screen().availableGeometry().width() - 30), 470)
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
        if self.design:
            layout.addWidget(_label("保存实验时将嵌入完整工程结构，包括名称、设备布局、连接和信号 ID。"
                                    "不会包含历史读数。分享实验前请确认上述内容可公开。"))
        else:
            origin = "合成驱动" if analysis.record.synthetic else "CSV 驱动"
            layout.addWidget(_label(
                f"{origin}  ·  仿真输出  ·  选中时刻 {seconds(analysis.trace.times_ns[index])} s\n"
                "只传入选中探针的模型值。未映射信号将显示未采样，原工程文件保持不变。"
            ))
        targets = QHBoxLayout()
        self.title = _label("请选择目标工程。")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        targets.addWidget(self.title, 1)
        self.current = QPushButton("当前工作台")
        self.current.clicked.connect(self.use_current)
        self.other = QPushButton("选择其他工程…")
        self.other.clicked.connect(self.choose)
        targets.addWidget(self.current)
        targets.addWidget(self.other)
        if edit_project:
            draw = QPushButton("绘制设备图…")
            draw.clicked.connect(self.draw)
            targets.addWidget(draw)
        layout.addLayout(targets)
        probes = self.circuit.probes
        self.table = QTableWidget(len(probes), 3)
        self.table.setHorizontalHeaderLabels(("探针与方向", "单位" if self.design else "选中帧的仿真值",
                                              "目标设备和信号 · ID"))
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.setColumnWidth(2, 390)
        if self.design:
            self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(42)
        for i, probe in enumerate(probes):
            direction = f"{probe.p} − {probe.n}" if probe.kind == "voltage" else f"{probe.element} · p → n"
            item = QTableWidgetItem(f"{probe.id}  ·  {direction}")
            item.setToolTip(escape(item.text()))
            self.table.setItem(i, 0, item)
            text = probe.unit if self.design else f"{analysis.trace.values[probe.id][index]:.10g} {probe.unit}"
            self.table.setItem(i, 1, QTableWidgetItem(text))
            box = QComboBox()
            box.setAccessibleName(f"探针 {probe.id} 的目标信号")
            self.boxes[probe.id] = box
            self.table.setCellWidget(i, 2, box)
        layout.addWidget(self.table)
        if self.program:
            # Reuse one target combo across potentially thousands of Logic ports.
            from .loop_editor import combo
            row = QHBoxLayout()
            row.addWidget(_label("控制器"))
            self.port = combo("控制器输入或输出")
            self.target = combo("控制器对应信号")
            row.addWidget(self.port, 1)
            row.addWidget(_label("→"))
            row.addWidget(self.target, 1)
            layout.addLayout(row)
            self.controls = []
            for group, title, units in (("input_targets", "输入", program.input_units),
                                        ("output_targets", "输出", program.output_units)):
                for name, unit in units.items():
                    self.controls.append((group, name, unit, f"{title}  {name} / {unit}"))
                    self.port.addItem(self.controls[-1][-1])
            self.port.currentIndexChanged.connect(self._show_target)
            self.target.currentIndexChanged.connect(self._edit_target)
        layout.addWidget(_label(
            "至少映射一个探针，可逐项选择控制器端口。单位须相同，1 表示无量纲，目标不可重复。"
            if self.design else "仅允许 V 对 V、A 对 A。请自行核对信号含义和方向。进入工作台会替换当前内存读数。"
        ))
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
        if self.design:
            for action in (self.load_button, self.save_button, self.export):
                action.hide()
            self.open_frame.setText("将设备图加入实验")
            self.open_frame.setObjectName("primary")
        layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        if embedded is not None:
            self.set_project(embedded.project)
            for key, target in embedded.targets.items():
                box = self.boxes[key]
                box.setCurrentIndex(box.findData(target))
            if self.program:
                for i, (group, name, _, title) in enumerate(self.controls):
                    target = getattr(embedded, group).get(name)
                    if target:
                        self.control_targets[group][name] = target
                        self.port.setItemText(i, f"{title} → {target}")
                self._show_target()
            self.refresh()
        else:
            self.use_current()
        for box in self.boxes.values():
            box.currentIndexChanged.connect(self.refresh)

    def use_current(self):
        self.change_project(self.workspace)

    def draw(self):
        try:
            project = self.edit_project(self, self.project)
            if project is not None:
                if not isinstance(project, Project):
                    raise ValueError("请使用兼容的设备工程。")
                self.change_project(project)
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def change_project(self, project):
        if self.design and self.project and project:
            if project == self.project:
                return
            if _only_positions_changed(self.project, project):
                self.project = project
                self.refresh()
                self.status.setText("设备布局已更新，保留原有映射。" + self.status.text())
                return
            if QMessageBox.question(
                self, "更换设备工程", "将清除已有映射。即使信号 ID 相同，也请重新选择并核对含义。继续吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        self.set_project(project)

    def _show_target(self):
        group, name, unit, _ = self.controls[self.port.currentIndex()]
        with QSignalBlocker(self.target):
            self.target.setModel(self.models[unit])
            self.target.setEnabled(self.models[unit].rowCount() > 1)
            target = self.control_targets[group].get(name)
            self.target.setCurrentIndex(self.target.findData(target) if target else 0)
            self.target.setToolTip(escape(self.target.currentText()))

    def _edit_target(self):
        index = self.port.currentIndex()
        group, name, _, title = self.controls[index]
        target = self.target.currentData()
        if target:
            self.control_targets[group][name] = target
        else:
            self.control_targets[group].pop(name, None)
        self.port.setItemText(index, f"{title} → {target}" if target else title)
        self.refresh()

    def choose(self):
        name, _ = QFileDialog.getOpenFileName(self, "选择目标工程", "", "VVPulse (*.vvp.json)")
        if not name:
            return
        try:
            if self.design:
                from .loop_io import read_json
                project = Project.from_dict(read_json(name))
            else:
                project = Project.load(name)
        except (OSError, ValueError):
            self.status.setText("无法载入所选工程，请检查文件格式和读取权限。原有选择已保留。")
            return
        self.change_project(project)

    def set_project(self, project):
        self.project = project
        title = "目标工程 · " + project.name if project else "请选择目标工程。"
        self.title.setText(self.title.fontMetrics().elidedText(title, Qt.ElideMiddle, 360))
        self.title.setToolTip(escape(title))
        models = {unit: QStandardItemModel(self) for unit in ("V", "A", "1")}
        for model in models.values():
            model.appendRow(QStandardItem("不映射"))
        if project:
            names = {n.id: n.name for n in project.nodes}
            for s in project.signals:
                if s.unit in models:
                    item = QStandardItem(f"{names[s.node]} · {s.name}  [{s.id}]")
                    item.setToolTip(escape(item.text()))
                    item.setData(s.id, Qt.UserRole)
                    models[s.unit].appendRow(item)
        for probe in self.circuit.probes:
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
        self.control_targets = {"input_targets": {}, "output_targets": {}}
        if self.program:
            for i, (_, _, _, text) in enumerate(self.controls):
                self.port.setItemText(i, text)
            self._show_target()
        self.refresh()

    def selection(self):
        chosen = {k: box.currentData() for k, box in self.boxes.items() if box.currentIndex() > 0}
        if self.design:
            from .loop_workspace import LoopWorkspace
            links = {group: items for group, items in self.control_targets.items() if items}
            return LoopWorkspace.from_dict({"project": self.project.to_dict(), "targets": chosen, **links},
                                           self.circuit, self.program)
        return Binding.create(self.analysis, self.project, chosen)

    def refresh(self):
        busy = self.future is not None
        self.current.setEnabled(not busy and self.workspace is not None and self.project is not self.workspace)
        self.other.setEnabled(not busy)
        self.table.setEnabled(not busy)
        self.load_button.setEnabled(not self.design and not busy and self.project is not None)
        self.save_button.setEnabled(False)
        self.open_frame.setEnabled(False)
        self.export.setEnabled(False)
        if busy or self.project is None:
            return
        for box in self.boxes.values():
            box.setToolTip(escape(box.currentText()))
        if not any(b.isEnabled() for b in self.boxes.values()):
            self.status.setText("工程中没有与当前探针单位相同的信号。")
            return
        try:
            mapping = self.selection()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.open_frame.setEnabled(True)
        if self.design:
            count = len(mapping.input_targets) + len(mapping.output_targets)
            self.status.setText(f"已选 {len(mapping.targets)} 个探针、{count} 个控制器端口。请核对方向。")
            return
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
            mapping = self.selection()
            self.mapped = mapping if self.design else mapping.runtime_at(self.index)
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
