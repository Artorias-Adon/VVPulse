"""Editable pin graph. Geometry never determines electrical connectivity."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from pathlib import Path

from . import circuit as sim

SCHEMA = "vvpulse.schematic/1"
KINDS = {"R": "电阻", "L": "电感", "C": "电容", "V": "电压源", "I": "电流源", "S": "开关"}
UNITS = {"R": "Ω", "L": "H", "C": "F", "V": "V", "I": "A"}
DEFAULTS = {"R": 1000, "L": .001, "C": .000001, "V": 1, "I": .001}
PREFIX = {"f": -15, "p": -12, "n": -9, "µ": -6, "m": -3, "": 0, "k": 3, "M": 6, "G": 9, "T": 12}
NUMBER = re.compile(
    r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))"
    r"(?:([eE][+-]?[0-9]{1,3})|[ \u00a0\u202f]*([fpnuµμmkMGT]))?"
    r"[ \u00a0\u202f]*([ΩΩHFVA])?"
)


def parse_quantity(text, label="参数", unit=None):
    match = NUMBER.fullmatch(text.strip()) if len(text) <= 64 else None
    if not match:
        suffix = f"，单位应为 {unit} 或省略" if unit else ""
        raise ValueError(f"{label}需填写数值，可加 f、p、n、u、µ、m、k、M、G、T{suffix}")
    base, exponent, prefix, supplied = match.groups()
    if supplied == "Ω":
        supplied = "Ω"
    if supplied and supplied != unit:
        if unit is None:
            raise ValueError(f"{label}不接受单位")
        raise ValueError(f"{label}单位应为 {unit}，收到 {supplied}")
    if prefix in ("u", "μ"):
        prefix = "µ"
    # Parse once after appending the exponent. Avoid double rounding or decimal-context loss.
    value = float(base + (exponent or f"e{PREFIX[prefix or '']}"))
    if not math.isfinite(value) or (value == 0 and Decimal(base) != 0):
        raise ValueError(f"{label}超出浮点数范围")
    return value


def quantity(value, unit=None):
    """With unit for display, without for an editable round-trip literal."""
    number = Decimal(str(value))
    exponent = (number.adjusted() // 3) * 3 if number else 0
    suffix = ""
    if -15 <= exponent <= 12:
        suffix = next(key for key, power in PREFIX.items() if power == exponent)
        text = format(number.scaleb(-exponent).normalize(), "f")
    else:
        text = str(value)
    return f"{text} {suffix}{unit}" if unit else text + suffix


def _layout(circuit):
    """Place shunts below their electrical node and series paths between columns."""
    ground = circuit.ground
    shunts = {node: [] for node in circuit.nodes if node != ground}
    nearby = {node: [] for node in shunts}
    series = []
    for element in circuit.elements:
        if ground in (element.p, element.n):
            shunts[element.n if element.p == ground else element.p].append(element)
        else:
            nearby[element.p].append(element.n)
            nearby[element.n].append(element.p)
            series.append(element)
    ordered = []
    sources = [key for key, branches in shunts.items() if any(e.kind in ("V", "I") for e in branches)]
    frontier = []
    for key in [*sources, *shunts]:
        frontier.append(key)
        while frontier:
            node = frontier.pop(0)
            if node not in ordered:
                ordered.append(node)
                frontier.extend(nearby[node])
    result = {}
    columns = {}
    x = 0
    for node in ordered:
        left = x
        for index, e in enumerate(shunts[node]):
            x = left + 210 * index
            result[e.id] = (x, 0, 1 if e.n == ground else 3)
        columns[node] = left, x
        x += 360
    occupied = []
    for e in series:
        forward = columns[e.p] < columns[e.n]
        a, b = (e.p, e.n) if forward else (e.n, e.p)
        left, right = columns[a][1], columns[b][0]
        y = -92 if ordered.index(b) == ordered.index(a) + 1 else -242
        while any(y == row and left < hi and right > lo for lo, hi, row in occupied):
            y -= 150
        occupied.append((left, right, y))
        result[e.id] = ((left + right) / 2, y, 0 if forward else 2)
    return result


def numbered(prefix, used):
    index = 1
    while prefix + str(index) in used:
        index += 1
    return prefix + str(index)


@dataclass(frozen=True, slots=True)
class Part:
    id: str
    kind: str
    x: float
    y: float
    value: float | None = None
    initial: float = 0.0
    channel: str | None = None
    ron: float | None = None
    roff: float | None = None
    turns: int = 0

    def __post_init__(self):
        sim._id(self.id)
        if not isinstance(self.kind, str) or self.kind not in KINDS:
            raise ValueError("不支持的元件类型")
        if type(self.turns) is not int or self.turns not in range(4):
            raise ValueError("旋转角度无效")
        if any(abs(sim._number(coord, "坐标")) > 1_000_000 for coord in (self.x, self.y)):
            raise ValueError("元件超出绘图范围")
        if sim._number(self.initial, "初值") and self.kind not in ("L", "C"):
            raise ValueError("仅电感和电容支持初值")
        if self.channel is not None and self.kind not in ("V", "I", "S"):
            raise ValueError("只有独立源和开关支持通道")
        if self.channel is not None and self.value is not None:
            raise ValueError("不能同时指定固定值和输入通道")
        if self.kind != "S" and (self.ron is not None or self.roff is not None):
            raise ValueError("只有开关支持导通和关断电阻")
        # Keep component validation identical to the selected solver.
        sim._element(self.id, self.record("p", "n"), ("p", "n"))

    def record(self, p, n):
        row = {"id": self.id, "kind": self.kind, "p": p, "n": n}
        if self.kind == "S":
            row.update(ron=self.ron, roff=self.roff, channel=self.channel)
        elif self.channel is not None:
            row["channel"] = self.channel
        else:
            row["value"] = self.value
        if self.kind in ("L", "C"):
            row["initial"] = self.initial
        return row

    @property
    def pins(self):
        return self.id + ":p", self.id + ":n"


@dataclass(frozen=True, slots=True)
class Diagram:
    name: str = "未命名电路"
    parts: tuple[Part, ...] = ()
    wires: tuple[tuple[str, str], ...] = ()
    ground: str | None = None
    labels: tuple[tuple[str, str], ...] = ()
    probes: tuple[sim.Probe, ...] = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip() or not self.name.isprintable() or len(self.name) > 128:
            raise ValueError("电路名称需要 1 至 128 个可打印字符")
        ids = {part.id for part in self.parts}
        if len(ids) != len(self.parts) or len(ids) > sim.MAX_ELEMENTS:
            raise ValueError(f"元件 ID 不能重复，最多 {sim.MAX_ELEMENTS} 个元件")
        pins = set(self.pins)
        if self.ground is not None and self.ground not in pins:
            raise ValueError("参考地端子不存在")
        seen = set()
        for a, b in self.wires:
            pair = frozenset((a, b))
            if a not in pins or b not in pins or a == b or pair in seen:
                raise ValueError("导线端子不存在、相同或已连接")
            seen.add(pair)
        if len(self.wires) > len(pins) * 2:
            raise ValueError("导线数量超限")
        for pin, name in self.labels:
            if pin not in pins:
                raise ValueError("节点名关联的端子不存在")
            sim._id(name)
        mapping = self.nets()
        for part in self.parts:
            p, n = part.pins
            if mapping[p] == mapping[n]:
                raise ValueError(f"{part.id} 两端不能连接到同一电气节点")
        probes = set()
        for probe in self.probes:
            if sim._id(probe.id) in probes or len(probes) >= sim.MAX_PROBES:
                raise ValueError(f"探针 ID 不能重复，最多 {sim.MAX_PROBES} 个探针")
            probes.add(probe.id)
            if probe.kind == "current":
                if probe.element not in ids or probe.p is not None or probe.n is not None:
                    raise ValueError("电流探针需要已存在的支路")
            elif probe.kind == "voltage":
                if probe.p not in pins or probe.n not in pins or probe.element is not None:
                    raise ValueError("电压探针需要两个有效端子")
                if mapping[probe.p] == mapping[probe.n]:
                    raise ValueError(f"电压探针 {probe.id} 两端同网，请先调整探针")
            else:
                raise ValueError("未知探针类型")

    @property
    def pins(self):
        return tuple(pin for part in self.parts for pin in part.pins)

    def nets(self):
        """Rebuild from explicit wires after every change, including cuts."""
        groups = {pin: pin for pin in self.pins}
        for a, b in self.wires:
            left, right = groups[a], groups[b]
            if left != right:
                for pin, group in groups.items():
                    if group == right:
                        groups[pin] = left
        labels = {}
        for pin, name in self.labels:
            group = groups[pin]
            if group in labels:
                raise ValueError("两个已命名节点相连，请先清除其中一个节点名")
            if name in labels.values():
                raise ValueError("节点名称重复。连接节点请使用导线")
            labels[group] = name
        if self.ground:
            key = groups[self.ground]
            if key not in labels:
                labels[key] = "0" if "0" not in labels.values() else numbered("GND", labels.values())
        used = set(labels.values())
        for group in groups.values():
            if group not in labels:
                labels[group] = numbered("N", used)
                used.add(labels[group])
        return {pin: labels[group] for pin, group in groups.items()}

    def label(self, pin, name):
        mapping = self.nets()
        labels = tuple(pair for pair in self.labels if mapping[pair[0]] != mapping[pin])
        return replace(self, labels=labels + (((pin, name),) if name else ()))

    def add(self, kind, x, y):
        key = numbered(kind, {part.id for part in self.parts})
        if kind == "S":
            part = Part(key, kind, x, y, channel=numbered("gate", {p.channel for p in self.parts}),
                        ron=.01, roff=1e6)
        else:
            part = Part(key, kind, x, y, value=DEFAULTS[kind])
        return replace(self, parts=(*self.parts, part))

    def part(self, key):
        for part in self.parts:
            if part.id == key:
                return part
        raise ValueError("未找到元件")

    def edit(self, original, part):
        before = self.part(original)
        if part.kind != before.kind:
            raise ValueError("不能改变元件类型")
        updated = tuple(part if p.id == original else p for p in self.parts)
        if original == part.id:
            return replace(self, parts=updated)
        rename = dict(zip(before.pins, part.pins))

        def pin(old):
            return rename.get(old, old)

        return replace(
            self, parts=updated, ground=pin(self.ground),
            wires=tuple((pin(a), pin(b)) for a, b in self.wires),
            labels=tuple((pin(a), name) for a, name in self.labels),
            probes=tuple(replace(p, p=pin(p.p), n=pin(p.n),
                                 element=part.id if p.element == original else p.element)
                         for p in self.probes),
        )

    def remove(self, key):
        pins = set(self.part(key).pins)
        return replace(
            self, parts=tuple(p for p in self.parts if p.id != key),
            ground=None if self.ground in pins else self.ground,
            wires=tuple(pair for pair in self.wires if not pins.intersection(pair)),
            labels=tuple(pair for pair in self.labels if pair[0] not in pins),
            probes=tuple(p for p in self.probes
                         if p.element != key and p.p not in pins and p.n not in pins),
        )

    def connect(self, a, b):
        return replace(self, wires=(*self.wires, (a, b)))

    def cut(self, index):
        if not 0 <= index < len(self.wires):
            raise ValueError("导线不存在")
        return replace(self, wires=self.wires[:index] + self.wires[index + 1:])

    def model(self):
        if not self.parts:
            raise ValueError("先选择元件，在画布上单击放置")
        joined = {pin for pair in self.wires for pin in pair}
        dangling = [pin for pin in self.pins if pin not in joined]
        if dangling:
            raise ValueError(f"有 {len(dangling)} 个端子未接线，包括 " + "、".join(dangling[:3]))
        if self.ground is None:
            raise ValueError("请选择「参考地」，再点击基准节点的一个端子")
        if not self.probes:
            raise ValueError("请添加电压或电流探针")
        nets = self.nets()
        elements = [part.record(*(nets[pin] for pin in part.pins)) for part in self.parts]
        probes = []
        for probe in self.probes:
            if probe.kind == "current":
                probes.append({"id": probe.id, "kind": probe.kind, "element": probe.element})
            else:
                probes.append({"id": probe.id, "kind": probe.kind, "p": nets[probe.p], "n": nets[probe.n]})
        # Imported labels are ordered by the model's original node indices.
        nodes = dict.fromkeys(nets[pin] for pin, _ in self.labels)
        nodes.update(dict.fromkeys(nets.values()))
        return {"schema": sim.SCHEMA, "name": self.name, "ground": nets[self.ground],
                "nodes": list(nodes), "elements": elements, "probes": probes}

    def compile(self):
        return sim.compile_circuit(self.model())

    @classmethod
    def from_circuit(cls, circuit):
        parts, wires = [], []
        anchors = {}
        layout = _layout(circuit)
        terminals = {name: [] for name in circuit.nodes}
        for item in circuit.elements:
            x, y, turns = layout[item.id]
            part = Part(item.id, item.kind, x, y,
                        item.value, item.initial, item.channel, getattr(item, "ron", None),
                        getattr(item, "roff", None), turns)
            parts.append(part)
            for pin, name in zip(part.pins, (item.p, item.n)):
                terminals[name].append((x, y, pin))
        for name, points in terminals.items():
            if not points:
                raise ValueError(f"节点 {name} 没有对应端子，无法布局")
            pins = [pin for x, y, pin in sorted(points)]
            anchors[name] = pins[0]
            wires.extend(zip(pins, pins[1:]))
        def attach(probe):
            if probe.kind == "current":
                return probe
            for branch in circuit.elements:
                if {branch.p, branch.n} == {probe.p, probe.n}:
                    direct = branch.p == probe.p
                    return replace(probe, p=branch.id + (":p" if direct else ":n"),
                                   n=branch.id + (":n" if direct else ":p"))
            return replace(probe, p=anchors[probe.p], n=anchors[probe.n])

        probes = tuple(map(attach, circuit.probes))
        return cls(circuit.name, tuple(parts), tuple(wires), anchors[circuit.ground],
                   tuple((pin, name) for name, pin in anchors.items()), probes)

    @classmethod
    def load(cls, path):
        with Path(path).open("rb") as reader:
            data = reader.read(sim.MAX_FILE_BYTES + 1)
        if len(data) > sim.MAX_FILE_BYTES:
            raise ValueError("文件超过 1 MiB")
        try:
            obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=sim._unique)
        except RecursionError as exc:
            raise ValueError("原理图 JSON 嵌套过深") from exc
        if isinstance(obj, dict) and obj.get("schema") == sim.SCHEMA:
            return cls.from_circuit(sim.compile_circuit(obj))
        return cls.from_dict(obj)

    @classmethod
    def from_dict(cls, obj: object) -> Diagram:
        """Validate a draft without mutating the caller's JSON document."""
        if (not isinstance(obj, dict) or obj.get("schema") != SCHEMA
                or obj.keys() != {"schema", *cls.__dataclass_fields__}):
            raise ValueError("原理图版本或字段不正确")
        try:
            for field in ("parts", "wires", "labels", "probes"):
                if not isinstance(obj[field], list):
                    raise ValueError(f"{field} 必须为数组")
            for field in ("labels", "wires"):
                if not all(isinstance(pair, list) and len(pair) == 2 for pair in obj[field]):
                    raise ValueError("节点命名或导线格式无效")
            return cls(obj["name"], tuple(Part(**p) for p in obj["parts"]),
                       tuple(map(tuple, obj["wires"])), obj["ground"], tuple(map(tuple, obj["labels"])),
                       tuple(sim.Probe(**p) for p in obj["probes"]))
        except (TypeError, KeyError, RecursionError, OverflowError) as exc:
            raise ValueError("原理图包含未知字段或无效引用") from exc

    def to_dict(self) -> dict:
        """Return ordinary JSON arrays, including the editable wire and pin layout."""
        return {
            "schema": SCHEMA, "name": self.name, "ground": self.ground,
            "parts": [asdict(part) for part in self.parts],
            "wires": [list(pair) for pair in self.wires],
            "labels": [list(pair) for pair in self.labels],
            "probes": [asdict(probe) for probe in self.probes],
        }

    def save(self, path, *, runnable=False):
        if runnable:
            self.compile()
            data = self.model()
        else:
            data = self.to_dict()
        text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if len(text.encode("utf-8")) > sim.MAX_FILE_BYTES:
            raise ValueError("文件超过 1 MiB")
        with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)


class History:
    def __init__(self, initial=None):
        self.current = self.saved = initial or Diagram()
        self.past = []
        self.future = []

    @property
    def dirty(self):
        return self.current != self.saved

    def apply(self, next_state):
        if self.current != next_state:
            self.past.append(self.current)
            del self.past[:-100]
            self.current = next_state
            self.future.clear()

    def undo(self):
        if self.past:
            self.future.append(self.current)
            self.current = self.past.pop()

    def redo(self):
        if self.future:
            self.past.append(self.current)
            self.current = self.future.pop()
