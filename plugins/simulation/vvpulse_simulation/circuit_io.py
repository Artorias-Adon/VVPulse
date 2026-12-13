"""Explicit local measurements, trace export and Studio snapshots for circuit models."""

import csv
import math
import os
import re
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal

from .circuit import MAX_ROWS, MAX_SUBSTEPS, METHODS, Circuit, Trace, simulate
from .excitation import Excitation, MAX_INPUT_VALUES
from .model import SYNTHETIC_ORIGINS, _timestamp, synthetic_marker

MAX_BYTES = 64 * 1024 * 1024
# At most 2M inputs plus 100k rows of 16 model/error pairs. Each float
# (including the delimiter) takes at most 25 bytes in our CSV writer.
MAX_TRACE_BYTES = 160 * 1024 * 1024
SOLVER_FIELDS = {"solver:method", "solver:substeps", "solver:origin"}


@dataclass(frozen=True, slots=True)
class Record:
    times_ns: tuple[int, ...]
    drives: dict[str, list[float]]
    measured: dict[str, list[float]]
    substeps: int = 1
    synthetic: bool = False
    origin: str = ""
    method: str = "be"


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


def _trace_lines(stream, circuit: Circuit, cancel):
    """Only complete Studio exports qualify for the larger size allowance."""
    # IDs cannot contain CSV delimiters. Even 64 drives and 16 probe triples
    # fit in 8192 characters with maximum-length IDs and all role prefixes.
    header = stream.readline(8193).rstrip("\r\n")
    fields = set(header.split(","))
    expected = ["time_s", *circuit.channels]
    for probe in circuit.probes:
        expected.append("model:" + probe.id)
        measured = "measured_" + probe.id
        if measured in fields:
            expected.extend((measured, "error:" + probe.id))
    numeric_count = len(expected) - 1
    # Legacy exports used backward Euler and did not have a method column.
    method = "solver:method" in fields
    if method:
        expected.append("solver:method")
    expected.extend(("solver:substeps", "solver:origin"))
    extra_origin = header.endswith(",origin")
    if extra_origin and "origin" not in circuit.channels:
        expected.append("origin")
    if header != ",".join(expected):
        raise ValueError("普通测量 CSV 不得超过 64 MiB，较大文件须为与当前电路匹配的完整导出轨迹")
    yield header

    # Validate the unquoted numeric layout without converting or retaining
    # exported model/error values. The solver always recomputes those columns.
    number = r"-?[0-9]+(?:\.[0-9]+)?(?:e[+-][0-9]{2,3})?,"
    method_field = "(?:" + "|".join(map(re.escape, METHODS)) + ")," if method else ""
    layout = re.compile(r"[0-9]{1,10}\.[0-9]{9}," + f"(?:{number}){{{numeric_count}}}" + method_field
                        + r"[1-9][0-9]?,([a-z_]+)" + (r",\1" if extra_origin else ""))
    origin = None
    while True:
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        line = stream.readline(4097)
        if not line:
            return
        match = layout.fullmatch(line.rstrip("\r\n"))
        if len(line) > 4096 or not match:
            raise ValueError("完整轨迹行的字段或数值格式不正确")
        marker = match[1]
        if (marker not in ("csv", *SYNTHETIC_ORIGINS)
                or extra_origin != (marker != "csv" and "origin" not in circuit.channels)
                or origin is not None and origin != marker):
            raise ValueError("完整轨迹的来源标记无效或不一致")
        origin = marker
        yield line


def read_record(circuit: Circuit, path: Path, *, cancel=None) -> Record:
    if not path.is_file():
        raise ValueError("请选择本地测量 CSV 文件")
    times = []
    substeps = None
    method = None
    solver_origin = None
    origins = set()
    drives = {name: [] for name in circuit.channels}
    probe_ids = {probe.id for probe in circuit.probes}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_TRACE_BYTES:
            raise ValueError("普通测量 CSV 最大 64 MiB，完整导出轨迹最大 160 MiB")
        lines = _trace_lines(stream, circuit, cancel) if size > MAX_BYTES else stream
        reader = csv.reader(lines, strict=True)
        try:
            header = [name.strip() for name in next(reader, [])]
            if not header or "" in header or len(header) != len(set(header)):
                raise ValueError("列名不能重复或留空")
            if "time_s" not in header:
                raise ValueError("需要 time_s 时间列")
            if any(name.startswith("solver:") and name not in SOLVER_FIELDS for name in header):
                raise ValueError("不支持的 solver: 字段，请核对导出版本")
            if missing := drives.keys() - set(header):
                raise ValueError("缺少驱动列 " + ", ".join(sorted(missing)))
            measured = {key.removeprefix("measured_"): []
                        for key in header if key.startswith("measured_")}
            if measured.keys() - probe_ids:
                raise ValueError("存在未对应模型探针的 measured_ 列")
            clock = header.index("time_s")
            steps_col = header.index("solver:substeps") if "solver:substeps" in header else None
            method_col = header.index("solver:method") if "solver:method" in header else None
            solver_col = header.index("solver:origin") if "solver:origin" in header else None
            origin_col = header.index("origin") if "origin" in header and "origin" not in drives else None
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
                if method_col is not None:
                    value = row[method_col]
                    if value not in METHODS or method is not None and value != method:
                        raise ValueError("solver:method 必须是整段一致的 be 或 trapezoidal")
                    method = value
                if steps_col is not None:
                    value = row[steps_col]
                    if (not value.isascii() or not value.isdigit() or len(value) > 2
                            or not 1 <= int(value) <= MAX_SUBSTEPS
                            or substeps is not None and int(value) != substeps):
                        raise ValueError("solver:substeps 必须是整段一致的 1 至 64 的整数")
                    substeps = int(value)
                if solver_col is not None:
                    value = row[solver_col]
                    if (value not in ("csv", *SYNTHETIC_ORIGINS)
                            or solver_origin is not None and solver_origin != value
                            or origin_col is not None and row[origin_col] != value):
                        raise ValueError("solver:origin 来源标记无效或不一致")
                    solver_origin = value
                elif origin_col is not None:
                    origins.add(synthetic_marker(row[origin_col]))
                for index, series in columns:
                    series.append(_number(row[index]))
            if os.fstat(stream.fileno()).st_size != size:
                raise ValueError("读取期间文件大小发生变化，请重新选择文件")
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    if len(times) < 2:
        raise ValueError("至少需要两个采样点")
    marker = synthetic_marker(solver_origin or "", *origins)
    return Record(tuple(times), drives, measured, substeps or 1, bool(marker), marker, method or "be")


