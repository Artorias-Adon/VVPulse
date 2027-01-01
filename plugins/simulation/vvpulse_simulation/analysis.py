"""Read-only Simulation analysis. All file access and signed calls run in a worker."""

import csv
import hashlib
import io
import math
import re
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .convergence import convergence
from .error_metrics import error_metrics
from .model import MAX_ROWS, Trace, _timestamp, synthetic_marker
from .time_audit import TimeAudit, time_audit

MAX_BYTES = 64 * 1024 * 1024
ROLES = {"S01": ("原始",), "S02": ("参考", "实测列"), "S03": ("解析参考", "粗步", "细步")}
FLAGS = ("相邻重复", "倒退", "长间隔", "越界")
FIELDS = {"S01": ("周期 ns", "偏移 ns", "下限", "上限"),
          "S02": ("起点 ns", "终点 ns", "稳态起点 ns"), "S03": ()}
LABELS = {"common_count": "共同点数", "reference_coverage": "参考覆盖率",
          "rmse": "RMSE", "peak_abs_error": "峰值绝对误差", "peak_time_ns": "最早峰值 / ns",
          "steady_mean_error": "稳态平均有符号误差", "count": "三方共同点数",
          "coarse_max_abs_error": "粗步最大绝对误差", "fine_max_abs_error": "细步最大绝对误差",
          "ratio": "粗误差 / 细误差"}


@dataclass(frozen=True, slots=True)
class Source:
    path: Path
    key: str
    quality: str = ""


@dataclass(frozen=True, slots=True)
class Row:
    ns: int
    value: int | float
    line: int | None = None
    raw_time: str = ""
    raw_value: str = ""
    quality: str | None = None
    origin: str = ""


@dataclass(frozen=True, slots=True)
class Series:
    source: Source
    provenance: str
    rows: tuple[Row, ...]


@dataclass(frozen=True, slots=True)
class Request:
    task: str
    sources: tuple[Source, ...]
    args: tuple[str, ...]
    unit: str
    clock: str
    confirmed: bool
    trace: Trace | None = None


@dataclass(frozen=True, slots=True)
class Result:
    task: str
    series: tuple[Series, ...]
    metrics: TimeAudit | dict
    common: frozenset[int]
    flags: tuple[frozenset[int], ...]
    report: str

    def status(self, channel, index):
        if self.task == "S01":
            return "、".join(k for k, hits in zip(FLAGS, self.flags) if index in hits) or "—"
        return "共同点" if self.series[channel].rows[index].ns in self.common else "未参与"


def checkpoint(stop):
    if stop.is_set():
        raise CancelledError()


