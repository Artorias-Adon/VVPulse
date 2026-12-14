"""Optional offline arithmetic and sampled-data graph provider."""

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

from .compiler import Program, Session, compile_graph, read_json


def runtime_for(program: Program, values: dict[str, float]) -> Runtime:
    outputs = program.run(values)
    return runtime_at(program, values | outputs, 0)


def runtime_at(program: Program, snapshot: dict[str, float], timestamp_ns: int) -> Runtime:
    """Publish a completed tick, without evaluating the controller again."""
    signals = []
    samples = []
    for node, names, units in (("out", program.outputs, program.output_units),
                               ("in", program.inputs, program.input_units)):
        for index, name in enumerate(names):
            key = f"{node}_{index}"
            signals.append(Signal(key, node, name, units.get(name, "")))
            samples.append(Sample(key, snapshot[name], timestamp_ns))
    project = Project(
        program.name or ("离散控制图" if program.sample_ns else "计算图 · 单次求值"),
        (Node("out", "计算结果", 400, 100), Node("in", "输入量", 100, 100)),
        (Link("in", "out", "计算"),),
        tuple(signals),
    )
    runtime = Runtime(project, mode="simulation")
    runtime.apply(samples)
    return runtime


def edit_graph(parent, graph: dict | None) -> dict | None:
    """Return only an explicitly applied private copy, never a Studio runtime."""
    from .editor import LogicEditor

    dialog = LogicEditor(parent, graph, embedded=True)
    try:
        return dialog.applied_graph if dialog.exec() else None
    finally:
        dialog.deleteLater()


class Logic:
    id = "logic"
    title = "逻辑计算图"
    description = "编辑离散控制图，逐拍查看节点值，或打开已有算术图。"
    capabilities = {("compile_graph", 1): compile_graph, ("edit_graph", 1): edit_graph}

    def open(self, parent: object) -> Runtime | None:
        from .editor import LogicEditor

        dialog = LogicEditor(parent)
        try:
            return dialog.runtime if dialog.exec() else None
        finally:
            dialog.deleteLater()


provider = Logic()
