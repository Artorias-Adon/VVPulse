"""Offline sampled-data co-simulation. The caller supplies an approved Logic compiler."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from threading import Event
from typing import Protocol

from .binding import Binding
from .circuit import (MAX_ROWS, MAX_STEPS, MAX_SUBSTEPS, METHODS, Circuit, Trace,
                      _number, _Transient, compile_circuit)
from .circuit_io import Analysis, Record
from .excitation import MAX_INPUT_VALUES
from .loop_io import MAX_FILE_BYTES, check_cancel, new_file, read_json
from .loop_workspace import LoopWorkspace, WorkspaceBinding
from .schematic_model import Diagram

SCHEMA = "vvpulse.loop/1"
LOGIC_SCHEMA = "vvpulse.logic/2"
ORIGIN = "synthetic_loop"
MAX_LOGIC_WORK = 10_000_000
MAX_NS = 2**63 - 1


class _Session(Protocol):
    def step(self, inputs: dict[str, float], /) -> dict[str, float]: ...


class _Program(Protocol):
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    input_units: Mapping[str, str]
    output_units: Mapping[str, str]
    sample_ns: int
    slot_count: int

    def new_session(self) -> _Session: ...


def _header(data: object) -> None:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"闭环实验格式应为 {SCHEMA}")
    fields = {"schema", "name", "circuit", "logic", "settings", "inputs", "drives"}
    if not fields <= data.keys() <= fields | {"workspace", "schematic"}:
        raise ValueError("闭环实验字段缺失或含未知字段")
    name = data["name"]
    if not isinstance(name, str) or not name.strip() or len(name) > 128 or not name.isprintable():
        raise ValueError("实验名称需要 1 至 128 个可打印字符")
    for key in data.keys() - {"schema", "name"}:
        if not isinstance(data[key], dict):
            raise ValueError(f"{key} 必须是内嵌对象")
    if data["circuit"].get("schema") != "vvpulse.circuit/1":
        raise ValueError("需要嵌入 vvpulse.circuit/1 电路")
    if data["logic"].get("schema") != LOGIC_SCHEMA:
        raise ValueError(f"需要嵌入 {LOGIC_SCHEMA} 离散计算图")
    settings = data["settings"]
    if settings.keys() != {"duration_ns", "step_ns", "method", "substeps"}:
        raise ValueError("settings 需要 duration_ns、step_ns、method 和 substeps")
    for key in ("duration_ns", "step_ns"):
        if type(settings[key]) is not int or not 1 <= settings[key] <= MAX_NS:
            raise ValueError(f"{key} 须为正的 64 位有符号整数纳秒")
    if settings["step_ns"] > settings["duration_ns"]:
        raise ValueError("step_ns 不能大于 duration_ns")
    if settings["method"] not in METHODS:
        raise ValueError("积分方法须为 be 或 trapezoidal")
    if type(settings["substeps"]) is not int or not 1 <= settings["substeps"] <= MAX_SUBSTEPS:
        raise ValueError(f"每区间子步数须为 1 至 {MAX_SUBSTEPS} 的整数")


def load_loop(path: str | Path) -> dict:
    """Read a bounded local document without loading or running another plugin."""
    data = read_json(path)
    _header(data)
    return data


def _check_schematic(data: dict, circuit: Circuit) -> None:
    drawn = Diagram.from_dict(data).compile()
    if (drawn.name != circuit.name or drawn.ground != circuit.ground
            or set(drawn.nodes) != set(circuit.nodes)
            or set(drawn.elements) != set(circuit.elements)
            or set(drawn.probes) != set(circuit.probes)):
        raise ValueError("原理图与电路模型不一致，请核对名称、接线、元件参数和探针")


def refresh_schematic(schematic: dict, circuit: dict) -> dict:
    """Apply explicit numeric edits by component ID; never repair a file on load."""
    diagram = Diagram.from_dict(schematic)
    model = compile_circuit(circuit)
    elements = {element.id: element for element in model.elements}
    updated = deepcopy(schematic)
    for part, row in zip(diagram.parts, updated["parts"], strict=True):
        element = elements.get(part.id)
        if not element or part.kind != element.kind or part.channel != element.channel:
            raise ValueError(f"原理图元件 {part.id} 与电路不一致，请重新核对")
        for key in ("value", "initial", "ron", "roff"):
            value = getattr(element, key)
            if value != getattr(part, key):
                row[key] = value
    _check_schematic(updated, model)
    return updated


@dataclass(frozen=True, slots=True)
class _Connections:
    feedback: tuple[tuple[str, str], ...]
    stimuli: tuple[tuple[str, int, float, float], ...]
    initial: tuple[tuple[str, float], ...]
    direct: tuple[tuple[str, str], ...]
    pwm: tuple[tuple[str, tuple[tuple[str, bool], ...]], ...]


@dataclass(frozen=True, slots=True)
class LoopPlan:
    name: str
    circuit: Circuit
    program: _Program
    workspace: LoopWorkspace | None
    duration_ns: int
    step_ns: int
    method: str
    substeps: int
    _connections: _Connections = field(repr=False)
    _row_limit: int = field(repr=False)
    _document: str = field(repr=False)

    @property
    def sample_ns(self) -> int:
        return self.program.sample_ns

    @property
    def control_count(self) -> int:
        return self.duration_ns // self.sample_ns + 1

    def to_dict(self) -> dict:
        """Return a fresh document. Editing it cannot change an ongoing run."""
        return json.loads(self._document)

    def save(self, path: str | Path) -> None:
        with new_file(path, ".loop.json") as stream:
            stream.write(self._document)

    def summary(self) -> dict:
        return {
            "schema": SCHEMA, "name": self.name, "synthetic": True, "origin": ORIGIN,
            "duration_ns": self.duration_ns, "step_ns": self.step_ns,
            "substeps": self.substeps, "method": self.method,
            "sample_ns": self.sample_ns, "control_count": self.control_count,
            "inputs": dict(self.program.input_units), "outputs": dict(self.program.output_units),
            "channels": list(self.circuit.channels),
            "targets": dict(self.workspace.targets) if self.workspace else {},
            "input_targets": dict(self.workspace.input_targets) if self.workspace else {},
            "output_targets": dict(self.workspace.output_targets) if self.workspace else {},
        }


@dataclass(frozen=True, slots=True)
class LoopResult:
    plan: LoopPlan
    analysis: Analysis
    control_times_ns: tuple[int, ...]
    inputs: dict[str, tuple[float, ...]]
    outputs: dict[str, tuple[float, ...]]

    def summary(self) -> dict:
        return {**self.plan.summary(), **self.analysis.summary(),
                "last_outputs": {key: values[-1] for key, values in self.outputs.items()}}

    def workspace_binding(self) -> Binding | WorkspaceBinding:
        workspace = self.plan.workspace
        if workspace is None:
            raise ValueError("实验未嵌入 workspace，请先选择工程和映射")
        probes = workspace.bind(self.analysis)
        controls = tuple((target, series[key])
                         for mapping, series in ((workspace.input_targets, self.inputs),
                                                 (workspace.output_targets, self.outputs))
                         for key, target in mapping.items())
        if not controls:
            return probes
        return WorkspaceBinding(probes, self.control_times_ns, controls)

    def export_controls(self, path: str | Path, *, cancel=None, progress=None) -> None:
        """Export only actual Logic ticks, keeping the left-limit inputs intact."""
        check_cancel(cancel)
        with new_file(path, ".csv") as stream:
            writer = csv.writer(stream)
            writer.writerow(("time_ns", *("input:" + key for key in self.inputs),
                             *("output:" + key for key in self.outputs), "origin"))
            rows = zip(self.control_times_ns, *self.inputs.values(), *self.outputs.values(), strict=True)
            total = len(self.control_times_ns)
            for index, row in enumerate(rows, start=1):
                check_cancel(cancel)
                writer.writerow((*row, ORIGIN))
                if progress and (index % 128 == 0 or index == total):
                    progress(index, total)
            check_cancel(cancel)


def _connections(data: dict, circuit: Circuit, program: _Program) -> _Connections:
    inputs, drives = data["inputs"], data["drives"]
    if inputs.keys() != set(program.inputs):
        raise ValueError("inputs 必须逐一绑定所有 Logic 输入，不能多选或遗漏")
    if drives.keys() != set(circuit.channels):
        raise ValueError("drives 必须逐一绑定所有电路驱动通道，不能多选或遗漏")
    probes = {probe.id: probe.unit for probe in circuit.probes}
    feedback, stimuli = [], []
    for key in program.inputs:
        item = inputs[key]
        if not isinstance(item, dict):
            raise ValueError(f"输入 {key} 需要绑定对象")
        if item.keys() == {"probe"}:
            probe = item["probe"]
            if not isinstance(probe, str) or probe not in probes:
                raise ValueError(f"输入 {key} 引用了不存在的探针")
            if probes[probe] != program.input_units[key]:
                raise ValueError(f"输入 {key} 与探针 {probe} 单位不一致，需要 {program.input_units[key]}")
            feedback.append((key, probe))
        elif item.keys() == {"value"}:
            value = _number(item["value"], key)
            stimuli.append((key, 0, value, value))
        elif item.keys() == {"initial", "at_ns", "value"}:
            at = item["at_ns"]
            if type(at) is not int or not 0 <= at <= data["settings"]["duration_ns"]:
                raise ValueError(f"输入 {key} 的 at_ns 必须是仿真时段内的整数纳秒")
            stimuli.append((key, at, _number(item["initial"], key), _number(item["value"], key)))
        else:
            raise ValueError(f"输入 {key} 需要探针、常量或单次阶跃")

    channel_units = {"S": "1", "V": "V", "I": "A"}
    units = {e.channel: channel_units[e.kind] for e in circuit.elements if e.channel is not None}
    initial, direct, pwm = [], [], {}
    for key, unit in units.items():
        item = drives[key]
        if not isinstance(item, dict):
            raise ValueError(f"驱动 {key} 需要绑定对象")
        value = 0.0
        if item.keys() == {"value"}:
            value = _number(item["value"], key)
            if unit == "1" and value not in (0, 1):
                raise ValueError(f"门控 {key} 只接受数值 0 或 1")
        elif item.keys() in ({"output"}, {"pwm", "invert"}):
            output = item["pwm"] if "pwm" in item else item["output"]
            if not isinstance(output, str) or output not in program.output_units:
                raise ValueError(f"驱动 {key} 引用了不存在的 Logic 输出")
            if unit != program.output_units[output]:
                raise ValueError(f"通道 {key} 与输出 {output} 单位不一致，需要 {unit}")
            if "pwm" in item:
                if unit != "1" or type(item["invert"]) is not bool:
                    raise ValueError(f"PWM 仅用于开关门控，{key} 的 invert 须为布尔值")
                pwm.setdefault(output, []).append((key, item["invert"]))
            else:
                direct.append((key, output))
        else:
            raise ValueError(f"驱动 {key} 需要常量、直接输出或 PWM 绑定")
        initial.append((key, value))
    return _Connections(tuple(feedback), tuple(stimuli), tuple(initial), tuple(direct),
                        tuple((output, tuple(group)) for output, group in pwm.items()))


def compile_loop(data: object, *, compiler: Callable[[dict], _Program]) -> LoopPlan:
    """Validate and freeze a complete experiment; do not import a compiler implicitly."""
    _header(data)
    if not callable(compiler):
        raise ValueError("请先安装并授权支持离散计算图的 Logic 插件")
    circuit = compile_circuit(data["circuit"])
    if "schematic" in data:
        _check_schematic(data["schematic"], circuit)
    program = compiler(data["logic"])
    sample = getattr(program, "sample_ns", None)
    if type(sample) is not int or not 1 <= sample <= MAX_NS or not callable(getattr(program, "new_session", None)):
        raise ValueError(f"需要支持 {LOGIC_SCHEMA} 的 Logic 插件")
    settings = data["settings"]
    duration, step = settings["duration_ns"], settings["step_ns"]
    controls = duration // sample + 1
    if controls * program.slot_count > MAX_LOGIC_WORK:
        raise ValueError(f"控制拍数与槽位数的乘积超过工作量上限 {MAX_LOGIC_WORK}")
    if controls * (len(program.inputs) + len(program.outputs)) > MAX_INPUT_VALUES:
        raise ValueError(f"控制输入和输出合计超过 {MAX_INPUT_VALUES} 个值")
    # Count the union without allocating either grid. PWM edges are data-dependent.
    rows = 1 + duration // step + duration // sample - duration // math.lcm(step, sample)
    if duration % step and duration % sample:
        rows += 1
    limit = min(MAX_ROWS, 1 + MAX_STEPS // settings["substeps"],
                MAX_INPUT_VALUES // max(1, len(circuit.channels)))
    if rows > limit:
        raise ValueError(f"仿真步长、控制拍和终点合并后超过 {limit} 点上限，请缩短时长或减少子步")
    connections = _connections(data, circuit, program)
    workspace = LoopWorkspace.from_dict(data["workspace"], circuit, program) if "workspace" in data else None
    document = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    if len(document.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("实验文件超过 4 MiB")
    return LoopPlan(data["name"], circuit, program, workspace, **settings,
                    _connections=connections, _row_limit=limit, _document=document)


def _set_pwm(groups, outputs, held, period):
    """Schedule falling edges within one period; both polarities use one edge."""
    edges = {}
    for key, group in groups:
        duty = outputs[key]
        if not 0 <= duty <= 1:
            raise ValueError(f"PWM 输出 {key} 占空比必须在 0 至 1 之间")
        for channel, invert in group:
            held[channel] = float((duty > 0) != invert)
        if duty in (0, 1):
            continue
        high = Fraction(str(duty)) * period
        if high < 1 or high > period - 1:
            raise ValueError(f"PWM 输出 {key} 的高低电平各须至少持续 1 ns，恒定占空比可用 0 或 1")
        offset = math.ceil(high)
        previous, channels = edges.setdefault(offset, (duty, []))
        if duty != previous:
            raise ValueError(f"PWM 输出 {key} 与另一边沿落在同一纳秒，请调整采样周期或占空比")
        channels.extend(group)
    return sorted(((offset, channels) for offset, (_, channels) in edges.items()), reverse=True)


def run_loop(plan: LoopPlan, *, cancel: Event | None = None,
             progress: Callable[[int, int], None] | None = None) -> LoopResult:
    """Integrate once, sample left limits at Logic ticks, and record right limits."""
    if not isinstance(plan, LoopPlan):
        raise ValueError("请先编译闭环实验")
    check_cancel(cancel)
    duration = plan.duration_ns
    if progress:
        progress(0, duration)
    check_cancel(cancel)
    circuit, program, wiring = plan.circuit, plan.program, plan._connections
    session = program.new_session()
    inputs = {key: [] for key in program.inputs}
    outputs = {key: [] for key in program.outputs}
    times, ticks = [], []
    probes = {probe.id: [] for probe in circuit.probes}
    held = dict(wiring.initial)
    # A virtual left limit for t=0. All controlled channels (including inverted
    # PWM) start at zero. Only right-limit drives belong in the replay record.
    drives = {channel: [value] for channel, value in held.items()}
    state = _Transient(circuit, drives, plan.substeps, plan.method, cancel)
    state.switch(0)
    for series in drives.values():
        series.clear()
    slots = {key: (p, n) for key, p, n in state.plan.outputs}
    feedback = [(key, *slots[probe]) for key, probe in wiring.feedback]
    columns = tuple(drives.items())

    t = next_tick = 0
    next_grid = plan.step_ns
    edges = []
    while True:
        check_cancel(cancel)
        if len(times) >= plan._row_limit:
            raise ValueError(f"叠加 PWM 边沿后超过 {plan._row_limit} 点上限，请缩短时长或减少子步")
        try:
            if times:
                state.advance(t - times[-1])
            switch = True
            if t == next_tick:
                solution = state.solution
                values = {key: solution[p] - solution[n] for key, p, n in feedback}
                for key, at, before, after in wiring.stimuli:
                    values[key] = before if t < at else after
                result = session.step(values)
                ticks.append(t)
                for key, series in inputs.items():
                    series.append(values[key])
                for key, series in outputs.items():
                    series.append(result[key])
                for channel, key in wiring.direct:
                    held[channel] = result[key]
                if wiring.pwm:
                    edges = _set_pwm(wiring.pwm, result, held, plan.sample_ns)
                next_tick += plan.sample_ns
            elif edges and t == ticks[-1] + edges[-1][0]:
                for channel, invert in edges.pop()[1]:
                    held[channel] = float(invert)
            else:
                switch = False
            for channel, series in columns:
                series.append(held[channel])
            if switch:
                state.switch(len(times))
            state.record(probes)
        except ValueError as exc:
            raise ValueError(f"仿真时刻 {t} ns，{exc}") from exc
        times.append(t)
        if progress and (len(times) % 128 == 0 or t == duration):
            progress(t, duration)
        if t == duration:
            break
        if t == next_grid:
            next_grid += plan.step_ns
        t = min(next_grid, next_tick, duration)
        if edges:
            t = min(t, ticks[-1] + edges[-1][0])

    check_cancel(cancel)
    record = Record(tuple(times), drives, {}, plan.substeps, True, ORIGIN, plan.method)
    trace = Trace(record.times_ns, {k: tuple(v) for k, v in probes.items()}, {}, {})
    analysis = Analysis(circuit, record, trace, plan.substeps, plan.method)
    return LoopResult(plan, analysis, tuple(ticks), {k: tuple(v) for k, v in inputs.items()},
                      {k: tuple(v) for k, v in outputs.items()})
