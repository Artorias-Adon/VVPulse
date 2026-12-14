"""Offline experiments in Simulation. The Studio host owns all Logic access."""

import json
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from html import escape
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QMenu, QMessageBox, QProgressBar,
    QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

from vvpulse.brand import icon, logo

from .binding_ui import BindingDialog, map_to_project
from .circuit import compile_circuit
from .loop import LOGIC_SCHEMA, compile_loop, load_loop, run_loop
from .loop_editor import LoopEditor, button
from .loop_io import local_file, new_file, read_json
from .loop_view import LoopView
from .loop_workspace import LoopWorkspace, WorkspaceBinding
from .run_config import METHOD_LABELS, STYLE, label
from .schematic_model import Diagram

EXTRA_STYLE = """
QDialog#loop, QWidget#surface { background:#ffffff; }
QWidget#top {background:#142c47;}
QLabel#name {color:white; font-weight:700; font-size:19px;}
QLabel#filename {color:#b9d1e4; font-size:13px;}
QLabel#heading {font-size:14px; color:#17415b;}
QLabel#intro {background:#f1f6fa; color:#43637a; font-size:14px; border-radius:8px; padding:12px;}
QPushButton {padding:6px 11px; min-height:19px;}
QPushButton#dark {background:#203e5b; color:#fff; border-color:#46627b;}
QPushButton#dark:hover {background:#30566f;}
QPushButton:disabled, QPushButton#primary:disabled {background:#eef3f6; border-color:#dae4ec; color:#768fa1;}
QTabBar::tab {background:white; border-bottom:2px solid #dfe8ee; color:#45657b; padding:9px 12px;}
QTabBar::tab:selected {background:white; border-bottom:2px solid #008077; color:#00756e; font-weight:600;}
QTabBar::tab:disabled {color:#8299a9;}
QSplitter::handle {background:#e4ecf2;}
QListWidget, QTableView {background:white; color:#163452; border:1px solid #d5e2eb;
 font-size:13px; alternate-background-color:#f3f7fa; selection-background-color:#d6f3ef;
 selection-color:#075d58; gridline-color:#e4edf3; padding:1px;}
QListWidget::item {padding:9px 4px;}
QHeaderView::section {background:#edf4f8; color:#365571; border:0; padding:6px; font-size:13px;}
QMenu {color:#143854; background:white; border:1px solid #d1dfea;}
QMenu::item {padding:8px 14px;}
QMenu::item:selected {background:#ddf5f1;}
QSlider::groove:horizontal {height:5px; background:#d5e4ec; border-radius:2px;}
QSlider::sub-page:horizontal {background:#038579; border-radius:2px;}
QSlider::handle:horizontal {width:14px; background:#00756e; margin:-5px 0; border-radius:7px;}
QProgressBar {color:#153f53; text-align:center; background:#eef4f8; border:0; border-radius:3px;}
QProgressBar::chunk {background:#6ed2c4;}
"""


def _host_method(parent, name):
    while parent is not None:
        method = getattr(parent, name, None)
        if callable(method):
            return method
        parent = parent.parentWidget()
    return None


def request_compiler(parent):
    request = _host_method(parent, "request_capability")
    if request is None:
        raise ValueError("当前工作台不支持请求 Logic 权限，请在支持闭环实验的 Studio 中打开 Simulation。")
    compiler = request("logic", "compile_graph", 1)
    if compiler is not None and not callable(compiler):
        raise ValueError("Logic 没有提供可用的编译器。")
    return compiler


def _run(data, compiler, *, cancel, progress):
    plan = compile_loop(data, compiler=compiler)
    return run_loop(plan, cancel=cancel, progress=progress)


def _destination(parent, title, filename, suffix):
    path, _ = QFileDialog.getSaveFileName(parent, title, filename + suffix, f"新文件 (*{suffix})",
                                          options=QFileDialog.DontConfirmOverwrite)
    if path:
        return local_file(path if path.lower().endswith(suffix) else path + suffix)
    return None


