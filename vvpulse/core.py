"""Immutable project data and a thread-safe latest-value store. No UI or I/O drivers."""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypeVar

SCHEMA = "vvpulse.project/1"
MODES = ("offline", "replay", "simulation", "live")


class ProjectError(ValueError):
    """Invalid project data, runtime configuration or sample."""


def _text(value: str, field: str, *, optional: bool = False) -> None:
    if not isinstance(value, str) or (not optional and not value.strip()):
        raise ProjectError(f"{field} 应为{'可为空的' if optional else '非空'}字符串")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise ProjectError(f"{field} 含无效 Unicode 字符") from exc


def _number(value: float, field: str) -> float:
    if type(value) in (float, int):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ProjectError(f"{field} 应为有限数值")


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    name: str
    x: float
    y: float
    kind: str = "device"

    def __post_init__(self) -> None:
        _text(self.id, "node.id")
        _text(self.name, "node.name")
        _text(self.kind, "node.kind")
        object.__setattr__(self, "x", _number(self.x, "node.x"))
        object.__setattr__(self, "y", _number(self.y, "node.y"))


@dataclass(frozen=True, slots=True)
class Link:
    source: str
    target: str
    label: str = ""

    def __post_init__(self) -> None:
        _text(self.source, "link.source")
        _text(self.target, "link.target")
        _text(self.label, "link.label", optional=True)


@dataclass(frozen=True, slots=True)
class Signal:
    id: str
    node: str
    name: str
    unit: str = ""

    def __post_init__(self) -> None:
        _text(self.id, "signal.id")
        _text(self.node, "signal.node")
        _text(self.name, "signal.name")
        _text(self.unit, "signal.unit", optional=True)


@dataclass(frozen=True, slots=True)
class Sample:
    signal: str
    value: float | bool
    timestamp_ns: int
    quality: str = "good"

    def __post_init__(self) -> None:
        _text(self.signal, "sample.signal")
        if not isinstance(self.value, bool):
            object.__setattr__(self, "value", _number(self.value, "sample.value"))
        if type(self.timestamp_ns) is not int or self.timestamp_ns < 0:
            raise ProjectError("sample.timestamp_ns 应为非负整数")
        _text(self.quality, "sample.quality")


_Row = TypeVar("_Row", Node, Link, Signal)


def _rows(data: object, field: str, cls: type[_Row]) -> tuple[_Row, ...]:
    if not isinstance(data, list):
        raise ProjectError(f"{field} 应为数组")
    result: list[_Row] = []
    for index, row in enumerate(data):
        if not isinstance(row, dict):
            raise ProjectError(f"{field}[{index}] 应为对象")
        try:
            result.append(cls(**row))
        except TypeError as exc:
            raise ProjectError(f"{field}[{index}] 缺少必需字段或包含未知字段") from exc
        except ProjectError as exc:
            raise ProjectError(f"{field}[{index}] {exc}") from exc
    return tuple(result)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ProjectError("JSON 对象含重复字段")
    return result


@dataclass(frozen=True, slots=True)
class Project:
    name: str
    nodes: tuple[Node, ...]
    links: tuple[Link, ...]
    signals: tuple[Signal, ...]

    def __post_init__(self) -> None:
        _text(self.name, "name")
        for field, items, cls in (
            ("nodes", self.nodes, Node),
            ("links", self.links, Link),
            ("signals", self.signals, Signal),
        ):
            if not isinstance(items, tuple) or not all(isinstance(i, cls) for i in items):
                raise ProjectError(f"{field} 应为 {cls.__name__} 元组")
        nodes = {node.id for node in self.nodes}
        if len(nodes) != len(self.nodes):
            raise ProjectError("节点 ID 重复")
        if len({sig.id for sig in self.signals}) != len(self.signals):
            raise ProjectError("信号 ID 重复")
        for index, link in enumerate(self.links):
            if link.source not in nodes or link.target not in nodes:
                raise ProjectError(f"links[{index}] 引用了不存在的节点")
        for sig in self.signals:
            if sig.node not in nodes:
                raise ProjectError(f"信号 {sig.id!r} 引用了不存在的节点")

    @classmethod
    def from_dict(cls, obj: object) -> Project:
        if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
            raise ProjectError(f"项目格式应为 {SCHEMA}")
        if obj.keys() != {"schema", "name", "nodes", "links", "signals"}:
            raise ProjectError("项目缺少必需字段或包含未知字段")
        return cls(
            obj["name"],
            _rows(obj["nodes"], "nodes", Node),
            _rows(obj["links"], "links", Link),
            _rows(obj["signals"], "signals", Signal),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": SCHEMA,
            "name": self.name,
            "nodes": [asdict(item) for item in self.nodes],
            "links": [asdict(item) for item in self.links],
            "signals": [asdict(item) for item in self.signals],
        }

    @classmethod
    def load(cls, path: str | Path) -> Project:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        except ProjectError:
            raise
        except (ValueError, RecursionError) as exc:
            raise ProjectError(f"无法解析 UTF-8 JSON 项目文件，{exc}") from exc
        return cls.from_dict(data)

    def save(self, path: str | Path) -> None:
        destination = Path(path)
        stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                json.dump(self.to_dict(), stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)


class Runtime:
    """Hold the current value of each signal without operating any device."""

    def __init__(self, project: Project, *, mode: str = "offline") -> None:
        if not isinstance(project, Project):
            raise ProjectError("运行时需要一个有效项目")
        if mode not in MODES:
            raise ProjectError(f"未知运行模式 {mode!r}")
        self._project = project
        self._mode = mode
        self._lock = threading.Lock()
        self._latest: dict[str, Sample] = {}
        self._ids = {sig.id for sig in project.signals}
        grouped: dict[str, list[Signal]] = {}
        for sig in project.signals:
            grouped.setdefault(sig.node, []).append(sig)
        self._groups = {node: tuple(items) for node, items in grouped.items()}

    @property
    def project(self) -> Project:
        return self._project

    @property
    def mode(self) -> str:
        return self._mode

    def signals_for(self, node_id: str) -> tuple[Signal, ...]:
        return self._groups.get(node_id, ())

    def latest(self, signal_id: str) -> Sample | None:
        with self._lock:
            return self._latest.get(signal_id)

    def snapshot(self) -> dict[str, Sample]:
        with self._lock:
            return self._latest.copy()

    def apply(self, samples: Iterable[Sample]) -> set[str]:
        """Atomically accept the newest sample per signal. Last wins on a tie."""
        # Consume the entire iterable before committing. Never call a producer under lock.
        pending: dict[str, Sample] = {}
        for sample in samples:
            if not isinstance(sample, Sample):
                raise ProjectError("批次含无效样本")
            if sample.signal not in self._ids:
                raise ProjectError(f"未知信号 {sample.signal!r}")
            prior = pending.get(sample.signal)
            if prior is None or sample.timestamp_ns >= prior.timestamp_ns:
                pending[sample.signal] = sample

        changed: set[str] = set()
        with self._lock:
            for signal, sample in pending.items():
                previous = self._latest.get(signal)
                if previous is not None:
                    if sample.timestamp_ns < previous.timestamp_ns:
                        continue
                    # Python compares True and 1.0 as equal, but they render differently.
                    if type(sample.value) is type(previous.value) and sample == previous:
                        continue
                self._latest[signal] = sample
                changed.add(signal)
        return changed
