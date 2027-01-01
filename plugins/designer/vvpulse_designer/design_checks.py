"""Read-only adapters for the four accepted Designer checks. No Qt objects."""

from collections import defaultdict
from concurrent.futures import CancelledError
from dataclasses import dataclass
import json
from math import isfinite

from vvpulse.routing import HALF_H, HALF_W, routes

from .crossings import crossings
from .map_check import map_check
from .overlap import overlap
from .rename_plan import rename_plan

LIMIT = 100_000
BATCH = 256
TEXT_LIMIT = 4 * 1024 * 1024


class CheckError(ValueError):
    """Safe to show in the status area."""


def checkpoint(stop):
    if stop is not None and stop.is_set():
        raise CancelledError


def bounded(size):
    if size > LIMIT:
        raise CheckError("超过 10 万条检查上限，请分图检查。未生成部分结果。")


def _cell(value, width):
    # Exact floor also for negative subnormals and coordinates near a seam.
    n, d = value.as_integer_ratio()
    return n // (d * width)


def device_pairs(nodes, stop=None):
    """Equal-size cards. Translate every rectangle by the same half-size.

    Only adjacent cells can meet. Bound each signed call and remove repeated
    within-cell pairs when testing neighbouring cells together.
    """
    width, height = HALF_W * 2, HALF_H * 2
    cells = defaultdict(list)
    for node in nodes:
        checkpoint(stop)
        key = _cell(node.x, width), _cell(node.y, height)
        group = cells[key]
        group.append((node.id, node.x, node.y, width, height))
        # Every two centres in one half-open cell necessarily overlap.
        bounded(len(group) * (len(group) - 1) // 2)
    pairs = set()
    for (x, y), group in cells.items():
        checkpoint(stop)
        for dx, dy in ((0, 0), (0, 1), (1, -1), (1, 0), (1, 1)):
            other = cells.get((x + dx, y + dy))
            if not other:
                continue
            batch = group if other is group else group + other
            if len(batch) < 2:
                continue
            # Every pair occurs in at least one bounded union of two chunks.
            for i in range(0, len(batch), 96):
                for j in range(i, len(batch), 96):
                    checkpoint(stop)
                    rows = batch[i:i+96]
                    if i != j:
                        rows += batch[j:j+96]
                    pairs.update(overlap(rows))
                    bounded(len(pairs))
    return sorted(pairs)


@dataclass(frozen=True, slots=True)
class Crossing:
    horizontal: tuple[int, int]
    vertical: tuple[int, int]
    point: tuple[float, float]


@dataclass(frozen=True, slots=True)
class RouteIssue:
    wire: int
    segment: int | None
    reason: str

    def message(self):
        part = "" if self.segment is None else f" 第 {self.segment+1} 段"
        return f"连线 {self.wire+1}{part} · {self.reason}"


def _segments(i, path, *, routed):
    """Reject a malformed wire as a unit. Never join across a bad vertex."""
    if not isinstance(path, (tuple, list)) or len(path) < 2:
        return [], (), RouteIssue(i, None, "路径不足两个顶点")
    segments, skipped = [], []
    for j, (a, b) in enumerate(zip(path, path[1:])):
        if not all(isinstance(pt, (tuple, list)) and len(pt) == 2 for pt in (a, b)):
            return [], (), RouteIssue(i, j, "端点格式错误")
        x, y = a
        u, v = b
        if not all(type(t) is int or (type(t) is float and isfinite(t)) for t in (x, y, u, v)):
            return [], (), RouteIssue(i, j, "坐标须为有限数值")
        if x == u and y == v:
            if not routed:
                return [], (), RouteIssue(i, j, "零长线段")
            skipped.append(j)
            continue
        if x != u and y != v:
            return [], (), RouteIssue(i, j, "非正交线段")
        segments.append(((i, j), x, y, u, v))
    if not segments:
        return [], (), RouteIssue(i, None, "整条路径退化为一点")
    return segments, tuple(skipped), None


def wire_hits(paths, stop=None):
    """Strict entry for raw segments. Only RC2-generated paths may repeat vertices."""
    return _intersections(paths, stop, None, None)


def _intersections(paths, stop, issues, omitted):
    """Compress each axis by exact order, then map integer hits back losslessly.

    Paths follow document order. The (link, segment) positions are the only
    stable references within this snapshot, even for identical parallel links.
    """
    points, xs, ys = [], set(), set()
    for i, path in enumerate(paths):
        checkpoint(stop)
        parts, skipped, issue = _segments(i, path, routed=issues is not None)
        if issue:
            if issues is None:
                raise CheckError(issue.message())
            issues.append(issue)
            continue
        if skipped:
            omitted[i] = skipped
        points.extend(parts)
        for _, x, y, u, v in parts:
            xs.update((x, u))
            ys.update((y, v))
    checkpoint(stop)
    xs, ys = sorted(xs), sorted(ys)
    rx = {x: i for i, x in enumerate(xs)}
    ry = {y: i for i, y in enumerate(ys)}
    horizontal, vertical = [], []
    for k, (_, x, y, u, v) in enumerate(points):
        checkpoint(stop)
        if x == u:
            vertical.append((str(k), rx[x], min(ry[y], ry[v]), rx[x], max(ry[y], ry[v])))
        else:
            horizontal.append((str(k), min(rx[x], rx[u]), ry[y], max(rx[x], rx[u]), ry[y]))
    # Block both axes so even a dense grid cannot allocate an unbounded
    # Cartesian product inside the unmodified signed function.
    vertical.sort(key=lambda s: s[1])
    result = []
    for start in range(0, len(vertical), BATCH):
        checkpoint(stop)
        cols = vertical[start:start+BATCH]
        left, right = cols[0][1], cols[-1][1]
        low = min(s[2] for s in cols)
        high = max(s[4] for s in cols)
        rows = [s for s in horizontal if s[1] <= right and s[3] >= left and low <= s[2] <= high]
        for offset in range(0, len(rows), BATCH):
            checkpoint(stop)
            hits = crossings(rows[offset:offset+BATCH] + cols)
            bounded(len(result) + len(hits))
            for h, v, x, y in hits:
                result.append(Crossing(points[int(h)][0], points[int(v)][0], (xs[x], ys[y])))
    return sorted(result, key=lambda hit: (hit.horizontal, hit.vertical, hit.point))


@dataclass(frozen=True, slots=True)
class Advice:
    source: str
    target: str | None
    status: str
    reasons: tuple = ()
    line: int | None = None


def _requests(text, old, rename, stop):
    if len(text.encode("utf-8")) > TEXT_LIMIT:
        raise CheckError("输入超过 4 MiB，请缩小候选表。")
    requests, lines = [], {}
    for number, line in enumerate(text.split("\n"), 1):
        checkpoint(stop)
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if type(row) is not list or len(row) != 2:
                raise ValueError
            for key in row:
                if type(key) is not str or not key.strip():
                    raise ValueError
                key.encode("utf-8")
        except (ValueError, RecursionError):
            raise CheckError(f"第 {number} 行格式错误，请填一对非空 ID。") from None
        src, dst = row
        if rename and (src not in old or src in lines):
            raise CheckError(f"第 {number} 行旧 ID 未知或重复，请核对后重试。")
        requests.append((number, src, dst))
        lines[src] = number
        bounded(len(requests))
    return requests, lines


@dataclass(frozen=True, slots=True)
class Report:
    mode: int
    rows: list
    nodes: dict
    old: dict
    new: dict
    omitted: dict
    invalid: int


def inspect_design(original, project, mode=0, text="", stop=None):
    """0 = layout, 1 = original → draft mapping, 2 = manual rename preview."""
    checkpoint(stop)
    for items in (project.nodes, project.links, project.signals, original.signals):
        bounded(len(items))
    nodes, old, new = {}, {}, {}
    issues, omitted = [], {}
    if mode == 0:
        nodes = {n.id: n for n in project.nodes}
        rows = device_pairs(project.nodes, stop)
        checkpoint(stop)
        hits = _intersections(routes(project), stop, issues, omitted) if project.links else []
        bounded(len(rows) + len(hits) + len(issues))
        rows.extend(hits)
        rows.extend(issues)
    elif mode in (1, 2):
        old = {s.id: (i, s) for i, s in enumerate(original.signals)}
        new = {s.id: (i, s) for i, s in enumerate(project.signals)}
        requests, lines = _requests(text, old, mode == 2, stop)
        checkpoint(stop)
        if mode == 1:
            status = map_check({k: s.unit for k, (_, s) in old.items()},
                               {k: s.unit for k, (_, s) in new.items()},
                               [(s, t) for _, s, t in requests])
            checkpoint(stop)
            rows = [Advice(s, t, code, line=n)
                    for (n, s, t), code in zip(requests, status, strict=True)]
        else:
            plan = rename_plan({k: (s.node, s.unit) for k, (_, s) in old.items()},
                               {k: (s.node, s.unit) for k, (_, s) in new.items()},
                               {s: t for _, s, t in requests})
            checkpoint(stop)
            rows = [Advice(s, row["target"], row["status"], row["reasons"], lines.get(s))
                    for s, row in plan.items()]
    else:
        raise CheckError("请选择检查类型。")
    checkpoint(stop)
    return Report(mode, rows, nodes, old, new, omitted, len(issues))
