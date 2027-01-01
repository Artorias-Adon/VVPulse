"""Read-only review of decoded CSV fields, separate from replay samples."""
from decimal import Decimal, InvalidOperation
import re
from heapq import merge
from itertools import groupby
from json import dumps

REASONS = {"only_a": "仅 A", "only_b": "仅 B", "type_diff": "类型",
           "value_diff": "值", "quality_diff": "质量"}


def tolerance(text):
    if not isinstance(text, str) or not re.fullmatch(
            r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text.strip()):
        raise ValueError("容差请输入非负十进制数，可使用 e 指数，不允许分隔符。")
    try:
        number = Decimal(text.strip())
        if number.is_finite() and number >= 0:
            return number
    except InvalidOperation:
        pass
    raise ValueError("容差请输入非负有限十进制数。")


def _rows(source, check, *, exact, mapping=None):
    if source is None:
        raise ValueError("缺少 CSV 原始字段，请重新打开录制文件。")
    for row in source.rows:
        check()
        s = row.sample
        value = s.value
        if exact and type(value) is not bool:
            try:
                value = Decimal(row.raw_value_text.strip())
            except InvalidOperation as exc:
                raise ValueError(f"CSV 第 {row.csv_line} 行，无法精确转换数值。") from exc
        yield s.timestamp_ns, s.signal if mapping is None else mapping[s.signal], value, row.raw_quality_text


def _text(value):
    if value is None:
        return ""
    if getattr(value, "denominator", 1) == 2:
        return f"{value.numerator // 2}.5"
    return str(value)


def statistics(source, check):
    from .cadence import cadence
    result = cadence(_rows(source, check, exact=False))
    rows = []
    for signal in source.recording.project.signals:
        check()
        item = result.get(signal.id)
        metrics = (("0", "", "", "", "", "", "") if item is None else (
            str(item["count"]), *(_text(item[k + "_ns"]) for k in
                                  ("first", "last", "min", "median", "max")),
            dumps(item["quality_counts"], ensure_ascii=False)))
        rows.append((signal.id, signal.name, *metrics))
    return rows


def _details(source, keys, check, mapping=None):
    found = {}
    for row in source.rows:
        check()
        signal = row.sample.signal
        key = row.sample.timestamp_ns, signal if mapping is None else mapping[signal]
        if key in keys:
            found[key] = (dumps(row.raw_value_text, ensure_ascii=False),
                          dumps(row.raw_quality_text, ensure_ascii=False))
            if len(found) == len(keys):
                break
    return found


def _tagged(entries, name):
    for key in entries:
        yield key, name


def validate_mapping(a, b, pairs):
    """Require an explicit one-to-one B -> A mapping for every recorded B signal."""
    if a is None or b is None:
        raise ValueError("缺少 CSV 原始字段。")
    if pairs is None:
        if a.recording.project is not b.recording.project:
            raise ValueError("不同工程实例需要显式映射并核对单位和时基。")
        return None
    left = {s.id: s.unit for s in a.recording.project.signals}
    right = {s.id: s.unit for s in b.recording.project.signals}
    mapping, used = {}, set()
    for src, dst in pairs:
        if src not in b.by_signal or dst not in left:
            raise ValueError("映射包含未知信号。")
        if src in mapping or dst in used:
            raise ValueError("信号映射必须一一对应。")
        if not right[src].strip() or right[src] != left[dst]:
            raise ValueError("单位缺失或不兼容，不能跨工程对照。")
        mapping[src] = dst
        used.add(dst)
    if mapping.keys() != b.by_signal.keys():
        raise ValueError("请映射 B 的每个已采样信号。")
    return mapping


def difference(a, b, limit, check, *, pairs=None):
    from .compare import compare
    mapping = validate_mapping(a, b, pairs)
    result = compare(_rows(a, check, exact=True), _rows(b, check, exact=True, mapping=mapping), limit)
    summary = [f"共同 {result['common']}", f"一致 {result['equal']}"]
    summary.extend(f"{label} {len(result[key])}" for key, label in REASONS.items())
    streams = [_tagged(result[name], name) for name in REASONS]
    reasons = {}
    for key, group in groupby(merge(*streams, key=lambda pair: pair[0]), key=lambda pair: pair[0]):
        check()
        reasons[key] = "、".join(REASONS[name] for _, name in group)
        if len(reasons) == 200:
            break
    total = result["common"] - result["equal"] + len(result["only_a"]) + len(result["only_b"])
    summary.append(f"差异 {total} 键" + ("（仅列前 200）" if total > 200 else ""))
    left = _details(a, reasons, check) if reasons else {}
    right = _details(b, reasons, check, mapping) if reasons else {}
    if mapping is not None:
        reverse = {v: k for k, v in mapping.items()}
    missing = ("未采样", "")
    rows = [(str(key[0]), key[1], reason, *left.get(key, missing), *right.get(key, missing))
            for key, reason in reasons.items()]
    if mapping is not None:
        rows = [(*row, reverse.get(row[1], "")) for row in rows]
    return "  ·  ".join(summary[:4]) + "\n" + "  ·  ".join(summary[4:]), rows


def compare_report(a, b, limit, check, *, pairs=None):
    if pairs is None:
        summary, rows = difference(a, b, limit, check)
        summary = summary.replace("一致 ", "原键相同 ")
        state = "仅在 A 工程定义下比较原始字段。B 所属工程、单位和时间基准未经核实。"
    else:
        summary, rows = difference(a, b, limit, check, pairs=pairs)
        state = "用户确认文件归属及相同时间基准。单位按工程声明逐字匹配，不换算。"
    details = [state, f"绝对容差 {limit}"]
    for side, src in (("A", a), ("B", b)):
        details.extend((f"{side}  {src.path}", f"记录实例 {src.record_id}",
                        f"解析所用工程 {src.recording.project.name}"))
    if pairs is not None:
        units = {s.id: s.unit for s in b.recording.project.signals}
        for key, target in pairs:
            check()
            details.append(f"B {key!r} → A {target!r}   {units[key]!r}")
    return summary, rows, "\n".join(details), b.path.name


def peaks(channel, span, columns, check):
    from .peak_bins import peak_bins
    width = max(1, (span + columns) // columns)
    times, values = [], []
    for sample in channel:
        check()
        if type(sample.value) is bool:
            return width, None
        times.append(sample.timestamp_ns)
        values.append(sample.value)
    selected = peak_bins(times, values, width)
    check()
    return width, selected
