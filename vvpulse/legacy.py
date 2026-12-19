"""One-way VVPhmi conversion. Copy only a short allowlist of structural fields."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from .core import Link, Node, Project, ProjectError, Signal
from .legacy_io import LegacySource, read_legacy
from .project_files import Document

MAX_DEVICES = 2_000
MAX_POINTS = 50_000
MAX_SYMBOLS = 4_000
MAX_LINKS = 8_000
_SENSITIVE = re.compile(
    r"[\\/@:;=<>\[\]]|(?:\d{1,3}\.){3}\d{1,3}|(?:0x[0-9a-f]+|COM\d+)\b|"
    r"password|secret|token|credential|密码|口令|密钥|地址", re.I)
_UNIT = re.compile(
    r"(?:[pnumkMGTµμ]?(?:V|A|W|Hz|Ω|Ohm|F|H|J|N|Pa|K|s|m|g|C|VA|var|Wh|Ah|S|L|rad)|"
    r"°[CF]?|℃|%|‰|rpm|r|h|min|dB|bar|1|伏|安|瓦|欧|赫兹|秒|毫秒|摄氏度|转|分)(?:[²³]|[23])?"
)
OMITTED = ("通信通道、驱动、协议地址和凭据", "写入命令、报警、参数、缩放和历史记录",
           "数组采集和示波器设置", "图元行为、网址、底图、注释及外部附件")


def _rows(data, field, limit):
    rows = data.get(field, [])
    if type(rows) is not list or len(rows) > limit or any(type(row) is not dict for row in rows):
        raise ProjectError(f"旧工程的 {field} 必须是最多 {limit} 项的对象数组")
    return rows


def _key(value, *, required=False):
    if type(value) is not str or not value.strip() or len(value) > 256 or not value.isprintable():
        if required:
            raise ProjectError("设备和点位需要 1 至 256 个可打印字符的名称")
        return ""
    return value.strip()


def _caption(value, default, enabled):
    text = _key(value)
    return text if enabled and text and not _SENSITIVE.search(text) else default


def _unit(value):
    text = _key(value)
    if len(text) <= 24 and all(_UNIT.fullmatch(part) for part in re.split(r"[/·*]", text)):
        return text
    return ""


def _unique_index(pairs):
    mapping = {}
    for key, value in pairs:
        if key:
            mapping[key] = value if key not in mapping else None
    return mapping


def _owner(symbol, devices, points):
    """Never infer a device from artwork, title, address, or an arbitrary URL."""
    refs = set()
    action = symbol.get("action")
    if action in ("device", "point"):
        table = devices if action == "device" else points
        for target in _key(symbol.get("target")).split("|"):
            refs.add(table.get(target.strip()))
    for value in (symbol.get("value_point"), symbol.get("state_point")):
        if value:
            refs.add(points.get(_key(value)))
    for row in _rows(symbol, "values", MAX_POINTS):
        refs.add(points.get(_key(row.get("point"))))
    return refs.pop() if len(refs) == 1 else None


def _coordinate(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _diagram(diagram, devices, points):
    if type(diagram) is not dict:
        raise ProjectError("旧工程的 diagram 应为对象")
    symbols = _rows(diagram, "nodes", MAX_SYMBOLS)
    edges = _rows(diagram, "links", MAX_LINKS)
    lookup = _unique_index((_key(item.get("id")), item) for item in symbols)
    owners = {}
    candidates = defaultdict(set)
    for key, symbol in lookup.items():
        if symbol is None:
            continue
        device = _owner(symbol, devices, points)
        if not device:
            continue
        owners[key] = device
        x, y = symbol.get("x"), symbol.get("y")
        if _coordinate(x) and _coordinate(y):
            candidates[device].add((round(1200*x, 3), round(760*y, 3)))
    positions = {}
    for device, choices in candidates.items():
        if len(choices) != 1:
            continue
        x, y = choices.pop()
        if not any(abs(x-a) < 194 and abs(y-b) < 100 for a, b in positions.values()):
            positions[device] = x, y
    links = {}
    omitted = {"unresolved_links": 0, "same_device_links": 0, "duplicate_links": 0}
    for edge in edges:
        start = owners.get(_key(edge.get("source")))
        end = owners.get(_key(edge.get("target")))
        if not start or not end:
            omitted["unresolved_links"] += 1
        elif start == end:
            omitted["same_device_links"] += 1
        elif (start, end) in links:
            omitted["duplicate_links"] += 1
        else:
            links[start, end] = Link(start, end)
    return positions, tuple(links.values()), len(symbols) - len(owners), omitted


@dataclass(frozen=True, slots=True)
class Migration:
    project: Project
    statistics: dict

    def summary(self):
        return {**self.statistics, "omitted": list(OMITTED)}


def convert(source: LegacySource, *, keep_names=False, keep_units=True) -> Migration:
    raw = source.data
    rows = _rows(raw, "devices", MAX_DEVICES)
    names = [_key(row.get("name"), required=True) for row in rows]
    devices = _unique_index((name, f"d{i}") for i, name in enumerate(names, 1))
    signals = []
    labels = []
    index = []
    seen = Counter()
    total = skipped = lost_units = 0
    for i, (device, name) in enumerate(zip(rows, names), 1):
        identifier = f"d{i}"
        label = _caption(name, f"设备 {i}", keep_names)
        seen[label] += 1
        labels.append(label if seen[label] == 1 else f"{label} ({seen[label]})")
        tags = _rows(device, "points", MAX_POINTS)
        total += len(tags)
        if total > MAX_POINTS:
            raise ProjectError("旧工程点位总数超过 50,000")
        titles = Counter()
        for j, point in enumerate(tags, 1):
            tag = _key(point.get("name"), required=True)
            scalar = point.get("kind", "scalar") == "scalar"
            index.append((name + "." + tag, devices[name] if scalar else None))
            if not scalar:
                skipped += 1
                continue
            unit = _unit(point.get("unit")) if keep_units else ""
            if point.get("unit") and not unit:
                lost_units += 1
            title = _caption(point.get("label") or tag, f"信号 {j}", keep_names)
            titles[title] += 1
            if titles[title] > 1:
                title += f" ({titles[title]})"
            signals.append(Signal(f"{identifier}.s{j}", identifier, title, unit))
    points = _unique_index(index)
    diagram = raw.get("diagram")
    positions, links, skipped_nodes, omitted = _diagram(
        diagram if diagram is not None else {}, devices, points)
    first_row = max((y for x, y in positions.values()), default=-160) + 160
    columns = min(12, max(1, math.ceil(math.sqrt(len(labels)))))
    nodes = []
    n = 0
    for i, label in enumerate(labels, 1):
        identifier = f"d{i}"
        if identifier in positions:
            x, y = positions[identifier]
        else:
            x, y = (n % columns) * 260, first_row + (n // columns) * 155
            n += 1
        nodes.append(Node(identifier, label, x, y))
    title = _caption(raw.get("name"), "迁移的离线工程", keep_names)
    project = Project(title, tuple(nodes), links, tuple(signals))
    Document(project).encode()  # Accept only graphs the user can actually save.
    return Migration(project, {
        "devices": len(nodes), "signals": len(signals), "links": len(links), "placed": len(positions),
        "duplicate_device_names": len(names) - len(devices), "duplicate_point_ids": len(index) - len(points),
        "skipped_symbols": skipped_nodes, "skipped_links": sum(omitted.values()), **omitted,
        "skipped_points": skipped,
        "omitted_units": lost_units, "skipped_members": source.skipped_members,
        "keep_names": keep_names, "keep_units": keep_units,
    })
