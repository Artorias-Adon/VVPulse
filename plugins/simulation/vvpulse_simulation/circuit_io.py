"""Explicit local measurements, trace export and Studio snapshots for circuit models."""

import csv
import math
import os
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

from .circuit import MAX_ROWS, Circuit, Trace, simulate
from .model import _timestamp

MAX_BYTES = 64 * 1024 * 1024
MAX_INPUT_VALUES = 2_000_000


@dataclass(frozen=True, slots=True)
class Record:
    times_ns: tuple[int, ...]
    drives: dict[str, list[float]]
    measured: dict[str, list[float]]


def seconds(ns: int) -> str:
    whole, fraction = divmod(ns, 1_000_000_000)
    return f"{whole}.{fraction:09d}"


def _number(cell: str) -> float:
    try:
        number = float(cell)
        if math.isfinite(number):
            return number
    except ValueError:
        pass
    raise ValueError("驱动或实测值缺失或不是有限数")


def read_record(circuit: Circuit, path: Path, *, cancel=None) -> Record:
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("请选择不超过 64 MiB 的本地测量 CSV")
    times = []
    drives = {name: [] for name in circuit.channels}
    probe_ids = {probe.id for probe in circuit.probes}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = [name.strip() for name in next(reader, [])]
            if not header or "" in header or len(header) != len(set(header)):
                raise ValueError("列名不能重复或留空")
            if "time_s" not in header:
                raise ValueError("需要 time_s 时间列")
            if missing := drives.keys() - set(header):
                raise ValueError("缺少驱动列 " + ", ".join(sorted(missing)))
            measured = {key.removeprefix("measured_"): []
                        for key in header if key.startswith("measured_")}
            if measured.keys() - probe_ids:
                raise ValueError("存在未对应模型探针的 measured_ 列")
            clock = header.index("time_s")
            columns = [(header.index(name), series) for name, series in drives.items()]
            columns += [(header.index("measured_" + key), series)
                        for key, series in measured.items()]
            for row in reader:
                if cancel is not None and cancel.is_set():
                    raise CancelledError()
                if not row:
                    continue
                if len(row) != len(header):
                    raise ValueError("数据列数与表头不一致")
                if len(times) >= MAX_ROWS or (len(times) + 1) * len(columns) > MAX_INPUT_VALUES:
                    raise ValueError("记录过长，请缩短时间段或减少通道")
                ns = _timestamp(row[clock])
                if times and ns <= times[-1]:
                    raise ValueError("time_s 必须严格递增")
                times.append(ns)
                for index, series in columns:
                    series.append(_number(row[index]))
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    if len(times) < 2:
        raise ValueError("至少需要两个采样点")
    return Record(tuple(times), drives, measured)


@dataclass(frozen=True, slots=True)
class Analysis:
    circuit: Circuit
    record: Record
    trace: Trace

    def summary(self) -> dict:
        return {
            "rows": len(self.trace.times_ns),
            "probes": [
                {"id": probe.id, "unit": probe.unit,
                 "last": self.trace.values[probe.id][-1],
                 "rmse": self.trace.rmse.get(probe.id)}
                for probe in self.circuit.probes
            ],
        }

    def export(self, path: Path, *, cancel=None, progress=None) -> None:
        # The colon separates output roles from IDs. It is not a valid channel character.
        columns = dict(self.record.drives)
        for probe in self.circuit.probes:
            key = probe.id
            columns["model:" + key] = self.trace.values[key]
            if key in self.record.measured:
                columns["measured_" + key] = self.record.measured[key]
                columns["error:" + key] = self.trace.errors[key]
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        stream = path.open("x", newline="", encoding="utf-8")
        created = os.fstat(stream.fileno())
        try:
            with stream:
                writer = csv.writer(stream)
                writer.writerow(("time_s", *columns))
                total = len(self.trace.times_ns)
                rows = zip(self.trace.times_ns, *columns.values(), strict=True)
                for index, (ns, *values) in enumerate(rows):
                    if cancel is not None and cancel.is_set():
                        raise CancelledError()
                    writer.writerow((seconds(ns), *values))
                    if progress and ((index + 1) % 128 == 0 or index + 1 == total):
                        progress(index + 1, total)
        except (OSError, CancelledError, ValueError):
            if path.exists() and os.path.samestat(created, path.lstat()):
                path.unlink()
            raise

    def runtime_at(self, index: int, focus: str | None = None) -> Runtime:
        """Use one node per net and one per component, including parallel branches."""
        circuit = self.circuit
        timestamp = self.trace.times_ns[index]
        nodes, links, signals, samples = [], [], [], []
        first = None

        def put(owner, key, name, unit, value):
            signals.append(Signal(key, owner, name, unit))
            samples.append(Sample(key, value, timestamp))

        for k, net in enumerate(circuit.nodes):
            node = "net:" + net
            ground = net == circuit.ground
            nodes.append(Node(node, net, 110, 90 + 150 * k, "参考地" if ground else "电气节点"))
            if ground:
                put(node, "ground", "参考电位", "V", 0.0)
        units = {"R": "Ω", "L": "H", "C": "F", "V": "V", "I": "A"}
        kinds = {"R": "电阻", "L": "电感", "C": "电容", "V": "电压源", "I": "电流源"}
        for k, item in enumerate(circuit.elements):
            node = "element:" + item.id
            nodes.append(Node(node, item.id, 390, 90 + 150 * k, kinds[item.kind]))
            links.extend((Link("net:" + item.p, node, "p"), Link(node, "net:" + item.n, "n")))
            value = self.record.drives[item.channel][index] if item.channel else item.value
            put(node, "value:" + item.id, item.channel or kinds[item.kind], units[item.kind], value)
            if item.kind in ("C", "L"):
                put(node, "initial:" + item.id, "初值", "V" if item.kind == "C" else "A", item.initial)
        for probe in circuit.probes:
            key, unit = probe.id, probe.unit
            if probe.kind == "voltage":
                owner = "net:" + probe.p
                label = f"{key} · {probe.p} − {probe.n}"
            else:
                owner = "element:" + probe.element
                label = f"{key} · p → n"
            if key == focus or first is None:
                first = owner
            put(owner, "model:" + key, label, unit, self.trace.values[key][index])
            if key in self.record.measured:
                put(owner, "measured:" + key, key + " 实测", unit, self.record.measured[key][index])
                put(owner, "error:" + key, key + " 偏差", unit, self.trace.errors[key][index])
                put(owner, "rmse:" + key, key + " 全程 RMSE", unit, self.trace.rmse[key])
        nodes.sort(key=lambda node: node.id != first)
        project = Project(circuit.name, tuple(nodes), tuple(links), tuple(signals))
        runtime = Runtime(project, mode="simulation")
        runtime.apply(samples)
        return runtime


def analyze(circuit: Circuit, path: Path, *, cancel=None, progress=None) -> Analysis:
    record = read_record(circuit, path, cancel=cancel)
    trace = simulate(circuit, record.times_ns, record.drives, measured=record.measured,
                     cancel=cancel, progress=progress)
    return Analysis(circuit, record, trace)
