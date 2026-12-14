"""Validate an offline graph and lower it to a reusable straight-line slot program."""

from __future__ import annotations

import json
import math
import operator
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

SCHEMA = "vvpulse.logic/1"
DISCRETE = "vvpulse.logic/2"
UNITS = ("V", "A", "1")
MAX_SLOTS = 4096
MAX_SAMPLE_NS = 2**63 - 1
MAX_FILE_BYTES = 16 * 1024 * 1024
_OPS = {
    "add": (operator.add, "+"),
    "sub": (operator.sub, "-"),
    "mul": (operator.mul, "*"),
    "div": (operator.truediv, "/"),
}


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("JSON 字段重复")
    return result


def parse_json(text: str) -> object:
    try:
        return json.loads(text, object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("JSON 嵌套过深") from exc


def read_json(path: str | Path) -> object:
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("JSON 文件不能超过 16 MiB")
    return parse_json(data.decode("utf-8"))


def export_c99(program: Program, destination: Path) -> None:
    if destination.suffix.lower() != ".c":
        raise ValueError("请指定新的 .c 文件")
    source = program.c99()
    with destination.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(source)


def _number(value: object) -> float:
    if type(value) in (int, float):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError("需要有限数值")


def _id(value: object) -> str:
    if not isinstance(value, str) or len(value) > 128 or not value.strip() or not value.isprintable():
        raise ValueError("ID 必须为 1 到 128 个可打印字符，且不能全为空白")
    return value


def _names(data: object, field: str) -> tuple[str, ...]:
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_SLOTS:
        raise ValueError(f"{field} 必须是非空 ID 数组，最多 {MAX_SLOTS} 项")
    names = tuple(map(_id, data))
    if len(set(names)) != len(names):
        raise ValueError(f"{field} 中 ID 重复")
    return names


def _units(data: object, names: tuple[str, ...], field: str) -> Mapping[str, str]:
    if not isinstance(data, dict) or data.keys() != set(names):
        raise ValueError(f"{field} 须为对象且与对应端口的 ID 完全一致")
    for name in names:
        if data[name] not in UNITS:
            raise ValueError(f"{field} 中 {name!r} 的单位须为 V、A 或 1")
    return MappingProxyType(dict(data))


@dataclass(frozen=True, slots=True)
class _Instruction:
    op: str
    left: int = 0
    right: int = 0
    value: float = 0.0
    upper: float = 0.0


@dataclass(frozen=True, slots=True)
class Program:
    schema: str
    name: str | None
    sample_ns: int | None
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    input_units: Mapping[str, str] = field(hash=False)
    output_units: Mapping[str, str] = field(hash=False)
    _names: tuple[str, ...]
    _code: tuple[_Instruction, ...]
    _results: tuple[int, ...]

    @property
    def slot_count(self) -> int:
        return len(self._names)

    def new_session(self) -> Session:
        return Session(self)

    def run(self, values: object) -> dict[str, float]:
        """Start from initial conditions each time, including for discrete graphs."""
        return self._evaluate(values, [0.0] * self.slot_count, None)

    def _evaluate(self, values, slots, previous):
        if not isinstance(values, dict) or len(values) != len(self.inputs):
            raise ValueError("输入 JSON 对象的键必须与 inputs 完全一致")
        for i, name in enumerate(self.inputs):
            try:
                slots[i] = _number(values[name])
            except KeyError as exc:
                raise ValueError(f"缺少输入 {name!r}") from exc
            except ValueError as exc:
                raise ValueError(f"输入 {name!r} 需要有限数值") from exc

        for i, inst in enumerate(self._code, len(self.inputs)):
            op = inst.op
            if op == "const":
                slots[i] = inst.value
            elif op == "delay":
                slots[i] = inst.value if previous is None else previous[inst.left]
            elif op == "clamp":
                x = slots[inst.left]
                slots[i] = inst.value if x < inst.value else inst.upper if x > inst.upper else x
            else:
                try:
                    result = _OPS[op][0](slots[inst.left], slots[inst.right])
                except ZeroDivisionError as exc:
                    raise ValueError(f"节点 {self._names[i]!r} 除数为零") from exc
                if not math.isfinite(result):
                    raise ValueError(f"节点 {self._names[i]!r} 的计算结果超出有限范围")
                slots[i] = result
        return {name: slots[i] for name, i in zip(self.outputs, self._results, strict=True)}

    def c99(self) -> str:
        """Use only validated numeric literals, indices and fixed operation names."""
        lines = ["#include <math.h>", "#include <stddef.h>", ""]
        delays = [inst for inst in self._code if inst.op == "delay"]
        signature = "const double *x, size_t nx, double *y, size_t ny"
        if self.schema == DISCRETE:
            lines.extend([
                f"#define VVPULSE_SAMPLE_NS {self.sample_ns}LL",
                f"typedef struct {{ double z[{max(1, len(delays))}]; }} vvpulse_state;",
                "",
                "int vvpulse_reset(vvpulse_state *state)",
                "{",
                "    if (!state) return 1;",
            ])
            for i, inst in enumerate(delays):
                lines.append(f"    state->z[{i}] = {inst.value.hex()};")
            if not delays:
                lines.append("    state->z[0] = 0.0;")
            lines.extend([
                "    return 0;", "}", "",
                f"int vvpulse_step(vvpulse_state *state, {signature})",
                "{",
                "    if (!state) return 1;",
            ])
        else:
            lines.extend([f"int vvpulse_eval({signature})", "{"])
        lines.extend([
            f"    if (!x || !y || nx != {len(self.inputs)} || ny != {len(self.outputs)}) return 1;",
            f"    double s[{self.slot_count}];",
            "    for (size_t i = 0; i < nx; ++i) {",
            "        if (!isfinite(x[i])) return 2;",
            "        s[i] = x[i];",
            "    }",
        ])
        delay_index = 0
        for target, inst in enumerate(self._code, start=len(self.inputs)):
            if inst.op == "const":
                expression = inst.value.hex()
            elif inst.op == "delay":
                expression = f"state->z[{delay_index}]"
                delay_index += 1
            elif inst.op == "clamp":
                x, lo, hi = f"s[{inst.left}]", inst.value.hex(), inst.upper.hex()
                expression = f"({x} < {lo}) ? {lo} : (({x} > {hi}) ? {hi} : {x})"
            else:
                if inst.op == "div":
                    lines.append(f"    if (s[{inst.right}] == 0.0) return 3;")
                expression = f"s[{inst.left}] {_OPS[inst.op][1]} s[{inst.right}]"
            lines.append(f"    s[{target}] = {expression};")
            lines.append(f"    if (!isfinite(s[{target}])) return 2;")
        for index, slot in enumerate(self._results):
            lines.append(f"    y[{index}] = s[{slot}];")
        for index, inst in enumerate(delays):
            lines.append(f"    state->z[{index}] = s[{inst.left}];")
        return "\n".join([*lines, "    return 0;", "}", ""])


class Session:
    """One independent time series. Swap buffers only after a successful step."""

    __slots__ = ("_program", "_scratch", "_previous")

    def __init__(self, program: Program):
        self._program = program
        self._scratch = [0.0] * program.slot_count
        self.reset()

    def reset(self) -> None:
        self._previous = None

    def step(self, values: dict[str, float]) -> dict[str, float]:
        result = self._program._evaluate(values, self._scratch, self._previous)
        previous = self._previous if self._previous is not None else [0.0] * self._program.slot_count
        self._previous, self._scratch = self._scratch, previous
        return result

    def snapshot(self) -> dict[str, float]:
        """Copy all inputs and node values for the last successful sample on demand."""
        if self._previous is None:
            return {}
        return dict(zip(self._program._names, self._previous, strict=True))


def _validate_node(node: dict, discrete: bool) -> None:
    op = node.get("op")
    if op == "const":
        if node.keys() != {"id", "op", "value"}:
            raise ValueError("常量需要 value 字段")
        _number(node["value"])
        return
    fields = {"id", "op", "args"}
    count = 2
    if discrete and op == "delay":
        fields.add("initial")
        count = 1
    elif discrete and op == "clamp":
        fields.update(("min", "max"))
        count = 1
    elif not isinstance(op, str) or op not in _OPS:
        raise ValueError("不支持该运算")
    if node.keys() != fields:
        raise ValueError(f"{op} 节点需要字段 {', '.join(sorted(fields))}")
    if not isinstance(node["args"], list) or len(node["args"]) != count:
        raise ValueError(f"{op} 需要 {count} 个操作数")
    if op == "delay":
        _number(node["initial"])
    elif op == "clamp" and _number(node["min"]) > _number(node["max"]):
        raise ValueError("限幅下限 min 不能大于上限 max")


def _instruction(node, slots):
    op = node["op"]
    if op == "const":
        return _Instruction(op, value=float(node["value"]))
    left = slots[node["args"][0]]
    if op == "delay":
        return _Instruction(op, left, value=float(node["initial"]))
    if op == "clamp":
        return _Instruction(op, left, value=float(node["min"]), upper=float(node["max"]))
    return _Instruction(op, left, slots[node["args"][1]])


def compile_graph(graph: object) -> Program:
    if not isinstance(graph, dict) or graph.get("schema") not in (SCHEMA, DISCRETE):
        raise ValueError(f"需要计算图格式 {SCHEMA} 或 {DISCRETE}")
    discrete = graph["schema"] == DISCRETE
    fields = {"schema", "inputs", "nodes", "outputs"}
    if discrete:
        fields.update(("sample_ns", "input_units", "output_units"))
        if "name" in graph:
            fields.add("name")
            try:
                _id(graph["name"])
            except ValueError as exc:
                raise ValueError("name 需要 1 到 128 个可打印字符，且不能全为空白") from exc
    if graph.keys() != fields:
        raise ValueError("计算图字段缺失或包含多余字段")
    inputs = _names(graph["inputs"], "inputs")
    outputs = _names(graph["outputs"], "outputs")
    sample_ns = graph.get("sample_ns")
    input_units = output_units = MappingProxyType({})
    if discrete:
        if type(sample_ns) is not int or not 1 <= sample_ns <= MAX_SAMPLE_NS:
            raise ValueError(f"sample_ns 须为 1 至 {MAX_SAMPLE_NS} 之间的整数纳秒")
        input_units = _units(graph["input_units"], inputs, "input_units")
        output_units = _units(graph["output_units"], outputs, "output_units")
        for name in outputs:
            if name in input_units and input_units[name] != output_units[name]:
                raise ValueError(f"直通端口 {name!r} 的输入和输出单位必须一致")

    nodes = graph["nodes"]
    if not isinstance(nodes, list) or not nodes or len(inputs) + len(nodes) > MAX_SLOTS:
        raise ValueError(f"nodes 必须是非空数组，输入和节点总量不得超过 {MAX_SLOTS}")

    slots = {key: index for index, key in enumerate(inputs)}
    definitions = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("节点必须是 JSON 对象")
        name = _id(node.get("id"))
        if name in definitions or name in slots:
            raise ValueError(f"ID 重复 {name!r}")
        definitions[name] = node
    for name in outputs:
        if name not in definitions and name not in slots:
            raise ValueError(f"未知输出 {name!r}")

    # A delay reads its source from the preceding sample. Validate the reference
    # now, but resolve its slot only after sorting this sample's dependencies.
    users: dict[str, list[str]] = defaultdict(list)
    pending: dict[str, int] = {}
    ready: deque[str] = deque()
    for name, node in definitions.items():
        pending[name] = 0
        try:
            _validate_node(node, discrete)
            for arg in map(_id, node.get("args", ())):
                if arg in slots:
                    continue
                if arg not in definitions:
                    raise ValueError(f"未知操作数 {arg!r}")
                if node["op"] != "delay":
                    users[arg].append(name)
                    pending[name] += 1
        except ValueError as exc:
            raise ValueError(f"节点 {name!r} 的定义有误，{exc}") from exc
        if not pending[name]:
            ready.append(name)

    while ready:
        name = ready.popleft()
        slots[name] = len(slots)
        for user in users[name]:
            pending[user] -= 1
            if pending[user] == 0:
                ready.append(user)
    if len(slots) != len(inputs) + len(nodes):
        # Following unsorted predecessors reaches a node on the actual cycle,
        # even if the first blocked node only depends on it.
        name = next(key for key in definitions if key not in slots)
        visited = set()
        while name not in visited:
            visited.add(name)
            name = next(arg for arg in definitions[name]["args"] if arg not in slots)
        raise ValueError(f"节点 {name!r} 存在循环依赖，同一拍内不能有代数环")
    names = tuple(slots)
    code = tuple(_instruction(definitions[key], slots) for key in names[len(inputs):])
    return Program(graph["schema"], graph.get("name"), sample_ns, inputs, outputs,
                   input_units, output_units, names, code, tuple(slots[key] for key in outputs))
