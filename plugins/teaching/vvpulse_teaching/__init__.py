"""An original, synthetic signal bench. Never opens a hardware connection."""

import csv
import json
from contextlib import ExitStack, suppress
from math import cos, exp, sin, sqrt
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


def _buck_rows(reference=None):
    """Analytic transition for this fixed underdamped network, independent of Simulation."""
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
    dt = 1e-6
    envelope = exp(a * dt)
    sine, cosine = envelope * sin(w * dt) / w, envelope * cos(w * dt)
    m11, m12 = cosine + sine * (a11 - a), sine * a12
    m21, m22 = sine * a21, cosine + sine * (a22 - a)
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


def export_buck(folder: Path) -> None:
    """Export both analysis and replay pairs to a new directory only."""
    folder.mkdir()
    folder_id = folder.lstat()
    created = []
    complete = False

    def create(name, newline=None):
        path = folder / name
        stream = files.enter_context(path.open("x", encoding="utf-8", newline=newline))
        created.append((path, os.fstat(stream.fileno())))
        return stream

    try:
        with ExitStack() as files:
            for name, content in (("buck.circuit.json", _buck_model()),
                                  ("buck.vvp.json", _buck_project().to_dict())):
                stream = create(name)
                json.dump(content, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            writer = csv.writer(create("buck.csv", newline=""))
            reference = csv.writer(create("buck-reference.csv", newline=""))
            writer.writerow(("time_s", "gate_high", "gate_low", "measured_v", "origin"))
            reference.writerow(("time_ns", "signal", "value", "quality"))
            writer.writerows(_buck_rows(reference))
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
    description = "从脉冲滤波实验认识信号流向与采样，或导出同步降压电路和合成解析参考。"

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
            QPushButton, QVBoxLayout,
        )

        runtime = bench()
        dialog = QDialog(parent)
        dialog.setObjectName("teachingPreview")
        dialog.setStyleSheet("QDialog#teachingPreview { background: white; }"
                             "QLabel#guide { background: #eaf5f5; color: #156862; padding: 10px; }")
        dialog.setWindowTitle(self.title)
        dialog.setMinimumWidth(490)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 18, 22, 20)
        layout.setSpacing(12)
        layout.addWidget(QLabel("<h2>脉冲经过滤波器后发生了什么？</h2>"))
        layout.addWidget(QLabel(
            "教学合成数据  ·  10 ms 时刻  ·  离线快照\n\n"
            "1    选择脉冲源，查看触发后的电压和脉宽。\n"
            "2    沿输入连线找到 RC 滤波器。经过一个时间常数，\n"
            "      理想输出约为输入的 63.2%。核对示波器读数。\n"
            "3    在记录仪查看采样率，算一算一个时间常数内有几个采样间隔。"
        ))
        layout.addWidget(QLabel("直接进入工作台即可开始。若要继续实验，可选文件导出。"))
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
            if not name:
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
        layout.addWidget(status)
        layout.addWidget(QLabel("<b>同步降压实验 · 24 V 输入，20 kHz 互补门控</b>"))
        tip = QLabel("导出后在 Recordings 依次选择 buck.vvp.json 和 buck-reference.csv，"
                     "即可回放三个测点的合成读数，无需新建工程。"
                     "在 Simulation 打开 buck.circuit.json 和 buck.csv，可与解析参考对照。")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        buck = QPushButton("导出同步降压实验…")
        buck.setAutoDefault(False)

        def save_buck():
            parent_folder = QFileDialog.getExistingDirectory(dialog, "选择存放新 buck-lab 文件夹的位置")
            if not parent_folder:
                return
            try:
                export_buck(Path(parent_folder) / "buck-lab")
            except FileExistsError:
                status.setText("buck-lab 已存在，请选择其他目录。")
            except OSError:
                status.setText("保存实验失败，请检查目录权限。")
            else:
                status.setText("已保存 buck-lab 中的 4 个文件。可关闭教学实验台，打开录制回放或仿真插件。")

        buck.clicked.connect(save_buck)
        layout.addWidget(buck)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("进入工作台")
        buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        buttons.button(QDialogButtonBox.Ok).setDefault(True)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        try:
            return runtime if dialog.exec() else None
        finally:
            dialog.deleteLater()


provider = Teaching()
