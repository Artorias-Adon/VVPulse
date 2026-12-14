"""Piecewise linear circuits with sampled drives, switches and explicit initial states."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import CancelledError
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Event

from .model import MAX_ROWS

SCHEMA = "vvpulse.circuit/1"
MAX_NODES = 32
MAX_ELEMENTS = 64
MAX_PROBES = 16
MAX_FILE_BYTES = 1024 * 1024
LU_CACHE_SIZE = 12
MAX_SUBSTEPS = 64
MAX_STEPS = 1_000_000
MAX_SWITCH_RATIO = 1e12
METHODS = ("be", "trapezoidal")


@dataclass(frozen=True, slots=True)
class Element:
    id: str
    kind: str
    p: str
    n: str
    value: float | None = None
    channel: str | None = None
    initial: float = 0.0
    ron: float | None = None
    roff: float | None = None


@dataclass(frozen=True, slots=True)
class Probe:
    id: str
    kind: str
    p: str | None = None
    n: str | None = None
    element: str | None = None

    @property
    def unit(self) -> str:
        return "V" if self.kind == "voltage" else "A"


@dataclass(frozen=True, slots=True)
class Circuit:
    name: str
    ground: str
    nodes: tuple[str, ...]
    elements: tuple[Element, ...]
    probes: tuple[Probe, ...]

    @property
    def channels(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(e.channel for e in self.elements if e.channel is not None))

    @property
    def gates(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(e.channel for e in self.elements if e.kind == "S"))


@dataclass(frozen=True, slots=True)
class Trace:
    times_ns: tuple[int, ...]
    values: dict[str, tuple[float, ...]]
    errors: dict[str, tuple[float, ...]]
    rmse: dict[str, float]


def _id(value: object) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 64
            or value[0] in ".-" or not all(c.isalnum() or c in "_.-" for c in value)):
        raise ValueError("ID 需要 1 至 64 个字母、数字、下划线、点或短横线，首字符不能为点或短横线")
    return value


def _number(value: object, label: str) -> float:
    if type(value) in (int, float):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError(f"{label} 需要有限数值")


def _records(obj: object, field: str, maximum: int):
    if not isinstance(obj, list) or not 1 <= len(obj) <= maximum:
        raise ValueError(f"{field} 需要 1 至 {maximum} 项")
    seen = set()
    for row in obj:
        if not isinstance(row, dict):
            raise ValueError(f"{field} 需要对象数组")
        key = _id(row.get("id"))
        if key in seen:
            raise ValueError(f"{field} 的 ID {key} 重复")
        seen.add(key)
        yield key, row


def _terminals(row: dict, nodes: tuple[str, ...]) -> tuple[str, str]:
    p, n = _id(row.get("p")), _id(row.get("n"))
    if p == n or p not in nodes or n not in nodes:
        raise ValueError(f"{row['id']} 必须连接两个不同的已定义节点")
    return p, n


def _channel(value: object) -> str:
    channel = _id(value)
    if channel == "time_s" or channel.startswith("measured_"):
        raise ValueError(f"通道 {channel} 使用了保留列名")
    return channel


def _element(key: str, row: dict, nodes: tuple[str, ...]) -> Element:
    p, n = _terminals(row, nodes)
    kind = row.get("kind")
    base = {"id", "kind", "p", "n"}
    if kind == "S":
        if row.keys() != base | {"channel", "ron", "roff"}:
            raise ValueError(f"开关 {key} 必须指定 channel、ron 和 roff")
        ron = _number(row["ron"], key)
        roff = _number(row["roff"], key)
        if not 0 < ron < roff or roff / ron > MAX_SWITCH_RATIO:
            raise ValueError(f"开关 {key} 要求 0 < ron < roff，且 roff / ron 不超过 1e12")
        return Element(key, kind, p, n, channel=_channel(row["channel"]), ron=ron, roff=roff)
    if kind in ("V", "I"):
        if row.keys() == base | {"channel"}:
            return Element(key, kind, p, n, channel=_channel(row["channel"]))
        if row.keys() == base | {"value"}:
            return Element(key, kind, p, n, value=_number(row["value"], key))
        raise ValueError(f"源 {key} 必须且只能指定 value 或 channel")
    if kind not in ("R", "L", "C"):
        raise ValueError(f"元件 {key} 的类型不支持")
    fields = base | {"value"}
    if kind in ("L", "C") and "initial" in row:
        fields.add("initial")
    if row.keys() != fields:
        raise ValueError(f"元件 {key} 的字段不正确")
    value = _number(row["value"], key)
    if value <= 0:
        raise ValueError(f"元件 {key} 的参数必须为正数")
    return Element(key, kind, p, n, value=value, initial=_number(row.get("initial", 0), key))


def _check_topology(circuit: Circuit) -> None:
    # At the initial instant V and C prescribe voltage, I and L prescribe current.
    groups = {node: node for node in circuit.nodes}

    def join(e: Element) -> bool:
        left, right = groups[e.p], groups[e.n]
        if left == right:
            return False
        for node, group in groups.items():
            if group == right:
                groups[node] = left
        return True

    for e in circuit.elements:
        if e.kind in ("C", "V") and not join(e):
            raise ValueError(f"初始电路奇异，元件 {e.id} 闭合了电容或电压源构成的电压约束回路")
    for e in circuit.elements:
        if e.kind in ("R", "S"):
            join(e)
    floating = [node for node, group in groups.items() if group != groups[circuit.ground]]
    if floating:
        raise ValueError(f"初始电路奇异，节点 {', '.join(floating)} 悬空或只通过电流源、电感与参考地相连")


def compile_circuit(obj: object) -> Circuit:
    """Validate a decoded circuit, including solvability at its initial instant."""
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        raise ValueError(f"电路格式应为 {SCHEMA}")
    if obj.keys() != {"schema", "name", "ground", "nodes", "elements", "probes"}:
        raise ValueError("电路字段缺失或包含未知字段")
    name = obj["name"]
    if not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 128:
        raise ValueError("电路名称需要 1 至 128 个可打印字符")
    if not isinstance(obj["nodes"], list) or not 2 <= len(obj["nodes"]) <= MAX_NODES:
        raise ValueError(f"电路需要 2 至 {MAX_NODES} 个节点，含参考地")
    nodes = tuple(map(_id, obj["nodes"]))
    ground = _id(obj["ground"])
    if ground not in nodes or len(set(nodes)) != len(nodes):
        raise ValueError("节点 ID 必须唯一，且包含参考地")
    elements = tuple(_element(key, row, nodes)
                     for key, row in _records(obj["elements"], "elements", MAX_ELEMENTS))
    branches = {e.id for e in elements}
    probes = []
    for key, row in _records(obj["probes"], "probes", MAX_PROBES):
        if row.get("kind") == "voltage" and row.keys() == {"id", "kind", "p", "n"}:
            probes.append(Probe(key, "voltage", *_terminals(row, nodes)))
        elif row.get("kind") == "current" and row.keys() == {"id", "kind", "element"}:
            element = _id(row["element"])
            if element not in branches:
                raise ValueError(f"电流探针 {key} 引用了未知元件")
            probes.append(Probe(key, "current", element=element))
        else:
            raise ValueError(f"探针 {key} 的类型或字段不正确")
    circuit = Circuit(name, ground, nodes, elements, tuple(probes))
    if set(circuit.gates).intersection(e.channel for e in elements if e.kind in ("V", "I")):
        raise ValueError("开关门控通道不得与电压源或电流源的通道重名")
    voltage_channels = {e.channel for e in elements if e.kind == "V" and e.channel is not None}
    if voltage_channels.intersection(e.channel for e in elements if e.kind == "I"):
        raise ValueError("电压源与电流源不得共用同一驱动通道，请分别提供 V 和 A 的数据列")
    _check_topology(circuit)
    _plan(circuit)
    return circuit


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("电路 JSON 字段重复")
    return result


def load_circuit(path: str | Path) -> Circuit:
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("电路文件超过 1 MiB")
    try:
        return compile_circuit(json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique))
    except RecursionError as exc:
        raise ValueError("电路 JSON 嵌套过深") from exc


_SINGULAR = "电路矩阵奇异或病态，请检查悬空节点、电压约束回路、电流源割集和参数量级"


class _LU:
    """Equilibrate rows and columns, factor with partial pivoting, reuse triangular solves."""

    def __init__(self, matrix: list[list[float]]):
        size = len(matrix)
        scales = [max(map(abs, row)) for row in matrix]
        if not all(scale > 0 and math.isfinite(scale) for scale in scales):
            raise ValueError(_SINGULAR)
        a = [[value / scale for value in row] for scale, row in zip(scales, matrix)]
        self.columns = [max(map(abs, column)) for column in zip(*a)]
        if not all(self.columns):
            raise ValueError(_SINGULAR)
        for row in a:
            for j, scale in enumerate(self.columns):
                row[j] /= scale
        order = list(range(size))
        for k in range(size):
            pivot = max(range(k, size), key=lambda i: abs(a[i][k]))
            a[k], a[pivot] = a[pivot], a[k]
            order[k], order[pivot] = order[pivot], order[k]
            if abs(a[k][k]) <= 1e-13:
                raise ValueError(_SINGULAR)
            upper = [(j, a[k][j]) for j in range(k + 1, size) if a[k][j]]
            for i in range(k + 1, size):
                row = a[i]
                if row[k]:
                    row[k] /= a[k][k]
                    for j, value in upper:
                        row[j] -= row[k] * value
        self.rows = [(i, scales[i]) for i in order]
        self.lower = [[(j, row[j]) for j in range(i) if row[j]] for i, row in enumerate(a)]
        self.upper = [
            (i, a[i][i], [(j, a[i][j]) for j in range(i + 1, size) if a[i][j]])
            for i in reversed(range(size))
        ]

    def solve(self, rhs: list[float]) -> list[float]:
        result = [rhs[i] / scale for i, scale in self.rows]
        for i, terms in enumerate(self.lower):
            value = result[i]
            for j, coefficient in terms:
                value -= coefficient * result[j]
            result[i] = value
        for i, diagonal, terms in self.upper:
            value = result[i]
            for j, coefficient in terms:
                value -= coefficient * result[j]
            result[i] = value / diagonal
        for i, scale in enumerate(self.columns):
            result[i] /= scale
        if not all(map(math.isfinite, result)):
            raise ValueError("电路解超出有限数范围，请检查单位、参数和时间步长")
        result.append(0.0)  # Index -1 always means the explicit reference node.
        return result


class _Plan:
    """Extended MNA with branch currents as unknowns, including capacitor currents."""

    def __init__(self, circuit: Circuit):
        voltages = [node for node in circuit.nodes if node != circuit.ground]
        nodes = {node: i for i, node in enumerate(voltages)}
        nodes[circuit.ground] = -1
        branches = {e.id: i for i, e in enumerate(circuit.elements, start=len(voltages))}
        size = len(voltages) + len(branches)
        a = [[0.0] * size for _ in range(size)]
        rhs = [0.0] * size
        self.dynamic = []
        self.inputs = []
        self.states = []
        self.switches = []
        self.gate_bits = {name: 1 << index for index, name in enumerate(circuit.gates)}
        for e in circuit.elements:
            i = branches[e.id]
            p, n = nodes[e.p], nodes[e.n]
            # KCL at every non-reference node. Positive current flows p -> n.
            for node, sign in ((p, 1.0), (n, -1.0)):
                if node != -1:
                    a[node][i] = sign
                    if e.kind in ("R", "V", "C", "S"):
                        a[i][node] = sign
            if e.kind in ("L", "I"):
                a[i][i] = 1.0
            if e.kind == "R":
                a[i][i] = -e.value
            elif e.kind == "S":
                a[i][i] = -e.roff
                self.switches.append((i, self.gate_bits[e.channel], e.ron))
            elif e.kind in ("V", "I"):
                if e.channel is None:
                    rhs[i] = e.value
                else:
                    self.inputs.append((i, e.channel))
            elif e.kind in ("C", "L"):
                rhs[i] = e.initial
                self.states.append((i, p, n) if e.kind == "C" else (i, i, -1))
                # C's rate depends on its current, L's on the p-to-n voltage.
                self.dynamic.append((i, i, -1, e.value) if e.kind == "C" else (i, p, n, e.value))
        self.outputs = [
            (probe.id, nodes[probe.p], nodes[probe.n]) if probe.kind == "voltage"
            else (probe.id, branches[probe.element], -1)
            for probe in circuit.probes
        ]
        self.matrix = a
        self.rhs = rhs
        # At dt = 0, each C fixes its voltage and each L fixes its current.
        self.initial = _LU(a)

    def factor(self, interval_ns: int, gates: int, substeps: int, trapezoidal: bool = False):
        matrix = [row.copy() for row in self.matrix]
        for slot, bit, ron in self.switches:
            if gates & bit:
                matrix[slot][slot] = -ron
        if not interval_ns:
            return _LU(matrix), ()
        dt = interval_ns / (1_000_000_000 * substeps * (2 if trapezoidal else 1))
        history = []
        for i, p, n, parameter in self.dynamic:
            coefficient = dt / parameter
            if not coefficient or not math.isfinite(coefficient):
                raise ValueError("步长与储能元件参数的比值超出有效范围")
            if p != -1:
                matrix[i][p] = -coefficient
            if n != -1:
                matrix[i][n] = coefficient
            if trapezoidal:
                history.append((i, p, n, coefficient))
        return _LU(matrix), tuple(history)


@lru_cache(maxsize=4)
def _plan(circuit: Circuit) -> _Plan:
    # Cached plans contain no time series, solver history or external callbacks.
    return _Plan(circuit)


def _columns(data, keys, count, *, exact):
    if data is None:
        data = {}
    if not isinstance(data, Mapping) or not set(data).issubset(keys) or (exact and set(data) != keys):
        raise ValueError("驱动列须与电路通道一致，实测列须使用已定义探针 ID")
    result = dict(data)
    for series in result.values():
        if (not isinstance(series, Sequence) or isinstance(series, (str, bytes, bytearray))
                or len(series) != count):
            raise ValueError("各列必须是与采样时间等长的数值序列")
    return result


class _Transient:
    """One run's circuit state. The scheduler owns the clock and drive columns."""

    def __init__(self, circuit: Circuit, inputs, substeps: int, method: str, cancel: Event | None):
        plan = self.plan = _plan(circuit)
        self.substeps = substeps
        self.trapezoidal = method == "trapezoidal"
        self.cancel = cancel
        self.factor = lru_cache(maxsize=LU_CACHE_SIZE)(plan.factor)
        self.rhs = plan.rhs.copy()
        self.drive_slots = [(slot, inputs[key], key) for slot, key in plan.inputs]
        self.gate_slots = [(bit, inputs[key], key) for key, bit in plan.gate_bits.items()]
        self.gates = 0
        self.solution = None

    def advance(self, interval_ns: int) -> None:
        """Integrate the previous right limit up to the next event's left limit."""
        if not self.plan.dynamic:
            return
        rhs, solution = self.rhs, self.solution
        lu, history = self.factor(interval_ns, self.gates, self.substeps, self.trapezoidal)
        for _ in range(self.substeps):
            if self.cancel is not None and self.cancel.is_set():
                raise CancelledError()
            if history:
                # At a switch use the new right limit, never the pre-switch derivative.
                for slot, p, n, coefficient in history:
                    rhs[slot] += coefficient * (solution[p] - solution[n])
                    if not math.isfinite(rhs[slot]):
                        raise ValueError("梯形积分历史项超出有限数范围，请减小步长")
            solution = lu.solve(rhs)
            for slot, p, n in self.plan.states:
                rhs[slot] = solution[p] - solution[n]
                if not math.isfinite(rhs[slot]):
                    raise ValueError("储能状态超出有限数范围")
        self.solution = solution

    def switch(self, index: int) -> None:
        """Apply all changes together, keeping capacitor voltage and inductor current."""
        rhs = self.rhs
        changed = False
        for slot, series, key in self.drive_slots:
            sample = _number(series[index], key)
            changed |= rhs[slot] != sample
            rhs[slot] = sample
        gates = 0
        for bit, series, key in self.gate_slots:
            state = series[index]
            if type(state) not in (bool, int, float) or state not in (0, 1):
                raise ValueError(f"门控通道 {key} 第 {index + 1} 点仅允许布尔值或数值 0、1")
            if state:
                gates |= bit
        if self.solution is None or changed or self.gates != gates:
            self.gates = gates
            instantaneous = self.factor(0, gates, self.substeps)[0] if gates else self.plan.initial
            self.solution = instantaneous.solve(rhs)

    def record(self, outputs) -> None:
        solution = self.solution
        for key, p, n in self.plan.outputs:
            value = solution[p] - solution[n]
            if not math.isfinite(value):
                raise ValueError(f"探针 {key} 的输出超出有限范围")
            outputs[key].append(value)