@dataclass(frozen=True, slots=True)
class Analysis:
    circuit: Circuit
    record: Record
    trace: Trace
    substeps: int
    method: str = "be"

    def summary(self) -> dict:
        return {
            "rows": len(self.trace.times_ns),
            "method": self.method,
            "substeps": self.substeps,
            "synthetic": self.record.synthetic,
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
                origin = (self.record.origin or "synthetic") if self.record.synthetic else "csv"
                preserve = self.record.synthetic and "origin" not in columns
                labels = ("origin",) if preserve else ()
                values_origin = (origin,) if preserve else ()
                writer.writerow(("time_s", *columns, "solver:method", "solver:substeps", "solver:origin", *labels))
                total = len(self.trace.times_ns)
                rows = zip(self.trace.times_ns, *columns.values(), strict=True)
                for index, (ns, *values) in enumerate(rows):
                    if cancel is not None and cancel.is_set():
                        raise CancelledError()
                    writer.writerow((seconds(ns), *values, self.method, self.substeps, origin, *values_origin))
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

        def put(owner, key, name, unit, value, *, observed=False):
            signals.append(Signal(key, owner, name, unit))
            quality = "good" if observed else "simulation"
            if self.record.synthetic:
                quality = "simulation_synthetic"
            samples.append(Sample(key, value, timestamp, quality))

        for k, net in enumerate(circuit.nodes):
            node = "net:" + net
            ground = net == circuit.ground
            nodes.append(Node(node, net, 110, 90 + 150 * k, "参考地" if ground else "电气节点"))
            if ground:
                put(node, "ground", "参考电位", "V", 0.0)
        units = {"R": "Ω", "L": "H", "C": "F", "V": "V", "I": "A"}
        kinds = {"R": "电阻", "L": "电感", "C": "电容", "V": "电压源", "I": "电流源", "S": "受控开关"}
        for k, item in enumerate(circuit.elements):
            node = "element:" + item.id
            nodes.append(Node(node, item.id, 390, 90 + 150 * k, kinds[item.kind]))
            links.extend((Link("net:" + item.p, node, "p"), Link(node, "net:" + item.n, "n")))
            value = self.record.drives[item.channel][index] if item.channel else item.value
            if item.kind == "S":
                put(node, "gate:" + item.id, item.channel, "", bool(value), observed=True)
                put(node, "value:" + item.id, "当前电阻", "Ω", item.ron if value else item.roff)
                continue
            put(node, "value:" + item.id, item.channel or "设定" + kinds[item.kind], units[item.kind],
                value, observed=item.channel is not None)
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
                reference = "合成参考" if self.record.synthetic else "实测"
                put(owner, "measured:" + key, key + " " + reference, unit,
                    self.record.measured[key][index], observed=True)
                put(owner, "error:" + key, key + " 偏差", unit, self.trace.errors[key][index])
                put(owner, "rmse:" + key, key + " 全程 RMSE", unit, self.trace.rmse[key])
        nodes.sort(key=lambda node: node.id != first)
        title = circuit.name + " · 合成数据" if self.record.synthetic else circuit.name
        project = Project(title, tuple(nodes), tuple(links), tuple(signals))
        runtime = Runtime(project, mode="simulation")
        runtime.apply(samples)
        return runtime


def analyze(circuit: Circuit, path: Path | Excitation, *, substeps=None, method=None,
            cancel=None, progress=None) -> Analysis:
    if method is not None and method not in METHODS:
        raise ValueError("积分方法须为 be 或 trapezoidal")
    if isinstance(path, Excitation):
        steps = 1 if substeps is None else substeps
        times, drives = path.generate(circuit, steps, cancel)
        record = Record(times, drives, {}, steps, synthetic=True, origin="synthetic", method=method or "be")
    else:
        record = read_record(circuit, path, cancel=cancel)
        steps = record.substeps if substeps is None else substeps
    effective = record.method if method is None else method
    trace = simulate(circuit, record.times_ns, record.drives, measured=record.measured,
                     cancel=cancel, progress=progress, substeps=steps, method=effective)
    return Analysis(circuit, record, trace, steps, effective)
