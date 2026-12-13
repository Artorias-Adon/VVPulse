"""Qt-free structural editing with immutable, validated undo checkpoints."""

import json
from dataclasses import replace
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