def number(text, integer=False):
    # Do not route integer literals through binary64, even for range bounds.
    text = text.strip()
    if len(text) <= 1024:
        if re.fullmatch(r"[+-]?[0-9]+", text):
            return int(text)
        if not integer and re.fullmatch(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
            value = float(text)
            if math.isfinite(value) and (value or not re.search("[1-9]", text.lower().split("e")[0])):
                return value
    raise ValueError("应为整数" if integer else "需填写有限数值，不能使用布尔值或空值")


def read_series(source, stop):
    """Inspect one literal CSV column. No sorting, imputation or implicit quality filter."""
    checkpoint(stop)
    if not source.key.strip() or source.key == "time_s":
        raise ValueError("请选择数值列，填写完整列 ID")
    if source.quality in ("time_s", source.key):
        raise ValueError("质量列不能与时间或数值列相同")
    with source.path.open("rb") as stream:
        payload = stream.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("每份 CSV 最多 64 MiB，请缩小输入")
    digest = hashlib.sha256(payload).hexdigest()
    reader = csv.reader(io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8-sig", newline=""), strict=True)
    rows = []
    markers = set()
    try:
        header = next(reader, [])
        if len(header) != len(set(header)) or any(not h.strip() for h in header):
            raise ValueError("表头重复或空白，请检查列 ID")
        for key in ("time_s", source.key, source.quality):
            if key and key not in header:
                raise ValueError("找不到 time_s 或指定列，请核对大小写和空格")
        t, v = header.index("time_s"), header.index(source.key)
        q = header.index(source.quality) if source.quality else None
        meta = [(h, header.index(h)) for h in ("origin", "solver:origin", "solver:method", "solver:substeps")
                if h in header and h != source.key]
        for cells in reader:
            checkpoint(stop)
            if not cells:
                continue
            if len(rows) >= MAX_ROWS or len(cells) != len(header):
                raise ValueError("列数不符或超过 100000 点，请检查输入")
            ns = _timestamp(cells[t])
            value = number(cells[v])
            if q is not None and not cells[q].strip():
                raise ValueError("指定质量列为空，请核查来源")
            origin = "  ".join(f"{k}={cells[i]}" for k, i in meta)
            if meta:
                markers.add(synthetic_marker(*(cells[i] for k, i in meta if k in ("origin", "solver:origin"))))
            rows.append(Row(ns, value, reader.line_num, cells[t], cells[v],
                            cells[q] if q is not None else None, origin))
    except (UnicodeError, csv.Error):
        raise ValueError(f"CSV 第 {reader.line_num} 行附近，请检查 UTF-8 编码、字段长度及引号") from None
    except ValueError as exc:
        raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from None
    label = synthetic_marker(*markers)
    kind = f"合成数据 {label}" if label else "本地 CSV（来源待核）"
    return Series(source, f"{kind} · SHA256 {digest}", tuple(rows))


def from_trace(request, stop):
    trace = request.trace
    if (request.task != "S02" or request.unit != "V" or
            tuple(s.key for s in request.sources) != ("model_v", "measured_v") or
            not trace.points or len(trace.points) > MAX_ROWS):
        raise ValueError("请重新选择有效的 RC 预览")
    model, measured = [], []
    for point in trace.points:
        checkpoint(stop)
        r = point.reading
        if r.measured_v is None:
            raise ValueError("本次预览无完整 measured_v 列")
        model.append(Row(r.time_ns, point.model_v, origin="simulation"))
        measured.append(Row(r.time_ns, r.measured_v, origin=r.origin))
    info = (f"RC 预览快照 · {trace.origin or '本地测量'} · τ={trace.tau_s!r} s · "
            f"初值={trace.points[0].model_v!r} V · 无 CSV 原文或质量")
    return tuple(Series(s, info, tuple(rows)) for s, rows in zip(request.sources, (model, measured)))


def describe(req, series, metrics):
    lines = [f"{req.task}　单位 {req.unit}　时基 {req.clock}　原始 ns，未插值或校时"]
    if req.task == "S01":
        lines += ["偏移仅用于校正列，按原行零基编号。"]
        lines += [f"{key}　{len(rows)} 行" for key, rows in zip(FLAGS, metrics[1:])]
    else:
        if req.task == "S02":
            lines.append("验证闭区间 · 实测列 − 参考 · 仅精确共同点")
        lines.extend(f"{LABELS[k]}　{'无' if v is None else repr(v)}" for k, v in metrics.items())
    if req.args:
        lines.append("　".join(f"{k}={v}" for k, v in zip(FIELDS[req.task], req.args)))
    lines.append("质量原样展示，未按质量过滤。未选质量列时未知。")
    for role, item in zip(ROLES[req.task], series):
        s = item.source
        lines.extend(("", f"{role}　{s.path.name!r}　列 ID {s.key!r}　{len(item.rows)} 点",
                      f"质量列 {s.quality!r}　{item.provenance}"))
        if item.rows:
            lines.append(f"首末原始 ns　{item.rows[0].ns} → {item.rows[-1].ns}")
            mixed = any(r.origin != item.rows[0].origin for r in item.rows)
            lines.append(f"来源与求解参数（首行）　{item.rows[0].origin or '未标注'}"
                         + ("　多种标记，请逐行核查" if mixed else ""))
    return "\n".join(lines)


def analyze(req: Request, stop: Event) -> Result:
    checkpoint(stop)
    roles = ROLES[req.task]
    if not req.confirmed or not req.unit.strip() or not req.clock.strip():
        raise ValueError("请填写单位、时基并核对来源、方向和角色")
    if max(len(req.unit), len(req.clock), *(len(s.key) for s in req.sources),
           *(len(s.quality) for s in req.sources)) > 131072:
        raise ValueError("字段超过 CSV 单字段 131072 字符限制，请检查输入")
    if len(req.sources) != len(roles) or len(req.args) != len(FIELDS[req.task]):
        raise ValueError("请补全分析参数")
    args = []
    for i, field in enumerate(FIELDS[req.task]):
        try:
            args.append(number(req.args[i], req.task == "S02" or i < 2))
        except ValueError as exc:
            raise ValueError(f"{field} {exc}") from None
    if req.trace is not None:
        series = from_trace(req, stop)
    else:
        loaded = []
        versions = {}
        for role, source in zip(roles, req.sources):
            try:
                item = read_series(source, stop)
                if versions.setdefault(source.path, item.provenance) != item.provenance:
                    raise ValueError("同一文件读取期间内容变化，请重新选择")
                loaded.append(item)
            except OSError:
                raise ValueError(f"{role} 无法读取，请重新选择本地 CSV") from None
            except ValueError as exc:
                raise ValueError(f"{role} · {exc}") from None
        series = tuple(loaded)
    checkpoint(stop)
    common, flags = frozenset(), ()
    if req.task == "S01":
        def pairs():
            for row in series[0].rows:
                checkpoint(stop)
                yield row.ns, row.value
        metrics = time_audit(pairs(), *args)
        flags = tuple(frozenset(indexes) for indexes in metrics[1:])
    else:
        maps = []
        for role, item in zip(roles, series):
            values = {}
            for i, row in enumerate(item.rows):
                checkpoint(stop)
                if type(row.ns) is not int or row.ns in values or (i and row.ns < item.rows[i-1].ns):
                    raise ValueError(f"{role} 数据行 {i} 时间无效、重复或倒退，请先用 S01 核对")
                values[row.ns] = row.value
            maps.append(values)
        try:
            if req.task == "S02":
                metrics = error_metrics(*maps, *args)
                common = frozenset(t for t in maps[0] if args[0] <= t <= args[1] and t in maps[1])
            else:
                metrics = convergence(*maps)
                common = frozenset(maps[0].keys() & maps[1].keys() & maps[2].keys())
        except ValueError:
            if req.task == "S03":
                raise ValueError("请核对三列数值及误差比值是否超出有限范围") from None
            raise ValueError("请核对数值范围和验证区间，起点 ≤ 稳态起点 ≤ 终点") from None
    checkpoint(stop)
    return Result(req.task, series, metrics, common, flags, describe(req, series, metrics))
