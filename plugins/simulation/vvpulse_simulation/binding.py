"""Explicit unit-preserving probe assignments for immutable Studio projects."""

import csv
import hashlib
import json
import os
from collections.abc import Mapping
from concurrent.futures import CancelledError
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Event
from unicodedata import category

from vvpulse.core import Project, Runtime, Sample
from .circuit import MAX_PROBES
from .circuit_io import Analysis

MAX_SAMPLES = 100_000
SCHEMA = "vvpulse.binding/1"
MAX_BYTES = 32 * 1024


def _digest(obj: dict) -> str:
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _unique(entries):
    result = dict(entries)
    if len(result) != len(entries):
        raise ValueError("映射文件中存在重复字段。")
    return result


def _check_targets(targets):
    if not isinstance(targets, dict) or not 1 <= len(targets) <= MAX_PROBES:
        raise ValueError("映射数量无效。")
    for target in targets.values():
        if (not isinstance(target, str) or not 1 <= len(target) <= 256 or not target.isprintable()
                or "/" in target or "\\" in target):
            raise ValueError("映射文件只支持不含路径分隔符的可打印信号 ID，最多 256 字符。")


def _check_extension(path: Path):
    if not path.name.lower().endswith(".binding.json"):
        raise ValueError("请选择扩展名为 .binding.json 的映射文件。")


def _unsafe_csv_id(signal_id: str) -> bool:
    # Check what a spreadsheet could see after skipping spaces or format marks.
    for char in signal_id:
        if char in "=+-@＝＋－＠" or category(char) == "Cc":
            return True
        if not char.isspace() and category(char) != "Cf":
            return False
    return True


@dataclass(frozen=True, slots=True)
class Binding:
    analysis: Analysis
    project: Project
    pairs: tuple[tuple[str, str], ...]

    def __post_init__(self):
        units = {probe.id: probe.unit for probe in self.analysis.circuit.probes}
        signals = {signal.id: signal.unit for signal in self.project.signals}
        if not self.pairs:
            raise ValueError("请至少为一个探针选择信号。")
        used = set()
        seen = set()
        for key, target in self.pairs:
            if key not in units or target not in signals:
                raise ValueError("探针或信号不存在。")
            if units[key] != signals[target]:
                raise ValueError("电压探针只可映射到 V，电流探针只可映射到 A。")
            if target in used or key in seen:
                raise ValueError("一个探针只能对应一个信号，目标信号不能重复。")
            used.add(target)
            seen.add(key)

    @classmethod
    def create(cls, analysis: Analysis, project: Project, assignments: Mapping[str, str]):
        return cls(analysis, project, tuple(assignments.items()))

    def save(self, path: Path) -> None:
        """Persist only IDs and structural fingerprints, never source paths or readings."""
        _check_extension(path)
        targets = dict(self.pairs)
        _check_targets(targets)
        data = {
            "schema": SCHEMA,
            "project_sha256": _digest(self.project.to_dict()),
            "circuit_sha256": _digest(asdict(self.analysis.circuit)),
            "targets": targets,
        }
        payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(payload) > MAX_BYTES:
            raise ValueError("映射文件超过 32 KiB。")
        created = None
        try:
            with path.open("xb") as stream:
                created = os.fstat(stream.fileno())
                stream.write(payload)
        except OSError:
            if created is not None and path.exists() and os.path.samestat(created, path.lstat()):
                path.unlink()
            raise

    @classmethod
    def load(cls, path: Path, analysis: Analysis, project: Project) -> "Binding":
        _check_extension(path)
        with path.open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise ValueError("映射文件超过 32 KiB。")
        try:
            data = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique)
        except (ValueError, RecursionError) as exc:
            raise ValueError("请检查映射文件的 UTF-8 JSON 格式和重复字段。") from exc
        if (not isinstance(data, dict) or data.keys() != {"schema", "project_sha256", "circuit_sha256", "targets"}
                or data["schema"] != SCHEMA):
            raise ValueError("映射文件版本或字段不正确。")
        _check_targets(data["targets"])
        if data["project_sha256"] != _digest(project.to_dict()):
            raise ValueError("目标工程与保存映射时不一致，请重新选择信号。")
        if data["circuit_sha256"] != _digest(asdict(analysis.circuit)):
            raise ValueError("电路或探针与保存映射时不一致，请重新选择信号。")
        return cls.create(analysis, project, data["targets"])

    @property
    def quality(self) -> str:
        return "simulation_synthetic" if self.analysis.record.synthetic else "simulation"

    @property
    def sample_count(self) -> int:
        return len(self.pairs) * len(self.analysis.trace.times_ns)

    def runtime_at(self, index: int) -> Runtime:
        trace = self.analysis.trace
        if type(index) is not int or not 0 <= index < len(trace.times_ns):
            raise ValueError("请先选择有效的仿真时刻。")
        result = Runtime(self.project, mode="simulation")
        result.apply(Sample(target, trace.values[key][index], trace.times_ns[index], self.quality)
                     for key, target in self.pairs)
        return result

    def check_export(self) -> None:
        if any(_unsafe_csv_id(target) for _, target in self.pairs):
            raise ValueError("信号 ID 以公式标记或控制字符开头，电子表格可能误读，已禁用 CSV 导出。")
        if self.sample_count > MAX_SAMPLES:
            raise ValueError("整段记录超过 100000 条，请分组选择探针并分别导出。")

    def export(self, path: Path, *, cancel: Event | None = None) -> None:
        """Export all source instants or none. No interpolation, clipping or overwritten files."""
        self.check_export()
        if path.suffix.lower() != ".csv":
            raise ValueError("请选择新的 CSV 文件。")
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        trace = self.analysis.trace
        columns = [(target, trace.values[key]) for key, target in self.pairs]
        quality = self.quality
        created = None
        try:
            with path.open("x", encoding="utf-8", newline="") as stream:
                created = os.fstat(stream.fileno())
                writer = csv.writer(stream)
                writer.writerow(("time_ns", "signal", "value", "quality"))
                for index, timestamp in enumerate(trace.times_ns):
                    if cancel is not None and cancel.is_set():
                        raise CancelledError()
                    for target, column in columns:
                        writer.writerow((timestamp, target, column[index], quality))
        except (OSError, ValueError, CancelledError):
            if created is not None and path.exists() and os.path.samestat(created, path.lstat()):
                path.unlink()
            raise