def _confirm(parent, title, message):
    return QMessageBox.question(parent, title, message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes


class LoopDialog(QDialog):
    def __init__(self, parent=None, *, circuit=None, sheet=None):
        super().__init__(parent)
        self.setObjectName("loop")
        self.setWindowTitle("VVPulse · 闭环实验")
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        self.setStyleSheet(STYLE + EXTRA_STYLE)
        self.setMinimumSize(780, 520)
        area = self.screen().availableGeometry()
        self.resize(min(1220, area.width()-40), min(785, area.height()-70))
        self.compiler = self.runtime = self.current = self.previous = None
        self.worker = None
        self.dirty = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(self.stop)
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        main.addWidget(self._header())
        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(3)
        main.addWidget(self.split, 1)
        self.editor = LoopEditor()
        self.view = LoopView()
        self.split.addWidget(self.editor)
        self.split.addWidget(self.view)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([336, 820])
        self.editor.changed.connect(self.changed)
        self.editor.ports.currentItemChanged.connect(self.focus_port)
        self.editor.pick_circuit.connect(self.pick_circuit)
        self.editor.draw_circuit.connect(self.draw_circuit)
        self.editor.pick_logic.connect(self.pick_logic)
        self.editor.draw_logic.connect(self.draw_logic)
        self.view.configure.connect(self.configure)
        self.view.detach.connect(self.detach)
        self.view.save_project.connect(self.save_project)
        self.view.export_record.connect(lambda: self.export("record"))
        self.view.open_workspace.connect(self.open_workspace)
        main.addWidget(self._footer())
        self._reset()
        if circuit:
            self._replace("circuit", circuit, sheet=sheet)

    def focus_port(self, item):
        if not self.editor.signalsBlocked():
            self.view.focus_port(item)

    def resizeEvent(self, event):
        self.view.flow.setFixedHeight(88 if event.size().height() < 600 else 131)
        super().resizeEvent(event)

    def _header(self):
        bar = QWidget()
        bar.setObjectName("top")
        bar.setFixedHeight(56)
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 6, 16, 6)
        mark = label("")
        mark.setPixmap(logo(33, light=True))
        row.addWidget(mark)
        row.addWidget(label("闭环实验", "name"))
        self.filename = label("", "filename")
        self.filename.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.filename, 1)
        self.file_actions = []
        for text, action, shortcut in (
            ("新建", self.new, QKeySequence.New), ("打开…", self.open, QKeySequence.Open),
            ("另存为…", self.save, QKeySequence.Save), ("帮助", self.help, "F1"),
        ):
            control = button(text, action, "dark")
            if shortcut != "F1":
                control.setShortcut(QKeySequence(shortcut))
            control.setToolTip(QKeySequence(shortcut).toString(QKeySequence.NativeText))
            row.addWidget(control)
            if text != "帮助":
                self.file_actions.append(control)
        return bar

    def _footer(self):
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(14, 4, 14, 12)
        row = QHBoxLayout()
        self.status = label("", "hint")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(180)
        row.addWidget(self.progress)
        self.cancel = button("停止", self.cancel_work)
        row.addWidget(self.cancel)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.validate = button("校验", self.check)
        self.run_button = button("运行", self.run, "primary")
        self.run_button.setIcon(icon("scope", "#ffffff"))
        self.run_button.setShortcut(QKeySequence("Ctrl+Return"))
        self.run_button.setToolTip("运行闭环仿真  Ctrl+Enter")
        row.addWidget(self.validate)
        row.addWidget(self.run_button)
        row.addStretch()
        self.save_trace = button("导出…", lambda: None)
        menu = QMenu(self.save_trace)
        menu.addAction("电路轨迹 · 全部驱动和探针…", lambda: self.export("circuit"))
        menu.addAction("控制轨迹 · 每拍输入和输出…", lambda: self.export("controls"))
        self.save_trace.setMenu(menu)
        self.map_button = button("映射到工程…", self.map_frame)
        self.frame = button("打开电路帧", self.open_frame)
        for action in (self.save_trace, self.map_button, self.frame, button("关闭", self.reject)):
            row.addWidget(action)
        layout.addLayout(row)
        return pane

    def help(self):
        show = _host_method(self, "show_help")
        if show:
            show("simulation", self)
        else:
            self.message("在 Studio 帮助中心搜索「闭环实验」。")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F1 and not event.modifiers():
            self.help()
            event.accept()
            return
        super().keyPressEvent(event)

    def message(self, text, *, error=False):
        self.status.setToolTip(escape(text))
        self.status.setText(text)
        self.status.setStyleSheet("color:#a23b16;" if error else "")

    def error(self, exc):
        if isinstance(exc, FileExistsError):
            self.message("文件已存在。请选择新的文件名。", error=True)
        else:
            self.message(str(exc) or "操作失败，请检查文件和模型。", error=True)

    def _compiler(self):
        if self.compiler is None:
            self.compiler = request_compiler(self)
        return self.compiler

    def _reset(self, data=None):
        self.current = self.previous = None
        self.dirty = False
        self.editor.reset(data)
        self.view.flow.focus = None
        self.filename.setText("")
        self.view.tabs.setCurrentIndex(0)
        self.view.show_document(self.editor.doc)
        self.refresh()
        self.message("实验已载入。请核对映射和参数，运行后可查看合成数据。" if data else
                     "离线计算。打开实验或载入逻辑图时，需确认信任 Logic。")

    def refresh(self):
        busy = self.worker is not None
        self.filename.setText(("●  " if self.dirty else "") + self.editor.name.text())
        self.filename.setToolTip(escape(self.filename.text()))
        for widget in (*self.file_actions, self.split, self.validate, self.run_button):
            widget.setEnabled(not busy)
        for widget in (self.save_trace, self.frame, self.map_button):
            widget.setEnabled(not busy and self.current is not None)
        self.cancel.setVisible(busy)
        self.progress.setVisible(busy)
        self.run_button.setText("复算" if self.current or self.previous else "运行")

    def changed(self):
        self.dirty = True
        if self.current is not None:
            self.previous, self.current = self.current, None
        self.view.show_document(self.editor.doc)
        self.refresh()
        self.message("参数已更改。复算后可与上次运行对照。" if self.previous else
                     "请在「信号映射」逐项连接控制器输入和电路驱动。")

    def leave(self):
        if not self.dirty:
            return True
        choice = QMessageBox.question(self, "未保存的实验", "实验改动尚未保存。是否先另存为新文件？",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                                      QMessageBox.Cancel)
        return choice == QMessageBox.Discard or choice == QMessageBox.Save and self.save()

    def new(self):
        if self.leave():
            self._reset()

    def open(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开闭环实验", "", "闭环实验 (*.loop.json)")
        if not path:
            return
        try:
            data = load_loop(path)
            compiler = self._compiler()
            if compiler is not None:
                compile_loop(data, compiler=compiler)
                if self.leave():
                    self._reset(data)
        except (ValueError, OSError, ArithmeticError) as exc:
            self.error(exc)

    def _replace(self, part, data, *, sheet=None):
        if self.editor.doc[part] and not _confirm(
            self, "替换实验模型", "将替换当前模型及其参数。仅保留 ID 和单位兼容的连接。"
            "若更换探针方向，可能同时移除设备图。替换后请逐项核对映射。继续吗？"
        ):
            return
        had_workspace = "workspace" in self.editor.doc
        self.view.flow.focus = None
        self.editor.replace_part(part, data, sheet=sheet)
        self.previous = None
        self.refresh()
        self.message(("设备图已移除，请重新配置。 " if had_workspace and "workspace" not in self.editor.doc else "")
                     + "模型已载入，请核对映射和控制周期。")

    def pick_logic(self):
        path, _ = QFileDialog.getOpenFileName(self, "载入 Logic 离散控制器", "", "逻辑图 (*.logic.json *.json)")
        if not path:
            return
        try:
            data = read_json(path)
            if data.get("schema") != LOGIC_SCHEMA:
                raise ValueError("请选择 Logic v2 离散计算图，需包含采样周期和端口单位。")
            compiler = self._compiler()
            if compiler is not None:
                compiler(data)
                self._replace("logic", data)
        except (ValueError, OSError, ArithmeticError) as exc:
            self.error(exc)

    def pick_circuit(self):
        path, _ = QFileDialog.getOpenFileName(self, "载入电路模型或原理图", "",
                                              "电路 (*.circuit.json *.schematic.json *.json)")
        if not path:
            return
        try:
            data = read_json(path)
            sheet = None
            if data.get("schema") == "vvpulse.schematic/1":
                sheet = Diagram.from_dict(data)
                data = sheet.model()
            compile_circuit(data)
            self._replace("circuit", data, sheet=sheet)
        except (ValueError, OSError, ArithmeticError) as exc:
            self.error(exc)

    def draw_logic(self):
        try:
            request = _host_method(self, "request_capability")
            if not request:
                raise ValueError("当前工作台不支持请求 Logic 编辑器。")
            editor = request("logic", "edit_graph", 1)
            if editor is None:
                return
            data = editor(self, self.editor.logic_for_editing())
            if data is not None:
                if not isinstance(data, dict) or data.get("schema") != LOGIC_SCHEMA:
                    raise ValueError("请在 Logic 中创建 v2 离散计算图。")
                compiler = self._compiler()
                if compiler is not None:
                    compiler(data)
                    self._replace("logic", data)
        except (ValueError, OSError, ArithmeticError) as exc:
            self.error(exc)

    def edit_project(self, owner, project):
        request = _host_method(self, "request_capability")
        if not request:
            raise ValueError("当前工作台不支持请求 Designer。")
        editor = request("designer", "edit_project", 1)
        return editor(owner, project) if editor else None

    def draw_circuit(self):
        from .schematic import SchematicEditor
        try:
            model = self.editor.doc["circuit"]
            circuit = compile_circuit(model) if model else None
            draft = self.editor.schematic()
            sheet = Diagram.from_dict(draft) if draft else None
            editor = SchematicEditor(self, lambda window, _: window.sheet, circuit, sheet=sheet, for_loop=True)
        except ValueError as exc:
            self.error(exc)
            return
        try:
            if editor.exec() and editor.runtime:
                self._replace("circuit", editor.runtime.model(), sheet=editor.runtime)
        finally:
            editor.deleteLater()

    def check(self):
        try:
            data = self.editor.data()
            compiler = self._compiler()
            if compiler is not None:
                plan = compile_loop(data, compiler=compiler)
                self.message(f"校验通过   ·   {plan.control_count:,} 个控制拍   ·   "
                             f"{METHOD_LABELS[plan.method]}   ·   每区间 {plan.substeps} 子步")
                return plan
        except (ValueError, ArithmeticError) as exc:
            self.error(exc)
        return None

    def save(self):
        plan = self.check()
        if plan is None:
            return False
        if plan.workspace and not _confirm(self, "另存实验与设备图", "新文件将包含全部模型、设备名称、布局、"
                                           "连接和信号 ID，不含历史读数。确定写入吗？"):
            return False
        try:
            path = _destination(self, "另存闭环实验", "experiment", ".loop.json")
            if path is None:
                return False
            plan.save(path)
        except (ValueError, OSError) as exc:
            self.error(exc)
            return False
        self.dirty = False
        self.refresh()
        self.message(f"已另存为 {path.name}")
        return True

    def run(self):
        try:
            data = self.editor.data()
            compiler = self._compiler()
            if compiler is not None:
                self.start(partial(_run, data, compiler), "正在校验并计算闭环响应…")
        except ValueError as exc:
            self.error(exc)

    def start(self, job, message):
        cancel = self.cancel_event = Event()
        counter = self.counter = [0, 0]

        def progress(done, total):
            counter[:] = done, total

        self.progress.setRange(0, 0)
        self.cancel.setEnabled(True)
        self.message(message)
        # Only Python objects cross into the worker. Polling coalesces callbacks.
        pool = ThreadPoolExecutor(max_workers=1)
        self.worker = pool.submit(job, cancel=cancel, progress=progress)
        pool.shutdown(wait=False)
        self.refresh()
        self.timer.start(40)

    def cancel_work(self):
        self.cancel_event.set()
        self.cancel.setEnabled(False)
        self.message("正在停止…")

    def stop(self):
        self.timer.stop()
        if self.worker:
            self.cancel_event.set()

    def poll(self):
        if not self.worker:
            return
        if not self.worker.done():
            done, total = self.counter
            if total:
                self.progress.setRange(0, 100)
                self.progress.setValue(100 * done // total)
            return
        self.timer.stop()
        worker, self.worker = self.worker, None
        try:
            result = worker.result()
            if result is None:
                self.message("已导出新文件。")
            elif self.cancel_event.is_set():
                self.message("已停止计算。")
            else:
                previous = self.current or self.previous
                self.current, self.previous = result, None
                self.view.display(self.editor.doc, result, previous)
                self.message(f"合成数据   ·   {len(result.analysis.trace.times_ns):,} 点   ·   "
                             f"{len(result.control_times_ns):,} 拍   ·   " + self.view.plot.help)
        except CancelledError:
            self.message("已停止，未使用部分结果。")
        except Exception as exc:
            self.error(exc)
        self.refresh()

    def configure(self):
        doc = self.editor.doc
        try:
            if not doc["circuit"]:
                raise ValueError("请先添加电路模型。")
            circuit = compile_circuit(doc["circuit"])
            program = None
            if doc["logic"]:
                compiler = self._compiler()
                if compiler is None:
                    return
                program = compiler(doc["logic"])
            embedded = LoopWorkspace.from_dict(doc["workspace"], circuit, program) if "workspace" in doc else None
        except ValueError as exc:
            self.error(exc)
            return
        dialog = BindingDialog(self, None, 0, circuit=circuit, embedded=embedded, program=program,
                               edit_project=self.edit_project)
        try:
            if dialog.exec() and dialog.mapped:
                selection = dialog.mapped
                data = {"project": selection.project.to_dict(), "targets": dict(selection.targets)}
                for key in ("input_targets", "output_targets"):
                    targets = getattr(selection, key)
                    if targets:
                        data[key] = dict(targets)
                self._workspace(data)
        finally:
            dialog.deleteLater()

    def detach(self):
        if _confirm(self, "移除设备图", "从当前实验移除嵌入工程和映射？原工程文件保持不变。"):
            self._workspace(None)

    def _workspace(self, data):
        doc = self.editor.doc
        next_doc = dict(doc)
        if data is None:
            next_doc.pop("workspace", None)
        else:
            next_doc["workspace"] = data
        if self.current:
            # Mapping does not affect the circuit. Validate the new plan and
            # retain the immutable samples, curve comparison and cursor.
            try:
                candidate = self.editor.data()
                candidate.pop("workspace", None)
                if data:
                    candidate["workspace"] = data
                plan = compile_loop(candidate, compiler=self.compiler)
            except ValueError as exc:
                self.error(exc)
                return
            self.current = replace(self.current, plan=plan)
            self.view.model.result = self.current
            self.view.binding = self.current.workspace_binding() if data else None
        self.editor.doc = self.view.doc = next_doc
        self.view.set_device()
        self.dirty = True
        self.refresh()
        self.message("实验设备图已更新。请另存实验以保留改动。")

    def save_project(self):
        try:
            path = _destination(self, "另存供回放使用的设备工程", "devices", ".vvp.json")
            if path is not None:
                with new_file(path, ".vvp.json") as stream:
                    json.dump(self.editor.doc["workspace"]["project"], stream, ensure_ascii=False, allow_nan=False)
                self.message(f"已另存为 {path.name}。可配合回放 CSV 在 Recordings 中打开。")
        except (ValueError, OSError) as exc:
            self.error(exc)

    def export(self, kind):
        try:
            if kind == "record":
                mapping = self.view.binding
                mapping.check_export()
                if not _confirm(self, "导出回放记录", f"将写入 {mapping.sample_count:,} 条合成读数，包含信号 ID、"
                                "采样时间和数值。用 Recordings 打开对应工程和此 CSV 回放。继续吗？"):
                    return
                job = mapping.export
            elif kind == "controls":
                job = self.current.export_controls
            else:
                job = self.current.analysis.export
            path = _destination(self, "导出到新文件", "loop-" + kind, ".csv")
            if path:
                if kind == "record" and not isinstance(mapping, WorkspaceBinding):
                    def export_probes(*, cancel, progress):
                        job(path, cancel=cancel)
                    self.start(export_probes, "正在导出映射的探针记录…")
                else:
                    self.start(partial(job, path), "正在导出合成数据…")
        except (ValueError, OSError) as exc:
            self.error(exc)

    def _handoff(self, runtime):
        if runtime is not None and self.leave():
            self.runtime = runtime
            self.accept()

    def open_frame(self):
        self._handoff(self.current.analysis.runtime_at(self.view.index))

    def open_workspace(self):
        self._handoff(self.view.binding.runtime_at(self.view.index))

    def map_frame(self):
        self._handoff(map_to_project(self, self.current.analysis, self.view.index))

    def reject(self):
        if self.worker:
            self.cancel_work()
            return
        if self.leave():
            super().reject()


def open_loop(parent, *, circuit=None, sheet=None):
    dialog = LoopDialog(parent, circuit=circuit, sheet=sheet)
    try:
        return dialog.runtime if dialog.exec() else None
    finally:
        dialog.stop()
        dialog.deleteLater()
