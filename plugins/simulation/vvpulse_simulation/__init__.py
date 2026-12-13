"""Optional offline analysis of local measurements."""

from pathlib import Path

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

from .model import Trace, read_csv


def runtime_at(trace: Trace, index: int = -1) -> Runtime:
    point = trace.points[index]
    nodes = [Node("input", "输入测量", 110, 90), Node("rc", "RC 低通", 390, 90)]
    links = [Link("input", "rc", "电压")]
    signals = [
        Signal("input_v", "input", "输入", "V"),
        Signal("model_v", "rc", "模型输出", "V"),
        Signal("tau_s", "rc", "时间常数", "s"),
        Signal("initial_v", "rc", "初始电压", "V"),
    ]
    values = [point.reading.input_v, point.model_v, trace.tau_s, trace.points[0].model_v]
    if point.error_v is not None:
        nodes.extend((Node("measured", "输出测量", 670, 240), Node("delta", "偏差", 670, 90)))
        links.extend((Link("rc", "delta", "模型"), Link("measured", "delta", "实测")))
        signals.extend((
            Signal("measured_v", "measured", "输出", "V"),
            Signal("error_v", "delta", "模型 − 实测", "V"),
            Signal("rmse_v", "delta", "全程 RMSE", "V"),
        ))
        values.extend((point.reading.measured_v, point.error_v, trace.rmse_v))
    project = Project("RC 低通 · 离线仿真", tuple(nodes), tuple(links), tuple(signals))
    runtime = Runtime(project, mode="simulation")
    runtime.apply(
        Sample(signal.id, value, point.reading.time_ns)
        for signal, value in zip(signals, values, strict=True)
    )
    return runtime


class Simulation:
    id = "simulation"
    title = "RC 与电路响应分析"
    description = "直接分析 RC 波形，或选用多元件电路模型和本地测量记录。"

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        name, _ = QFileDialog.getOpenFileName(
            parent, "选择 RC 测量 CSV 或电路模型", "",
            "测量或电路 (*.csv *.circuit.json);;RC 测量 (*.csv);;电路模型 (*.circuit.json)",
        )
        if not name:
            return None
        path = Path(name)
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
