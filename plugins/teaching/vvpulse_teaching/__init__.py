"""An original, synthetic signal bench. Never opens a hardware connection."""

import csv
import json
from contextlib import ExitStack, contextmanager, suppress
from fractions import Fraction
from math import ceil, cos, exp, sin, sqrt
import os
from pathlib import Path

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

_QUALITY = "simulation_synthetic"


def _pulse(ms: int) -> tuple[float, float]:
    # Analytic response to a 30 ms pulse, with deterministic synthetic ripple.
    drive = 3.0 if ms < 30 else 0.0
    peak = 3.0 * (1 - exp(-min(ms, 30) / 10))
    output = peak * exp(-max(ms - 30, 0) / 10) + 0.01 * sin(ms)
    return drive, output


def export_synthetic(path: Path) -> None:
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("time_s", "input_v", "measured_v", "origin"))
        for ms in range(81):
            writer.writerow((ms / 1000, *_pulse(ms), "synthetic"))


def _values(ms):
    drive, output = _pulse(ms)
    return (drive, 30, True, output, 10, output, 1000, ms)


def bench() -> Runtime:
    project = Project(
        "桌面信号实验台 · 教学合成",
        (
            Node("source", "脉冲源", 110, 240),
            Node("trigger", "触发器", 390, 90),
            Node("filter", "RC 滤波器", 390, 240),
            Node("scope", "示波器", 670, 240),
            Node("logger", "记录仪", 390, 390),
        ),
        (
            Link("source", "filter", "输入"),
            Link("trigger", "source", "触发"),
            Link("filter", "scope", "输出"),
            Link("filter", "logger", "采样"),
        ),
        (
            Signal("input_v", "source", "脉冲电压", "V"),
            Signal("width_ms", "source", "脉宽", "ms"),
            Signal("triggered", "trigger", "已触发"),
            Signal("output_v", "filter", "滤波输出", "V"),
            Signal("tau_ms", "filter", "时间常数", "ms"),
            Signal("channel_v", "scope", "通道 1", "V"),
            Signal("rate_hz", "logger", "采样率", "Hz"),
            Signal("elapsed_ms", "logger", "已记录时长", "ms"),
        ),
    )
    runtime = Runtime(project, mode="simulation")
    runtime.apply(
        Sample(signal.id, value, 10_000_000, _QUALITY)
        for signal, value in zip(project.signals, _values(10), strict=True)
    )
    return runtime


def _save_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def export_project(path: Path) -> None:
    _save_json(path, bench().project.to_dict())


def export_recording(path: Path) -> None:
    signals = bench().project.signals
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("time_ns", "signal", "value", "quality"))
        for ms in range(81):
            for signal, value in zip(signals, _values(ms), strict=True):
                writer.writerow((ms * 1_000_000, signal.id, value, _QUALITY))


def export_circuit(path: Path) -> None:
    _save_json(path, {
        "schema": "vvpulse.circuit/1", "name": "RC 低通", "ground": "0",
        "nodes": ["0", "in", "out"],
        "elements": [
            {"id": "Vs", "kind": "V", "p": "in", "n": "0", "channel": "input_v"},
            {"id": "R1", "kind": "R", "p": "in", "n": "out", "value": 1000},
            {"id": "C1", "kind": "C", "p": "out", "n": "0", "value": 0.00001, "initial": 0},
        ],
        "probes": [
            {"id": "v", "kind": "voltage", "p": "out", "n": "0"},
            {"id": "i", "kind": "current", "element": "R1"},
        ],
    })


def export_logic(path: Path) -> None:
    _save_json(path, {
        "schema": "vvpulse.logic/1",
        "inputs": ["input_v", "output_v", "resistance_ohm"],
        "nodes": [
            {"id": "drop_v", "op": "sub", "args": ["input_v", "output_v"]},
            {"id": "current_a", "op": "div", "args": ["drop_v", "resistance_ohm"]},
        ],
        "outputs": ["drop_v", "current_a"],
    })


def export_inputs(path: Path) -> None:
    drive, output = _pulse(10)
    _save_json(path, {"input_v": drive, "output_v": output, "resistance_ohm": 1000})


_SUPPLY, _RON, _ROFF = 24.0, 0.05, 100_000.0
_L, _C, _LOAD = 1e-3, 100e-6, 2.4


