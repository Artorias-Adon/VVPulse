"""Optional offline analysis of local measurements."""

from pathlib import Path

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

from .model import Trace, read_csv


def runtime_at(trace: Trace, index: int = -1) -> Runtime:
    point = trace.points[index]
    source = "合成输入" if trace.origin else "输入测量"
    reference = "合成参考" if trace.origin else "实测"
    nodes = [Node("input", source, 110, 90), Node("rc", "RC 低通", 390, 90)]
    links = [Link("input", "rc", "电压")]
    signals = [
        Signal("input_v", "input", "输入", "V"),
        Signal("model_v", "rc", "模型输出", "V"),
        Signal("tau_s", "rc", "设定时间常数", "s"),
        Signal("initial_v", "rc", "设定初始电压", "V"),
    ]
    values = [point.reading.input_v, point.model_v, trace.tau_s, trace.points[0].model_v]
    if point.error_v is not None:
        nodes.extend((Node("measured", "合成参考" if trace.origin else "输出测量", 670, 240),
                      Node("delta", "偏差", 670, 90)))
        links.extend((Link("rc", "delta", "模型"), Link("measured", "delta", reference)))
        signals.extend((
            Signal("measured_v", "measured", "输出", "V"),
            Signal("error_v", "delta", "模型 − " + reference, "V"),
            Signal("rmse_v", "delta", "全程 RMSE", "V"),
        ))
        values.extend((point.reading.measured_v, point.error_v, trace.rmse_v))
    title = "RC 低通 · 合成数据" if trace.origin else "RC 低通 · 离线仿真"
    project = Project(title, tuple(nodes), tuple(links), tuple(signals))
    runtime = Runtime(project, mode="simulation")
    def quality(key):
        if trace.origin:
            return "simulation_synthetic"
        return "good" if key in ("input_v", "measured_v") else "simulation"

    runtime.apply(Sample(signal.id, value, point.reading.time_ns, quality(signal.id))
                  for signal, value in zip(signals, values, strict=True))
    return runtime


class Simulation:
    id = "simulation"
    title = "电路仿真与测量"
    description = "绘制电路、设置激励，结合 Logic 运行闭环实验，或载入测量 CSV 分析 RC 与多元件响应。"

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from .run_config import choose_action

        choice = choose_action(parent)
        if choice == 5:
            from .analysis_ui import open_analysis
            open_analysis(parent)
            return None
        if choice == 4:
            from .loop_ui import open_loop
            return open_loop(parent)
        if choice == 2:
            from .circuit_ui import run_circuit
            from .schematic import edit_circuit
            return edit_circuit(parent, run_circuit)
        if choice == 3:
            from .vvphmi_ui import import_recording
            path = import_recording(parent)
            if path is None:
                return None
        elif choice == 1:
            name, _ = QFileDialog.getOpenFileName(
                parent, "选择 RC 测量 CSV 或电路模型", "",
                "测量或电路 (*.csv *.circuit.json);;RC 测量 (*.csv);;电路模型 (*.circuit.json)",
            )
            if not name:
                return None
            path = Path(name)
        else:
            return None
        if path.name.lower().endswith(".circuit.json"):
            from .circuit_ui import open_circuit
            return open_circuit(parent, path)
        from .preview import Preview

        try:
            rows = read_csv(path)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(parent, "无法载入测量", str(exc))
            return None
        dialog = Preview(parent, path, rows)
        try:
            if dialog.exec():
                return runtime_at(dialog.trace, dialog.selected_index())
            return None
        finally:
            dialog.deleteLater()


provider = Simulation()
