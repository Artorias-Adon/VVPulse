"""Read-only cross-checks of explicit local files. No provider imports or execution."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import CancelledError
import csv
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
import stat

from .core import Project, ProjectError, Sample, Signal
from .project_files import MAX_BYTES, _json, _plain, checked_path

CSV_LIMIT = 16 * 1024**2
MAX_ROWS = 100_000


@dataclass(frozen=True)
class SignalIssue:
    key: str = field(repr=False)
    reason: str
    changes: tuple[tuple[str, str, str], ...] = field(default=(), repr=False)
    local_only: Signal | None = field(default=None, repr=False)
    external_only: Signal | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Finding:
    subject: str
    status: str
    detail: str
    issues: tuple[SignalIssue, ...] = field(default=(), repr=False)


class Invalid(ValueError):
    """Only messages authored here may reach the UI."""

    def __init__(self, message, key=None):
        super().__init__(message)
        self.issues = (SignalIssue(key, message),) if isinstance(key, str) and key.strip() else ()


def _read(path, limit):
    local = checked_path(path)
    if not stat.S_ISREG(local.lstat().st_mode):
        raise Invalid("请选择本地普通文件")
    with local.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Invalid(f"超过检查上限 {limit // 1024**2} MiB")
    return data


def _graph(path):
    try:
        return Project.from_dict(_json(_read(path, MAX_BYTES)))
    except ProjectError:
        raise Invalid("需要可读取的本地 .vvp.json 设备图，请检查格式和引用") from None


def _difference(project, other, subject):
    if project == other:
        return Finding(subject, "一致", f"与当前工程一致，{len(other.signals)} 路信号")
    left = {s.id: s for s in project.signals}
    right = {s.id: s for s in other.signals}
    issues = []
    counts = Counter()
    for key, signal in left.items():
        peer = right.get(key)
        if peer is None:
            counts["缺少信号"] += 1
            issues.append(SignalIssue(key, "对方图中缺少此信号", local_only=signal))
            continue
        reasons = []
        values = []
        if signal.unit != peer.unit:
            counts["单位不同"] += 1
            reasons.append("单位不同")
            values.append(("单位", signal.unit, peer.unit))
        if signal.node != peer.node:
            counts["归属设备不同"] += 1
            reasons.append("归属设备不同")
            values.append(("设备", signal.node, peer.node))
        if reasons:
            issues.append(SignalIssue(key, "、".join(reasons), tuple(values)))
    for key in right:
        if key not in left:
            counts["额外信号"] += 1
            issues.append(SignalIssue(key, "仅对方图中存在", external_only=right[key]))
    changes = [f"{label} {n} 路" for label, n in counts.items()]
    if {n.id: n.kind for n in project.nodes} != {n.id: n.kind for n in other.nodes}:
        changes.append("设备 ID 或类型不同")
    if Counter((x.source, x.target) for x in project.links) != Counter((x.source, x.target) for x in other.links):
        changes.append("连线不同")
    if changes:
        return Finding(subject, "不匹配", "，".join(changes), tuple(issues))
    return Finding(subject, "提示", "信号、单位和连接关系一致，名称、标签、顺序或布局有变化")


def _cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise CancelledError()


def _recording(path, project, stimuli, cancel):
    text = _read(path, CSV_LIMIT).decode("utf-8-sig")
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    known = {s.id for s in project.signals}
    latest = {}
    first = last = None
    count = 0
    compared = differences = 0
    first_lines = {}
    per_signal = Counter()
    try:
        header = [s.strip() for s in next(reader, [])]
        if len(header) != 4 or set(header) != {"time_ns", "signal", "value", "quality"}:
            raise Invalid("表头需要 time_ns,signal,value,quality 四列")
        for row in reader:
            _cancelled(cancel)
            if not row:
                continue
            if count >= MAX_ROWS:
                raise Invalid("记录超过 10 万条，无法整段回放")
            if len(row) != 4:
                raise Invalid(f"第 {reader.line_num} 行列数不正确")
            fields = dict(zip(header, row))
            key = fields["signal"]
            raw = fields["time_ns"].strip()
            if key not in known:
                raise Invalid(f"第 {reader.line_num} 行信号 ID 不在当前工程中", key)
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 20:
                raise Invalid(f"第 {reader.line_num} 行时间应为不超过 20 位的非负整数纳秒", key)
            time = int(raw)
            if last is not None and time < last:
                raise Invalid(f"第 {reader.line_num} 行时间倒退", key)
            if latest.get(key) == time:
                raise Invalid(f"第 {reader.line_num} 行同一信号同时刻重复", key)
            raw = fields["value"].strip().lower()
            try:
                value = raw == "true" if raw in ("true", "false") else float(raw)
                sample = Sample(key, value, time, fields["quality"].strip())
            except ValueError:
                raise Invalid(f"第 {reader.line_num} 行读数或质量无效", key) from None
            if key in stimuli and sample.quality == "simulation_synthetic":
                at, before, after = stimuli[key]
                compared += 1
                if type(value) is bool or value != (before if time < at else after):
                    differences += 1
                    first_lines.setdefault(key, reader.line_num)
                    per_signal[key] += 1
            if count == 0:
                first = time
            latest[key] = last = time
            count += 1
    except csv.Error:
        raise Invalid(f"第 {reader.line_num} 行 CSV 格式错误或字段过长") from None
    if not count:
        raise Invalid("文件中没有样本")
    info = (f"{count:,} 条，覆盖 {len(latest)}/{len(known)} 路信号，"
            f"{first:,} 至 {last:,} ns。CSV 不含单位")
    evidence = None
    if differences:
        first_difference = min(first_lines.values())
        issues = tuple(SignalIssue(key, f"给定值不同 {n:,} 条，首见第 {first_lines[key]:,} 行")
                       for key, n in per_signal.items())
        evidence = Finding("控制给定", "不匹配", f"第 {first_difference:,} 行起发现 {differences} 条给定值与实验不同。"
                           "请确认是否选错实验版本或时间原点", issues)
    elif compared:
        evidence = Finding("控制给定", "已核对", f"{compared} 条合成给定值与对应时刻的实验设置一致")
    elif stimuli:
        evidence = Finding("控制给定", "未检查", "没有带仿真标记的常量或阶跃输入记录")
    result = Finding("回放 CSV", "部分覆盖" if len(latest) < len(known) else "可配对", info)
    return result, set(latest), last, evidence


def _ports(logic, role):
    names, units = logic.get(role + "s"), logic.get(role + "_units")
    if (not isinstance(names, list) or not isinstance(units, dict)
            or not all(isinstance(k, str) and k.strip() for k in names)
            or len(units) != len(names) or units.keys() != set(names)
            or any(u not in ("V", "A", "1") for u in units.values())):
        raise Invalid("控制器端口与单位声明不一致")
    return units


def _stimuli(data, inputs, probes, duration):
    """Check controller inputs, without trying to evaluate feedback or run a solver."""
    if data["inputs"].keys() != inputs.keys():
        raise Invalid("控制器输入与实验输入绑定不一致")
    targets = data["workspace"].get("input_targets", {})
    result = {}
    for key, binding in data["inputs"].items():
        if not isinstance(binding, dict):
            raise Invalid("控制器输入绑定格式错误")
        if binding.keys() == {"probe"}:
            source = binding["probe"]
            if not isinstance(source, str) or probes.get(source) != inputs[key]:
                raise Invalid("反馈探针不存在或单位不一致")
            continue
        if binding.keys() not in ({"value"}, {"initial", "at_ns", "value"}):
            raise Invalid("控制给定需要常量或单次阶跃")
        at = binding.get("at_ns", 0)
        after = binding["value"]
        before = binding.get("initial", after)
        if (type(at) is not int or not 0 <= at <= duration
                or any(type(v) not in (int, float) for v in (before, after))):
            raise Invalid("控制给定的数值或阶跃时间无效")
        if key in targets:
            result[targets[key]] = (at, float(before), float(after))
    return result


def _experiment(path):
    data = _json(_read(path, 4 * 1024**2))
    _plain(data)
    parts = {"circuit", "logic", "inputs", "drives", "settings"}
    required = parts | {"schema", "name"}
    if (data.get("schema") != "vvpulse.loop/1"
            or not required <= data.keys() <= required | {"workspace", "schematic"}
            or not isinstance(data["name"], str) or not data["name"].strip()
            or not all(isinstance(data[k], dict) for k in data.keys() - {"name", "schema"})
            or data["circuit"].get("schema") != "vvpulse.circuit/1"
            or data["logic"].get("schema") != "vvpulse.logic/2"):
        raise Invalid("闭环文件格式或内嵌版本不正确")
    duration = data["settings"].get("duration_ns")
    if type(duration) is not int or not 0 < duration < 2**63:
        raise Invalid("实验时长无效")
    if "workspace" not in data:
        return None, set(), duration, {}
    ws = data["workspace"]
    if not {"project", "targets"} <= ws.keys() <= {"project", "targets", "input_targets", "output_targets"}:
        raise Invalid("实验内嵌设备图或映射字段不完整")
    embedded = Project.from_dict(ws["project"])
    units = {s.id: s.unit for s in embedded.signals}
    probes = {}
    items = data["circuit"].get("probes")
    if not isinstance(items, list):
        raise Invalid("缺少探针列表")
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not item["id"].strip() or item["id"] in probes
                or item.get("kind") not in ("voltage", "current")):
            raise Invalid("实验探针定义无效或重复")
        probes[item["id"]] = "V" if item["kind"] == "voltage" else "A"
    used = set()
    inputs = _ports(data["logic"], "input")
    for field, label, sources in (
        ("targets", "探针", probes),
        ("input_targets", "控制输入", inputs),
        ("output_targets", "控制输出", _ports(data["logic"], "output")),
    ):
        pairs = ws.get(field, {})
        if not isinstance(pairs, dict) or (field == "targets" and not pairs):
            raise Invalid(f"{label}映射缺失或格式错误")
        for index, (source, target) in enumerate(pairs.items(), 1):
            where = f"{label}映射第 {index} 项"
            if source not in sources:
                raise Invalid(where + "引用不存在的来源", target)
            if (not isinstance(target, str) or target not in units
                    or len(target) > 256 or not target.isprintable()):
                raise Invalid(where + "目标信号无效或不存在", target)
            if target in used:
                raise Invalid(where + "重复使用目标信号", target)
            if units[target] != sources[source]:
                raise Invalid(where + "与目标信号单位不一致", target)
            used.add(target)
    return embedded, used, duration, _stimuli(data, inputs, probes, duration)


def _inspect(label, path, cancel, read, *args):
    _cancelled(cancel)
    if path is None:
        return Finding(label, "未提供", "未检查")
    try:
        return read(path, *args)
    except Invalid as exc:
        return Finding(label, "需处理", str(exc), exc.issues)
    except (OSError, ValueError, OverflowError, RecursionError):
        return Finding(label, "未通过", "请检查本地文件、UTF-8 编码、格式及引用")


def inspect_files(project: Project, *, graph: Path | None = None, recording: Path | None = None,
                  experiment: Path | None = None, cancel=None) -> tuple[Finding, ...]:
    """Preserve independent results when another attachment cannot be checked."""
    selected = _inspect("设备图", graph, cancel, _graph)
    results = [selected if isinstance(selected, Finding) else _difference(project, selected, "设备图")]

    # Read the loop first so the CSV can be checked in one pass without storing waveforms.
    loop = _inspect("闭环实验", experiment, cancel, _experiment)
    signals, stimuli = set(), {}
    if isinstance(loop, Finding):
        mapping = [loop]
    else:
        embedded, signals, duration, stimuli = loop
        if embedded is None:
            mapping = [Finding("闭环实验", "未关联", "没有内嵌设备图，无法核对映射")]
        else:
            mapping = [_difference(project, embedded, "实验内嵌图"),
                       Finding("实验映射", "已核对", f"{len(signals)} 项来源、目标与内嵌图单位相符")]

    csv_result = _inspect("回放 CSV", recording, cancel, _recording, project, stimuli, cancel)
    if isinstance(csv_result, Finding):
        return (*results, csv_result, *mapping)
    result, recorded, last, evidence = csv_result
    results.extend((result, *mapping))
    if isinstance(selected, Project):
        absent = recorded - {s.id for s in selected.signals}
        if absent:
            results.append(Finding("记录与设备图", "不匹配", f"所选设备图缺少记录中的 {len(absent)} 路信号",
                                   tuple(SignalIssue(k, "有记录，所选图缺少此信号") for k in sorted(absent))))
    if evidence:
        results.append(evidence)
    if signals:
        missing, extra = signals - recorded, recorded - signals
        if missing or extra or last > duration:
            issues = [SignalIssue(k, "有实验映射，未见记录") for k in sorted(missing)]
            issues.extend(SignalIssue(k, "有记录，实验未映射") for k in sorted(extra))
            results.append(Finding("记录与实验", "请核对",
                                   f"记录缺少 {len(missing)} 路映射，另有 {len(extra)} 路未映射信号。"
                                   + ("记录末时刻超出实验时长，请核对时间原点。" if last > duration else ""),
                                   tuple(issues)))
        else:
            results.append(Finding("记录与实验", "提示", "信号集合一致，无法据此确认记录来自本次实验"))
    return tuple(results)