def _buck_model():
    return {
        "schema": "vvpulse.circuit/1", "name": "同步降压 · 合成解析参考", "ground": "gnd",
        "nodes": ["gnd", "vin", "sw", "out"],
        "elements": [
            {"id": "Vin", "kind": "V", "p": "vin", "n": "gnd", "value": _SUPPLY},
            {"id": "High", "kind": "S", "p": "vin", "n": "sw",
             "channel": "gate_high", "ron": _RON, "roff": _ROFF},
            {"id": "Low", "kind": "S", "p": "sw", "n": "gnd",
             "channel": "gate_low", "ron": _RON, "roff": _ROFF},
            {"id": "L", "kind": "L", "p": "sw", "n": "out", "value": _L, "initial": 0},
            {"id": "C", "kind": "C", "p": "out", "n": "gnd", "value": _C, "initial": 0},
            {"id": "R", "kind": "R", "p": "out", "n": "gnd", "value": _LOAD},
        ],
        "probes": [
            {"id": "v", "kind": "voltage", "p": "out", "n": "gnd"},
            {"id": "i", "kind": "current", "element": "L"},
            {"id": "sw_v", "kind": "voltage", "p": "sw", "n": "gnd"},
        ],
    }


def _buck_project():
    return Project(
        "同步降压 · 教学合成",
        (Node("sw", "开关节点", 100, 150, "变换器"),
         Node("L", "电感", 370, 150, "电感"),
         Node("out", "输出负载", 640, 150, "直流")),
        (Link("sw", "L", "输入"), Link("L", "out", "输出")),
        (Signal("sw_v", "sw", "节点电压", "V"),
         Signal("i", "L", "电感电流", "A"),
         Signal("v", "out", "输出电压", "V")),
    )


def _buck_dynamics():
    """Exact state transitions of the teaching circuit under each held gate state."""
    rt = _RON * _ROFF / (_RON + _ROFF)
    # Complementary gates keep Rt fixed. Only the Thevenin voltage changes.
    steady = []
    for lower in (_RON, _ROFF):
        vth = _SUPPLY * lower / (_RON + _ROFF)
        current = vth / (rt + _LOAD)
        steady.append((current, current * _LOAD, vth))
    # For A acting on (iL, vC), exp(A dt) = exp(a dt) [I cos(w dt) + (A-aI) sin(w dt)/w].
    a11, a12, a21, a22 = -rt / _L, -1 / _L, 1 / _C, -1 / (_LOAD * _C)
    a = (a11 + a22) / 2
    w = sqrt(a11 * a22 - a12 * a21 - a * a)

    def transition(ns):
        dt = ns / 1_000_000_000
        envelope = exp(a * dt)
        sine, cosine = envelope * sin(w * dt) / w, envelope * cos(w * dt)
        return cosine + sine * (a11 - a), sine * a12, sine * a21, cosine + sine * (a22 - a)

    return rt, steady, transition


def _buck_rows(reference=None):
    """Analytic transition for this fixed underdamped network, independent of Simulation."""
    rt, steady, transition = _buck_dynamics()
    m11, m12, m21, m22 = transition(1000)
    current = voltage = 0.0
    for us in range(20_001):
        high = int(us % 50 < 25)
        i_eq, v_eq, vth = steady[high]
        if reference is not None:
            # Gate changes affect the switch node immediately. iL and vC are continuous.
            ns = us * 1000
            reference.writerow((ns, "sw_v", vth - rt * current, _QUALITY))
            reference.writerow((ns, "i", current, _QUALITY))
            reference.writerow((ns, "v", voltage, _QUALITY))
        yield f"0.{us:06d}", high, 1 - high, voltage, "synthetic_analytic"
        di, dv = current - i_eq, voltage - v_eq
        current = i_eq + m11 * di + m12 * dv
        voltage = v_eq + m21 * di + m22 * dv


_PERIOD_NS, _STEP_NS, _END_NS = 50_000, 10_000_000, 20_000_000
_KP, _KI_STEP = 0.01, 0.0025
_FIRST_V, _FINAL_V = 8, 12