def simulate(
    circuit: Circuit,
    times_ns: Sequence[int],
    drives: Mapping[str, Sequence[float]] | None = None,
    *,
    measured: Mapping[str, Sequence[float]] | None = None,
    substeps: int = 1,
    method: str = "be",
    cancel: Event | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Trace:
    """Hold left drives through each interval, then report the right limit."""
    if not isinstance(circuit, Circuit):
        raise ValueError("请先编译电路")
    if type(method) is not str or method not in METHODS:
        raise ValueError("积分方法须为 be 或 trapezoidal")
    if not isinstance(times_ns, Sequence) or not 2 <= len(times_ns) <= MAX_ROWS:
        raise ValueError(f"需要 2 至 {MAX_ROWS} 个采样点")
    if type(substeps) is not int or not 1 <= substeps <= MAX_SUBSTEPS:
        raise ValueError(f"每区间子步数须为 1 至 {MAX_SUBSTEPS} 的整数")
    if (len(times_ns) - 1) * substeps > MAX_STEPS:
        raise ValueError(f"积分步数超过 {MAX_STEPS}，请减少子步或缩短记录")
    if cancel is not None and cancel.is_set():
        raise CancelledError()
    times = tuple(times_ns)
    count = len(times)
    previous = -1
    for t in times:
        if type(t) is not int or not previous < t <= 2**63 - 1:
            raise ValueError("采样时间必须是严格递增的非负 64 位有符号整数纳秒")
        previous = t
    inputs = _columns(drives, set(circuit.channels), count, exact=True)
    outputs = {probe.id: [] for probe in circuit.probes}
    observed = _columns(measured, set(outputs), count, exact=False)
    errors = {key: [] for key in observed}
    rmse = {key: 0.0 for key in observed}
    root_count = math.sqrt(count)
    state = _Transient(circuit, inputs, substeps, method, cancel)
    if progress:
        progress(0, count)
    for index, t in enumerate(times):
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        if index:
            state.advance(t - times[index - 1])
        state.switch(index)
        state.record(outputs)
        for key, series in observed.items():
            error = outputs[key][-1] - _number(series[index], key)
            errors[key].append(error)
            rmse[key] = math.hypot(rmse[key], error / root_count)
            if not math.isfinite(rmse[key]):
                raise ValueError(f"探针 {key} 的误差超出有限范围")
        if progress and ((index + 1) % 128 == 0 or index + 1 == count):
            progress(index + 1, count)
    if cancel is not None and cancel.is_set():
        raise CancelledError()
    return Trace(times, {k: tuple(v) for k, v in outputs.items()},
                 {k: tuple(v) for k, v in errors.items()}, rmse)
