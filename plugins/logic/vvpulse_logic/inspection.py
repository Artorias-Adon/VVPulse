"""Read-only offline diagnostics for the existing /2 graph and series formats."""

from __future__ import annotations

from concurrent.futures import CancelledError
from dataclasses import dataclass
import json
from pathlib import Path
from threading import Event
from time import sleep

from .compiler import DISCRETE, MAX_FILE_BYTES, Program, _unique, compile_graph
from .delay_trace import delay_trace
from .unit_check import unit_check

_DIMENSIONS = {"V": (1, 0, 0), "A": (0, 1, 0), "1": (0, 0, 0)}
_BOUNDARIES = {"const": "常量未声明量纲", "delay": "延时跨拍", "clamp": "限幅不在四则规则内"}
Number = int | float
# On Windows sleep(0) can immediately reacquire the GIL. A small nonzero
# worker-only pause gives the UI a chance to dispatch paint and stop events.
_YIELD_SECONDS = 0.0001


@dataclass(frozen=True, slots=True)
class Advice:
    key: str
    op: str
    dimension: tuple[int, int, int] | None
    output_unit: str | None
    note: str
    conflict: bool = False


@dataclass(frozen=True, slots=True)
class Loop:
    driver: str
    gain: Number
    lower: Number
    upper: Number
    initial: Number


def _loop(key, nodes, inputs):
    """Match by exact edges only. Keep original numbers before binary64 lowering."""
    delay = nodes[key]
    limit = nodes.get(delay["args"][0])
    if not limit or limit["op"] != "clamp":
        return None
    total = nodes.get(limit["args"][0])
    if not total or total["op"] != "add" or key not in total["args"]:
        return None
    a, b = total["args"]
    driver, gain = (b if a == key else a), 1
    if driver not in inputs:
        product = nodes.get(driver)
        if not product or product["op"] != "mul":
            return None
        a, b = product["args"]
        driver, factor = (a, b) if a in inputs else (b, a)
        if driver not in inputs or nodes.get(factor, {}).get("op") != "const":
            return None
        gain = nodes[factor]["value"]
    return Loop(driver, gain, limit["min"], limit["max"], delay["initial"])


def _advice(program, nodes):
    # Reuse the compiler's same-tick topological order, including forward edges.
    # Each fully specified operation is a separate, atomic L01 request. A conflict
    # does not hide independent branches or provide a guessed unit downstream.
    known = unit_check([(key, "input", _DIMENSIONS[unit], None)
                        for key, unit in program.input_units.items()])
    for key in program._names:
        unit = program.output_units.get(key)
        if key in program.input_units:
            yield Advice(key, "input", known[key], unit, "输入声明 " + program.input_units[key])
            continue
        node = nodes[key]
        op = node["op"]
        if op in _BOUNDARIES:
            yield Advice(key, op, None, unit, _BOUNDARIES[op])
            continue
        left, right = node["args"]
        if left not in known or right not in known:
            yield Advice(key, op, None, unit, "上游量纲未确定")
            continue
        request = [(k, "input", known[k], None) for k in dict.fromkeys((left, right))]
        try:
            dim = unit_check([*request, (key, op, left, right)])[key]
        except ValueError:
            if op not in ("add", "sub") or known[left] == known[right]:
                raise
            yield Advice(key, op, None, unit, f"需同维，{left!r} 与 {right!r} 量纲不同", True)
            continue
        known[key] = dim
        mismatch = unit is not None and _DIMENSIONS[unit] != dim
        yield Advice(key, op, dim, unit, "与输出声明不符" if mismatch else "四则推导", mismatch)


@dataclass(frozen=True, slots=True)
class Inspection:
    program: Program
    advice: tuple[Advice, ...]
    delays: dict[str, str]
    loops: dict[str, Loop]


def inspect_graph(graph: dict) -> Inspection:
    """Validate structure with Logic, then return suggestions without running it."""
    program = compile_graph(graph)
    if program.schema != DISCRETE:
        raise ValueError("离线诊断需要 vvpulse.logic/2 离散图")
    nodes = {node["id"]: node for node in graph["nodes"]}
    delays = {key: node["args"][0] for key, node in nodes.items() if node["op"] == "delay"}
    loops = {}
    for key in delays:
        match = _loop(key, nodes, program.input_units)
        if match is not None:
            loops[key] = match
    return Inspection(program, tuple(_advice(program, nodes)), delays, loops)


@dataclass(frozen=True, slots=True)
class Trace:
    """One selected slot across a fresh session. Reference holds n old states plus the tail."""

    key: str
    period_ns: int
    values: tuple[float, ...]
    updates: tuple[float, ...]
    inputs: tuple[Number, ...]
    reference: tuple[Number, ...]
    differences: int
    first_difference: int | None

    def differs(self, index: int) -> bool:
        return bool(self.reference) and (
            self.values[index] != self.reference[index]
            or self.updates[index] != self.reference[index + 1]
        )


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise CancelledError()