def control_experiment() -> dict:
    """Build a fresh experiment as data only. Teaching has no other plugin dependencies."""
    circuit = _buck_model()
    circuit["name"] = "同步降压 · 闭环仿真"
    logic = {
        "schema": "vvpulse.logic/2", "name": "离散 PI 调节器", "sample_ns": _PERIOD_NS,
        "inputs": ["target", "sense"], "input_units": {"target": "V", "sense": "V"},
        "nodes": [
            {"id": "error", "op": "sub", "args": ["target", "sense"]},
            {"id": "kp", "op": "const", "value": _KP},
            {"id": "ki_step", "op": "const", "value": _KI_STEP},
            {"id": "p", "op": "mul", "args": ["error", "kp"]},
            {"id": "delta", "op": "mul", "args": ["error", "ki_step"]},
            {"id": "state", "op": "delay", "args": ["limited"], "initial": 0},
            {"id": "next", "op": "add", "args": ["state", "delta"]},
            {"id": "limited", "op": "clamp", "args": ["next"], "min": 0, "max": 1},
            {"id": "sum", "op": "add", "args": ["p", "state"]},
            {"id": "duty", "op": "clamp", "args": ["sum"], "min": 0, "max": 1},
        ],
        "outputs": ["duty"], "output_units": {"duty": "1"},
    }
    project = Project(
        "同步降压 · 闭环教学",
        (Node("ref", "目标设定", 110, 110, "控制器"),
         Node("pi", "PI 调节器", 400, 110, "控制器"),
         Node("sw", "开关节点", 690, 110, "变换器"),
         Node("L", "电感", 690, 300, "电感"),
         Node("out", "输出负载", 400, 300, "直流")),
        (Link("ref", "pi", "给定"), Link("pi", "sw", "PWM"),
         Link("sw", "L", "输入"), Link("L", "out", "输出"), Link("out", "pi", "反馈")),
        (Signal("target", "ref", "目标值", "V"), Signal("duty", "pi", "占空比", "1"),
         Signal("sense", "pi", "采样反馈", "V"), *_buck_project().signals),
    )
    return {
        "schema": "vvpulse.loop/1", "name": "同步降压 · PI 闭环实验",
        "circuit": circuit, "logic": logic,
        "settings": {"duration_ns": _END_NS, "step_ns": 2000, "substeps": 2, "method": "trapezoidal"},
        "inputs": {
            "target": {"initial": float(_FIRST_V), "at_ns": _STEP_NS, "value": float(_FINAL_V)},
            "sense": {"probe": "v"},
        },
        "drives": {"gate_high": {"pwm": "duty", "invert": False},
                   "gate_low": {"pwm": "duty", "invert": True}},
        "workspace": {
            "project": project.to_dict(),
            "targets": {"v": "v", "i": "i", "sw_v": "sw_v"},
            "input_targets": {"target": "target", "sense": "sense"},
            "output_targets": {"duty": "duty"},
        },
    }


def _control_rows():
    """Independent PI recursion and analytic piecewise solution, sampled before switching."""
    _, steady, transition = _buck_dynamics()
    current = voltage = integral = 0.0
    for ns in range(0, _END_NS + 1, _PERIOD_NS):
        yield f"0.{ns:09d}", voltage, current, "synthetic_analytic"
        if ns == _END_NS:
            break
        error = (_FIRST_V if ns < _STEP_NS else _FINAL_V) - voltage
        duty = min(1.0, max(0.0, integral + _KP * error))
        integral = min(1.0, max(0.0, integral + _KI_STEP * error))
        high = ceil(Fraction(str(duty)) * _PERIOD_NS)
        for gate, length in ((1, high), (0, _PERIOD_NS - high)):
            if not length:
                continue
            i_eq, v_eq, _ = steady[gate]
            di, dv = current - i_eq, voltage - v_eq
            m11, m12, m21, m22 = transition(length)
            current = i_eq + m11 * di + m12 * dv
            voltage = v_eq + m21 * di + m22 * dv


