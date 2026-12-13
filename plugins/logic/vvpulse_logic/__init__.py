"""Optional offline arithmetic graph provider."""

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

from .compiler import Program, compile_graph, read_json


def runtime_for(program: Program, values: dict[str, float]) -> Runtime:
    outputs = program.run(values)
    signals = []
    samples = []
    for node, names, data in (("out", program.outputs, outputs), ("in", program.inputs, values)):
        for index, name in enumerate(names):
            key = f"{node}_{index}"
            signals.append(Signal(key, node, name))
            samples.append(Sample(key, data[name], 0))
    project = Project(
        "计算图 · 单次求值",
        (Node("out", "计算结果", 400, 100), Node("in", "输入量", 100, 100)),
        (Link("in", "out", "计算"),),
        tuple(signals),
    )
    runtime = Runtime(project, mode="simulation")
    runtime.apply(samples)
    return runtime


class Logic:
    id = "logic"
    title = "逻辑计算图"
    description = "离线校验算术计算图，输入数值，预览计算结果。"

    def open(self, parent: object) -> Runtime | None:
        from PySide6.QtWidgets import QFileDialog
        from .preview import Preview

        path, _ = QFileDialog.getOpenFileName(
            parent, "选择逻辑计算图", "", "计算图 (*.logic.json *.json)"
        )
        if not path:
            return None
        dialog = Preview(parent, compile_graph(read_json(path)))
        try:
            return dialog.runtime if dialog.exec() else None
        finally:
            dialog.deleteLater()


provider = Logic()
