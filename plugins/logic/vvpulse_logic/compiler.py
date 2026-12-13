"""Compile a closed set of numeric operations into a straight-line slot program."""

from __future__ import annotations

import json
import math
import operator
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

SCHEMA = "vvpulse.logic/1"
MAX_SLOTS = 4096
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
    return parse_json(Path(path).read_text(encoding="utf-8"))


def _number(value: object) -> float:
    if type(value) in (int, float):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError("输入量和常量必须是有限数值")


def _id(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 128:
        raise ValueError("ID 必须为 1 到 128 个可打印字符，且不能全为空白")
    return value


def _names(data: object, field: str) -> tuple[str, ...]:
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_SLOTS:
        raise ValueError(f"{field} 必须是非空 ID 数组，最多 {MAX_SLOTS} 项")
    names = tuple(map(_id, data))
    if len(set(names)) != len(names):
        raise ValueError(f"{field} 中 ID 重复")
    return names


@dataclass(frozen=True, slots=True)
class _Instruction:
    op: str
    left: int = 0
    right: int = 0
    value: float = 0.0


@dataclass(frozen=True, slots=True)
class Program:
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    _code: tuple[_Instruction, ...]
    _results: tuple[int, ...]

    @property
    def slot_count(self) -> int:
        return len(self.inputs) + len(self._code)

    def run(self, values: object) -> dict[str, float]:
        """Evaluate every node once. All mutable state is local to this invocation."""
        if not isinstance(values, dict) or values.keys() != set(self.inputs):
            raise ValueError("输入 JSON 对象的键必须与 inputs 完全一致")
        slots = [_number(values[key]) for key in self.inputs]
        for inst in self._code:
            if inst.op == "const":
                slots.append(inst.value)
                continue
            try:
                value = _OPS[inst.op][0](slots[inst.left], slots[inst.right])
            except ZeroDivisionError as exc:
                raise ValueError(f"槽位 {len(slots)} 除数为零") from exc
            if not math.isfinite(value):
                raise ValueError(f"槽位 {len(slots)} 的计算结果超出有限范围")
            slots.append(value)
        return {name: slots[index] for name, index in zip(self.outputs, self._results, strict=True)}

    def c99(self) -> str:
        """Generate numeric C expressions from validated instructions only."""
        lines = [
            "#include <math.h>",
            "#include <stddef.h>",
            "",
            "int vvpulse_eval(const double *x, size_t nx, double *y, size_t ny)",
            "{",
            f"    if (!x || !y || nx != {len(self.inputs)} || ny != {len(self.outputs)}) return 1;",
            f"    double s[{self.slot_count}];",
            "    for (size_t i = 0; i < nx; ++i) {",
            "        if (!isfinite(x[i])) return 2;",
            "        s[i] = x[i];",
            "    }",
        ]
        for target, inst in enumerate(self._code, start=len(self.inputs)):
            if inst.op == "const":
                expression = inst.value.hex()
            else:
                if inst.op == "div":
                    lines.append(f"    if (s[{inst.right}] == 0.0) return 3;")
                expression = f"s[{inst.left}] {_OPS[inst.op][1]} s[{inst.right}]"
            lines.append(f"    s[{target}] = {expression};")
            lines.append(f"    if (!isfinite(s[{target}])) return 2;")
        for index, slot in enumerate(self._results):
            lines.append(f"    y[{index}] = s[{slot}];")
        return "\n".join([*lines, "    return 0;", "}", ""])


def compile_graph(graph: object) -> Program:
    if not isinstance(graph, dict) or graph.get("schema") != SCHEMA:
        raise ValueError(f"需要计算图格式 {SCHEMA}")
    if graph.keys() != {"schema", "inputs", "nodes", "outputs"}:
        raise ValueError("计算图字段缺失或包含多余字段")
    inputs = _names(graph["inputs"], "inputs")
    outputs = _names(graph["outputs"], "outputs")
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

    # Each operand occurrence contributes one edge, including repeated operands.
    users: dict[str, list[str]] = defaultdict(list)
    pending: dict[str, int] = {}
    ready: deque[str] = deque()
    for name, node in definitions.items():
        op = node.get("op")
        pending[name] = 0
        if op == "const":
            if node.keys() != {"id", "op", "value"}:
                raise ValueError(f"常量 {name!r} 的字段不正确")
        else:
            args = node.get("args")
            if not isinstance(op, str) or op not in _OPS:
                raise ValueError(f"节点 {name!r} 的运算不支持")
            if node.keys() != {"id", "op", "args"} or not isinstance(args, list) or len(args) != 2:
                raise ValueError(f"节点 {name!r} 需要两个操作数")
            for arg in map(_id, args):
                if arg in slots:
                    continue
                if arg not in definitions:
                    raise ValueError(f"未知操作数 {arg!r}")
                users[arg].append(name)
                pending[name] += 1
        if not pending[name]:
            ready.append(name)

    code = []
    while ready:
        name = ready.popleft()
        node = definitions[name]
        if node["op"] == "const":
            inst = _Instruction("const", value=_number(node["value"]))
        else:
            a, b = node["args"]
            inst = _Instruction(node["op"], slots[a], slots[b])
        slots[name] = len(slots)
        code.append(inst)
        for user in users[name]:
            pending[user] -= 1
            if pending[user] == 0:
                ready.append(user)
    if len(code) != len(nodes):
        raise ValueError("计算图存在循环依赖")
    return Program(inputs, outputs, tuple(code), tuple(slots[name] for name in outputs))