@contextmanager
def _new_lab(folder: Path):
    """Keep ownership of created files until every stream has closed successfully."""
    folder.mkdir()
    folder_id = folder.lstat()
    created = []
    complete = False

    def create(name, newline=None):
        if not os.path.samestat(folder_id, folder.lstat()):
            raise OSError("实验目录已变更")
        path = folder / name
        stream = files.enter_context(path.open("x", encoding="utf-8", newline=newline))
        created.append((path, os.fstat(stream.fileno())))
        return stream

    def document(name, content):
        stream = create(name)
        json.dump(content, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")

    try:
        with ExitStack() as files:
            yield document, create
        complete = True
    finally:
        if not complete:
            for path, identity in reversed(created):
                with suppress(OSError):
                    if os.path.samestat(identity, path.lstat()):
                        path.unlink()
            with suppress(OSError):
                if os.path.samestat(folder_id, folder.lstat()):
                    folder.rmdir()  # Only succeeds if no unrelated files remain.


def export_buck(folder: Path) -> None:
    """Export both analysis and replay pairs to a new directory only."""
    with _new_lab(folder) as (document, create):
        document("buck.circuit.json", _buck_model())
        document("buck.vvp.json", _buck_project().to_dict())
        writer = csv.writer(create("buck.csv", newline=""))
        reference = csv.writer(create("buck-reference.csv", newline=""))
        writer.writerow(("time_s", "gate_high", "gate_low", "measured_v", "origin"))
        reference.writerow(("time_ns", "signal", "value", "quality"))
        writer.writerows(_buck_rows(reference))


def export_control(folder: Path) -> None:
    """Export the closed-loop lesson and a separate, synthetic analytic reference."""
    with _new_lab(folder) as (document, create):
        experiment = control_experiment()
        document("buck.loop.json", experiment)
        document("buck.logic.json", experiment["logic"])
        document("buck-inputs.json", {"target": _FIRST_V, "sense": 0})
        document("buck.vvp.json", experiment["workspace"]["project"])
        document("buck.circuit.json", experiment["circuit"])
        check = csv.writer(create("buck-check.csv", newline=""))
        check.writerow(("time_s", "measured_v", "measured_i", "origin"))
        check.writerows(_control_rows())


EXPORTS = (
    ("保存教学工程…", "pulse.vvp.json", export_project,
     "工程只保留结构。要查看各个采样时刻，请同时导出录制长表。"),
    ("导出录制长表…", "synthetic-recording.csv", export_recording,
     "在 Recordings 中依次打开教学工程和录制长表，查看 0 至 80 ms 的 8 个信号。"),
    ("导出合成 CSV…", "synthetic-pulse.csv", export_synthetic,
     "在 Simulation 中用 τ = 0.01 s、初值 0 V 复算，也可以与实验电路配对。"),
    ("导出实验电路…", "pulse.circuit.json", export_circuit,
     "在 Simulation 中加载此电路和合成 CSV，观察输出电压 v 与电阻电流 i。"),
    ("导出计算图…", "pulse.logic.json", export_logic,
     "在 Logic 中打开计算图，再选择配套输入文件，计算 1 kΩ 电阻的压降和电流。"),
    ("导出计算图输入…", "pulse-inputs.json", export_inputs,
     "配合计算图使用。输入取自 10 ms 时刻的教学合成数据，电压单位为 V。"),
)


class Teaching:
    id = "teaching"
    title = "教学实验台"
    description = "自检 RC、RL、LC 与降压解析参考，预览合成结果，导出脉冲滤波、同步降压和 PI 闭环实验。"

    @property
    def panels(self):
        from vvpulse.panel_api import PanelSpec
        from .reference_ui import ReferenceLab
        return {("reference", 1): PanelSpec("教学实验 · 解析参考", ReferenceLab, area="bottom")}

    def open(self, parent: object) -> Runtime | None:
        from shiboken6 import isValid
        current = getattr(parent, "plugin_session", None)
        grant = current() if callable(current) else None
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
            QFrame, QPushButton, QScrollArea, QVBoxLayout, QWidget,
        )

        runtime = bench()
        dialog = QDialog(parent)
        dialog.setObjectName("teachingPreview")

        def live():
            return isValid(dialog) and (grant is None or grant.active)
        sheet = (
            "QDialog#teachingPreview, QWidget#lessons, QScrollArea { background: white; }"
            "QLabel { color: #25435f; font-size: 14px; }"
            "QLabel#lesson { font-size: 16px; font-weight: 600; color: #143652; }"
            "QLabel#guide { background: #eaf5f5; color: #156862; padding: 8px; border-radius: 5px; }"
            "QLabel#status { color: #006d66; font-weight: 600; }"
            "QPushButton, QComboBox { min-height: 23px; padding: 4px 10px; font-size: 13px; }"
            "QPushButton { background: white; border: 1px solid #b8ccd7; border-radius: 5px; color: #17445d; }"
            "QPushButton:hover, QPushButton:focus { background: #e9f6f7; border-color: #56999c; }"
            "QPushButton#primary { color: white; background: #007871; border-color: #007871; }"
            "QPushButton#primary:hover { background: #00665f; }"
        )
        if dialog.palette().window().color().lightness() < 128:
            sheet += (
                "QDialog#teachingPreview, QWidget#lessons, QScrollArea { background: #19293b; }"
                "QLabel, QLabel#lesson { color: #edf5fc; }"
                "QLabel#guide { background: #19434a; color: #65e1cd; }"
                "QLabel#status { color: #65e1cd; }"
                "QPushButton { background: #213549; border-color: #49627b; color: #edf5fc; }"
                "QPushButton:hover, QPushButton:focus { background: #19434a; border-color: #65e1cd; }"
            )
        dialog.setStyleSheet(sheet)
        dialog.setWindowTitle(self.title)
        dialog.setMinimumSize(460, 300)
        available = dialog.screen().availableGeometry()
        dialog.resize(min(632, available.width() - 48), min(478, available.height() - 64))
        outer = QVBoxLayout(dialog)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        panel = QWidget()
        panel.setObjectName("lessons")
        scroll.setWidget(panel)
        outer.addWidget(scroll, 1)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(8)

        def heading(text):
            title = QLabel(text)
            title.setObjectName("lesson")
            title.setWordWrap(True)
            return title

        def note(text):
            paragraph = QLabel(text)
            paragraph.setWordWrap(True)
            layout.addWidget(paragraph)

        layout.addWidget(heading("01    脉冲滤波  ·  10 ms 合成快照"))
        note("点「进入工作台」查看脉冲源和 RC 滤波器。输入为 3 V，经过一个时间常数后，"
             "理想输出约为输入的 63.2%。也可选一种配套文件导出。")
        row = QHBoxLayout()
        formats = QComboBox()
        formats.setAccessibleName("实验文件格式")
        formats.addItems([item[0] for item in EXPORTS])
        row.addWidget(formats, 1)
        save_button = QPushButton("保存到新文件…")
        save_button.setAutoDefault(False)
        row.addWidget(save_button)
        layout.addLayout(row)
        guide = QLabel()
        guide.setObjectName("guide")
        guide.setWordWrap(True)
        layout.addWidget(guide)
        status = QLabel()
        status.setObjectName("status")
        status.setTextFormat(Qt.PlainText)
        status.setWordWrap(True)

        def describe(index):
            guide.setText(EXPORTS[index][3])
            status.clear()

        def save():
            title, default, export, _ = EXPORTS[formats.currentIndex()]
            extension = default[default.index("."):]
            name, _ = QFileDialog.getSaveFileName(dialog, title, default,
                                                  f"实验文件 (*{extension})",
                                                  options=QFileDialog.DontConfirmOverwrite)
            if not name or not live():
                return
            path = Path(name if name.lower().endswith(extension) else name + extension)
            status.clear()
            try:
                export(path)
            except FileExistsError:
                QMessageBox.warning(dialog, "文件已存在", "请为实验文件选择新的文件名。")
            except OSError as exc:
                status.setText(f"保存失败，{exc}")
            else:
                status.setText(f"已保存 {path.name}")

        formats.currentIndexChanged.connect(describe)
        describe(0)
        save_button.clicked.connect(save)

        def save_lab(folder, export, message):
            parent_folder = QFileDialog.getExistingDirectory(dialog, f"选择存放新 {folder} 文件夹的位置")
            if not parent_folder or not live():
                return
            try:
                export(Path(parent_folder) / folder)
            except FileExistsError:
                status.setText(f"{folder} 已存在，请选择其他目录。")
            except OSError:
                status.setText("保存实验失败，请检查目录权限。")
            else:
                status.setText(message)

        def lab(title, action, detail, folder, export, message):
            layout.addSpacing(8)
            line = QHBoxLayout()
            line.addWidget(heading(title), 1)
            button = QPushButton(action)
            button.setAutoDefault(False)
            button.clicked.connect(lambda: save_lab(folder, export, message))
            line.addWidget(button)
            layout.addLayout(line)
            note(detail)

        lab("02    同步降压  ·  固定占空比", "导出同步降压实验…",
            "在 Recordings 依次打开 buck.vvp.json 和 buck-reference.csv，回放合成读数。"
            "在 Simulation 打开 buck.circuit.json 和 buck.csv，对照解析参考。",
            "buck-lab", export_buck, "已保存 buck-lab 中的 4 个文件。可关闭教学实验台，打开录制回放或仿真插件。")
        lab("03    闭环降压  ·  PI 调节", "导出闭环降压实验…",
            "在 Simulation 的闭环实验中打开 buck.loop.json，配合 Logic 运行。"
            "观察目标从 8 V 升至 12 V 后占空比和输出电压的变化，用 buck-check.csv 对照合成解析参考。",
            "buck-control", export_control, "已保存 buck-control 中的 6 个文件。请在闭环实验中打开 buck.loop.json。")
        layout.addStretch()
        outer.addWidget(status)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)

        def reference():
            from .reference_ui import show_reference
            if live():
                show_reference(dialog, grant)

        launch = buttons.addButton("解析参考…", QDialogButtonBox.ActionRole)
        launch.setToolTip("RC、RL、LC 与理想降压课程自检和结果预览")
        launch.setAutoDefault(False)
        launch.clicked.connect(reference)
        buttons.button(QDialogButtonBox.Ok).setText("进入工作台")
        buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        buttons.button(QDialogButtonBox.Ok).setDefault(True)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        outer.addWidget(buttons)
        try:
            return runtime if dialog.exec() and live() else None
        finally:
            if isValid(dialog):
                dialog.deleteLater()


provider = Teaching()