def _reference(loop, values, cancel):
    args = loop.gain, loop.lower, loop.upper
    result = []
    try:
        _, state = delay_trace((), *args, loop.initial)
    except ValueError as exc:
        raise ValueError(f"L02 参数有误，{exc}") from None
    # Use the signed continuation contract. Never round integer states between chunks.
    for start in range(0, len(values), 256):
        _check_cancel(cancel)
        chunk = values[start:start + 256]
        try:
            old, state = delay_trace(chunk, *args, state)
        except ValueError:
            # Replay only the failed chunk to name the exact tick, with no partial return.
            for tick, value in enumerate(chunk, start + 1):
                try:
                    _, state = delay_trace((value,), *args, state)
                except ValueError as exc:
                    raise ValueError(f"第 {tick} 拍 L02 失败，{exc}") from None
            raise
        result.extend(old)
    result.append(state)
    return tuple(result)


def preview(info: Inspection, key: str, rows: object, cancel: Event | None = None) -> Trace:
    """Run one complete series, always from initial conditions, without publishing."""
    _check_cancel(cancel)
    program = info.program
    if key not in program._names:
        raise ValueError("请选择图中已有的完整 ID")
    if not isinstance(rows, list) or not rows:
        raise ValueError("多拍输入须为非空 JSON 数组，每拍一个输入对象")
    if len(rows) > 100_000 or len(rows) * program.slot_count > 10_000_000:
        raise ValueError("最多 100000 拍，拍数与槽位数乘积不能超过 10000000")
    session = program.new_session()
    source = info.delays.get(key)
    loop = info.loops.get(key)
    values, updates, inputs = [], [], []
    # Bound GIL contention with Qt's paint and destruction callbacks even on
    # wide graphs. The worker yields locally, never changing process settings.
    interval = max(1, min(1024, 16384 // program.slot_count))
    for tick, row in enumerate(rows, 1):
        if cancel is not None and tick % interval == 0:
            sleep(_YIELD_SECONDS)
        _check_cancel(cancel)
        try:
            if not isinstance(row, dict):
                raise ValueError("请提供输入对象")
            for name in program.inputs:
                if name not in row:
                    raise ValueError(f"缺少输入 {name!r}，请按原始 ID 补齐")
                if type(row[name]) is bool:
                    raise ValueError(f"输入 {name!r} 为布尔值，请改用有限数字")
                if type(row[name]) not in (int, float):
                    raise ValueError(f"输入 {name!r} 应为有限数字，不能填空值、字符串或样本对象")
            if len(row) != len(program.inputs):
                raise ValueError("存在额外字段，只接受图中输入 ID，不接收时间或质量元数据")
            session.step(row)
        except ValueError as exc:
            raise ValueError(f"第 {tick} 拍失败，{exc}") from None
        snapshot = session.snapshot()
        values.append(snapshot[key])
        if source is not None:
            updates.append(snapshot[source])
        if loop is not None:
            inputs.append(row[loop.driver])

    reference = _reference(loop, inputs, cancel) if loop else ()
    count, first = 0, None
    if reference:
        for i, value in enumerate(values):
            if i % 256 == 0:
                _check_cancel(cancel)
            if value != reference[i] or updates[i] != reference[i + 1]:
                count += 1
                if first is None:
                    first = i + 1
    _check_cancel(cancel)
    return Trace(key, program.sample_ns, tuple(values), tuple(updates), tuple(inputs),
                 reference, count, first)


def _read_series(source, cancel):
    # Preserve the compiler's bounded UTF-8 JSON and duplicate-key checks.
    # A large array can otherwise run to completion before noticing stop.
    with source.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    _check_cancel(cancel)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("JSON 文件不能超过 16 MiB")

    count = 0

    def row(items):
        nonlocal count
        count += 1
        if count % 4096 == 0:
            sleep(_YIELD_SECONDS)
            _check_cancel(cancel)
        return _unique(items)

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=row)
    except RecursionError as exc:
        raise ValueError("JSON 嵌套过深") from exc
    except UnicodeError:
        raise ValueError("多拍文件须为 UTF-8 文本") from None


def preview_file(info: Inspection, key: str, path: str, cancel: Event) -> Trace:
    """Read only an explicitly selected local series file in the worker."""
    _check_cancel(cancel)
    source = Path(path)
    if source.drive.startswith("\\\\") or not source.is_file():
        raise ValueError("请选择本地普通 JSON 文件")
    rows = _read_series(source, cancel)
    return preview(info, key, rows, cancel)
