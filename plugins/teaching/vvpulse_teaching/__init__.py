"""An original, synthetic signal bench. Never opens a hardware connection."""

import csv
from math import exp, sin
from pathlib import Path

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal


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
            Signal("tau_ms", "filter", "时间常数", "ms"),
            Signal("output_v", "filter", "滤波输出", "V"),
            Signal("channel_v", "scope", "通道 1", "V"),
            Signal("rate_hz", "logger", "采样率", "Hz"),
            Signal("elapsed_ms", "logger", "已记录时长", "ms"),
        ),
    )
    runtime = Runtime(project, mode="simulation")
    drive, output = _pulse(10)
    values = (drive, 30, True, 10, output, output, 1000, 10)
    runtime.apply(
        Sample(signal.id, value, 10_000_000)
        for signal, value in zip(project.signals, values, strict=True)
    )
    return runtime


class Teaching:
    id = "teaching"
    title = "教学实验台"
    description = "通过五台虚拟设备认识信号流向、滤波和采样。可导出合成波形。"

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtWidgets import (
            QDialog, QDialogButtonBox, QFileDialog, QLabel, QMessageBox,
            QPushButton, QVBoxLayout,
        )

        runtime = bench()
        dialog = QDialog(parent)
        dialog.setObjectName("teachingPreview")
        dialog.setStyleSheet("QDialog#teachingPreview { background: white; }")
        dialog.setWindowTitle(self.title)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("<h2>脉冲经过滤波器后发生了什么？</h2>"))
        layout.addWidget(QLabel(
            "教学合成数据  ·  10 ms 时刻  ·  离线快照\n\n"
            "1    选择脉冲源，查看触发后的电压和脉宽。\n"
            "2    沿输入连线找到 RC 滤波器。经过一个时间常数，\n"
            "      理想输出约为输入的 63.2%。核对示波器读数。\n"
            "3    在记录仪查看采样率，算一算一个时间常数内有几个采样间隔。\n\n"
            "保存工程只保留连接和信号定义。合成 CSV 可在仿真插件中\n"
            "使用 τ = 0.01 s、初值 0 V 复算，观察叠加纹波造成的偏差。"
        ))
        status = QLabel()

        def save(csv_file: bool) -> None:
            default, pattern = (
                ("synthetic-pulse.csv", "CSV (*.csv)") if csv_file
                else ("pulse.vvp.json", "VVPulse (*.vvp.json)")
            )
            name, _ = QFileDialog.getSaveFileName(dialog, "保存到新文件", default, pattern)
            if not name:
                return
            try:
                if csv_file:
                    export_synthetic(Path(name))
                else:
                    runtime.project.save(name)
            except FileExistsError:
                QMessageBox.warning(dialog, "文件已存在", "请为合成数据选择新的文件名。")
            except OSError as exc:
                QMessageBox.warning(dialog, "保存失败", str(exc))
            else:
                status.setText("已导出合成 CSV。" if csv_file else "已保存工程。")

        for label, is_csv in (("保存教学工程…", False), ("导出合成 CSV…", True)):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, flag=is_csv: save(flag))
            layout.addWidget(button)
        layout.addWidget(status)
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
