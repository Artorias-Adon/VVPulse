"""Qt-free structural editing with immutable, validated undo checkpoints."""

import json
from collections import defaultdict
from dataclasses import replace
from math import ceil, sqrt
from pathlib import Path

from vvpulse.core import Link, Node, Project, ProjectError, Signal


def destination(path):
    path = Path(path)
    if path.name.lower().endswith(".vvp.json"):
        return path
    base = path.name[:-5] if path.suffix.lower() == ".json" else path.name
    return path.with_name(base + ".vvp.json")


def _update(rows, index, value):
    if not 0 <= index < len(rows):
        raise ProjectError("所选记录已不存在")
    return rows[:index] + (() if value is None else (value,)) + rows[index + 1:]


def _component(nodes, successors, predecessors):
    """Layer a directed component, ignoring only DFS back edges to break feedback."""
    seen, active, order = set(), set(), []
    forward = defaultdict(list)
    roots = [key for key in nodes if not predecessors[key]]
    for start in roots + nodes:
        if start in seen:
            continue
        seen.add(start)
        active.add(start)
        stack = [(start, iter(successors[start]))]
        while stack:
            key, children = stack[-1]
            target = next(children, None)
            if target is None:
                stack.pop()
                active.remove(key)
                order.append(key)
            elif target not in active:
                forward[key].append(target)
                if target not in seen:
                    seen.add(target)
                    active.add(target)
                    stack.append((target, iter(successors[target])))

    rank = dict.fromkeys(nodes, 0)
    for key in reversed(order):
        for target in forward[key]:
            rank[target] = max(rank[target], rank[key] + 1)
    layers = [[] for _ in range(1 + max(rank.values()))]
    for key in nodes:
        layers[rank[key]].append(key)

    # Fold tall fan-outs into columns. Fold long chains back and forth so
    # adjacent layers remain neighbours even at the end of each row.
    limit = max(3, ceil(sqrt(len(nodes))))
    columns = [layer[i:i+limit] for layer in layers for i in range(0, len(layer), limit)]
    width = len(columns) if len(columns) <= limit + 1 else limit
    height = 0
    offsets = {}
    for i in range(0, len(columns), width):
        band = columns[i:i+width]
        rows = max(map(len, band))
        for col, column in enumerate(band):
            x = width - 1 - col if i // width % 2 else col
            y = height + (rows - len(column)) / 2
            offsets.update((key, (x, y + j)) for j, key in enumerate(column))
        height += rows
    return offsets, width, height


def layout_positions(project):
    """Pack disconnected groups and isolated devices in stable project order."""
    out = {n.id: [] for n in project.nodes}
    incoming = {n.id: [] for n in project.nodes}
    for link in project.links:
        if link.source != link.target:
            out[link.source].append(link.target)
            incoming[link.target].append(link.source)
    visited = set()
    groups = []
    for start in out:
        if start in visited:
            continue
        visited.add(start)
        group = [start]
        for key in group:
            for neighbour in out[key] + incoming[key]:
                if neighbour not in visited:
                    visited.add(neighbour)
                    group.append(neighbour)
        groups.append(_component(group, out, incoming))
    limit = ceil(sqrt(sum(w * h for _, w, h in groups)))
    x = y = row_height = 0
    positions = {}
    for offsets, width, height in sorted(groups, key=lambda g: -g[2]):
        if x and x + width > limit:
            x, y, row_height = 0, y + row_height, 0
        for key, (col, row) in offsets.items():
            positions[key] = (120 + (x + col) * 294, 100 + (y + row) * 176)
        x += width
        row_height = max(row_height, height)
    return positions


class Design:
    """Each accepted operation changes one snapshot, including a whole drag."""

    def __init__(self, project=None):
        self.project = replace(project) if project is not None else Project("未命名工程", (), (), ())
        self.saved = self.project
        self.undo_stack = []
        self.redo_stack = []

    @property
    def dirty(self):
        return self.project != self.saved

    def _change(self, **fields):
        new = replace(self.project, **fields)
        if new != self.project:
            self.undo_stack.append(self.project)
            del self.undo_stack[:-100]
            self.project = new
            self.redo_stack.clear()

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self.project)
            self.project = self.undo_stack.pop()

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self.project)
            self.project = self.redo_stack.pop()

    def rename(self, name):
        self._change(name=name)

    def node(self, key):
        for node in self.project.nodes:
            if node.id == key:
                return node
        raise ProjectError("请选择设备")

    def add_node(self, node: Node):
        self._change(nodes=(*self.project.nodes, node))

    def edit_node(self, key, node: Node):
        index = self.project.nodes.index(self.node(key))
        nodes = _update(self.project.nodes, index, node)
        if key == node.id:
            self._change(nodes=nodes)
            return

        def updated(value):
            return node.id if value == key else value

        self._change(
            nodes=nodes,
            links=tuple(Link(updated(link.source), updated(link.target), link.label)
                        for link in self.project.links),
            signals=tuple(replace(s, node=updated(s.node)) for s in self.project.signals),
        )

    def move(self, key, x, y):
        self.edit_node(key, replace(self.node(key), x=x, y=y))

    def arrange(self):
        positions = layout_positions(self.project)
        self._change(nodes=tuple(replace(node, x=positions[node.id][0], y=positions[node.id][1])
                                 for node in self.project.nodes))

    def remove_node(self, key):
        self.node(key)
        self._change(
            nodes=tuple(node for node in self.project.nodes if node.id != key),
            links=tuple(link for link in self.project.links if key not in (link.source, link.target)),
            signals=tuple(signal for signal in self.project.signals if signal.node != key),
        )

    def set_signal(self, index: int | None, value: Signal | None):
        rows = self.project.signals
        self._change(signals=(*rows, value) if index is None else _update(rows, index, value))

    def set_primary(self, index: int):
        """Move a signal to the front while preserving other devices' slots."""
        rows = list(self.project.signals)
        if not 0 <= index < len(rows):
            raise ProjectError("请选择一个信号")
        chosen = rows[index]
        slot = index
        for i in range(index - 1, -1, -1):
            if rows[i].node == chosen.node:
                rows[slot] = rows[i]
                slot = i
        rows[slot] = chosen
        self._change(signals=tuple(rows))

    def set_link(self, index: int | None, value: Link | None):
        rows = self.project.links
        self._change(links=(*rows, value) if index is None else _update(rows, index, value))

    def save_as(self, path, *, overwrite=False):
        """Refuse races with existing files unless replacement was approved."""
        target = destination(path)
        if overwrite:
            self.project.save(target)
        else:
            content = json.dumps(self.project.to_dict(), ensure_ascii=False, indent=2)
            with target.open("x", encoding="utf-8") as stream:
                stream.write(content + "\n")
        self.saved = self.project
        return target
