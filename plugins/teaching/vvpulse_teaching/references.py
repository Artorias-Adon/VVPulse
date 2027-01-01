"""Teaching-only adapters for the three accepted analytical references.

No GUI, device or project access. Manual times are seconds. Generated sample
timestamps are integer ns on a separate synthetic clock. Only elapsed time is
converted to seconds. A result is published only after the complete run.
"""
from __future__ import annotations

from concurrent.futures import CancelledError
from dataclasses import dataclass
from decimal import Decimal
import json
from math import isfinite
import re
from threading import Event

from .buck_ref import buck_ref
from .lc_ref import lc_ref
from .step_ref import step_ref


MAX_POINTS = 100_000
MAX_FIELD = 65_536  # Fits the complete r1 10**0 through 10**308 audit sequence.
PAGE = 32
_BATCH = 256
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_INTEGER = re.compile(r"[+-]?[0-9]+")


@dataclass(frozen=True)
class Lesson:
    name: str
    fields: tuple[str, ...]
    defaults: tuple[str, ...]
    times: str
    guide: str
    signals: tuple[tuple[str, str, str], ...]
    constants: tuple[tuple[str, str, str], ...]


_V = ("v_C", "电容电压", "V")
_I = ("i_L", "电感电流", "A")
_TAU = ("tau_s", "时间常数 τ", "s")
LESSONS = {
    "RC": Lesson("T01   RC 阶跃", ("电阻 R (Ω)", "电容 C (F)", "阶跃 U (V)"),
                 ("2", "0.5", "4"), "0, 1e-20, 0.5, 1, 2, 5",
                 "电容初压为零。τ = RC，经过一个 τ，电压约为阶跃值的 63.2%。", (_V,), (_TAU,)),
    "RL": Lesson("T01   RL 阶跃", ("电阻 R (Ω)", "电感 L (H)", "阶跃 U (V)"),
                 ("2", "2", "4"), "0, 1e-20, 0.5, 1, 2, 5",
                 "电感初流为零。τ = L/R，经过一个 τ，电流约为稳态值 U/R 的 63.2%。", (_I,), (_TAU,)),
    "LC": Lesson("T02   LC 自由振荡 · r1", ("电感 L (H)", "电容 C (F)", "初压 U (V)"),
                 ("1", "1", "2"), "0, 1.5707963267948966, 3.141592653589793, 6.283185307179586",
                 "理想无损，初流为零，放电为正。周期为 2π√(LC)，总能量为 CU²/2。", (_V, _I),
                 (("energy_j", "总能量", "J"),)),
    "BUCK": Lesson("T03   理想降压", ("输入 Vin (V)", "占空比 D", "频率 f (Hz)", "电感 L (H)"),
                   ("12", "0.5", "1000", "0.001"), "",
                   "只计算理想连续导通稳态。D 可取 0 或 1，不能据此推断实际导通模式。",
                   (), (("vout_v", "平均输出电压", "V"), ("on_time_s", "开通时间", "s"),
                        ("ripple_pp_a", "电感峰峰纹波", "A"))),
}


@dataclass(frozen=True)
class Request:
    """An immutable copy of the form. Grid is (origin_ns, step_ns, count)."""
    mode: str
    fields: tuple[str, ...]
    seconds: str = ""
    grid: tuple[str, str, str] | None = None


def example(mode):
    lesson = LESSONS[mode]
    return Request(mode, lesson.defaults, lesson.times)


class InputError(ValueError):
    """Only safe, localized messages are shown to the user."""


def _number(raw, field):
    if not isinstance(raw, str) or len(raw) > MAX_FIELD:
        raise InputError(f"{field} 每栏最多 {MAX_FIELD} 个字符，请缩短后重试。")
    token = raw.strip()
    if not token:
        raise InputError(f"缺少{field}，请填写数值。")
    if _INTEGER.fullmatch(token):
        # int(str) may reject a perfectly valid 19,917-digit phase input.
        return int(Decimal(token)) if len(token) > 600 else int(token)
    if not _NUMBER.fullmatch(token):
        raise InputError(f"{field} 格式无效，请用数字、小数点或科学计数法。")
    result = float(token)
    if not isfinite(result) or (result == 0 and re.search("[1-9]", token.lower().split("e")[0])):
        raise InputError(f"{field} 超出可表示的浮点范围，请调整数值。")
    return result


def _check(stop):
    if stop is not None and stop.is_set():
        raise CancelledError


def _times(request, stop):
    if request.grid is None:
        text = request.seconds
        if not isinstance(text, str) or len(text) > MAX_FIELD:
            raise InputError(f"手输时间最多 {MAX_FIELD} 个字符，长序列请用纳秒网格。")
        if text.strip() == "[]":
            return (), None
        values = []
        for i, token in enumerate(re.split("[,，]", text), 1):
            _check(stop)
            t = _number(token, f"时间第 {i} 项")
            if t < 0:
                raise InputError(f"时间第 {i} 项为负，请输入非负秒数。")
            values.append(t)
        return tuple(values), None

    if request.seconds or len(request.grid) != 3:
        raise InputError("请选择一种时间输入方式。")
    grid = []
    for text, name in zip(request.grid, ("原点", "间隔", "点数"), strict=True):
        if not isinstance(text, str) or not re.fullmatch("[0-9]{1,32}", text.strip()):
            raise InputError(f"{name}须为 1 至 32 位非负整数。")
        grid.append(int(text))
    origin, step, count = grid
    if not step or count > MAX_POINTS:
        raise InputError(f"间隔应为正整数，点数须在 0 至 {MAX_POINTS} 之间。")
    values = []
    for i in range(count):
        if i % _BATCH == 0:
            _check(stop)
        # Never subtract float epochs. Preserve integral seconds as ints.
        offset = i * step
        seconds, rem = divmod(offset, 1_000_000_000)
        if rem:
            seconds = offset / 1_000_000_000
            num, den = seconds.as_integer_ratio()
            if abs(num * 1_000_000_000 - offset * den) * 2 >= den:
                raise InputError(f"第 {i+1} 点换算为秒将丢失纳秒精度，请缩短时段或改用整秒。")
        values.append(seconds)
    return tuple(values), (origin, step)


@dataclass(frozen=True)
class Result:
    mode: str
    parameters: tuple
    times: tuple
    clock: tuple[int, int] | None
    columns: tuple[tuple[float, ...], ...]
    constants: tuple[float, ...]

    def stamp(self, i):
        origin, step = self.clock
        return origin + i * step

    @property
    def pages(self):
        return max(1, (len(self.times) + PAGE - 1) // PAGE)

    def indices(self, page):
        if not 0 <= page < self.pages:
            raise IndexError("页码超出范围")
        return range(page * PAGE, min(len(self.times), (page+1) * PAGE))


def _compute(mode, args, times, stop):
    """Bound cancellation latency between calls without changing LC batch precision.

    r1 selects its starting precision from the largest time in the *whole* input.
    Every LC block therefore also evaluates that same valid point. The redundant
    last result is excluded, leaving all original positions, including repeats.
    """
    if mode == "BUCK":
        return (), buck_ref(*args)
    lc = mode == "LC"
    split = stop is not None and len(times) > _BATCH
    anchor = (max(times),) if lc and split else ()
    width = _BATCH if split else max(len(times), 1)
    columns = [[] for _ in LESSONS[mode].signals]
    for start in range(0, max(len(times), 1), width):
        _check(stop)
        block = times[start:start + width]
        if lc:
            volts, amps, scalar = lc_ref(*args, block + anchor)
            output = (volts, amps)
        else:
            scalar, values = step_ref(mode, *args, block)
            output = (values,)
        for column, data in zip(columns, output, strict=True):
            if len(data) != len(block) + len(anchor):
                raise RuntimeError("incomplete reference")
            column.extend(data[:len(block)])
    return tuple(map(tuple, columns)), (scalar,)


def calculate(request: Request, stop: Event | None = None) -> Result:
    """Compute exact signed outputs for the requested synthetic lesson or fail atomically."""
    _check(stop)
    lesson = LESSONS.get(request.mode)
    if lesson is None or len(request.fields) != len(lesson.fields):
        raise InputError("课程或参数数量不匹配，请恢复示例后重试。")
    params = tuple(_number(t, name) for t, name in zip(request.fields, lesson.fields, strict=True))
    if request.mode == "BUCK":
        if request.grid is not None or request.seconds:
            raise InputError("降压稳态课不接受采样时刻。")
        times, clock = (), None
        if not 0 <= params[1] <= 1:
            raise InputError("占空比 D 应在 0 至 1 之间，含两个端点。")
        positive = (0, 2, 3)
    else:
        times, clock = _times(request, stop)
        positive = (0, 1)
    for i in positive:
        if params[i] <= 0:
            raise InputError(f"{lesson.fields[i]} 必须大于 0，请修改后重算。")
    try:
        columns, constants = _compute(request.mode, params, times, stop)
    except (ValueError, ArithmeticError) as exc:
        if "precision limit" in str(exc):
            raise InputError("LC 相位无法在 20000 位精度预算内分辨，请调整时刻或 L、C 后重算。") from None
        if "pi calculation" in str(exc):
            raise InputError("LC 相位归约未收敛，请检查参数和时刻。") from None
        raise InputError("参数、时间常数或结果超出有限 binary64 范围，请核对量纲与数量级。") from None
    _check(stop)
    return Result(request.mode, params, times, clock, columns, constants)


def display(value):
    """Round-trip binary64, exact integer text even above the interpreter str limit."""
    if type(value) is int and value.bit_length() > 1900:
        return str(Decimal(value))
    return str(value)


def _json_number(value):
    # Preserve the integer type explicitly when a reader cannot safely use int(str).
    if type(value) is int and value.bit_length() > 1900:
        return {"integer_decimal": display(value)}
    return value


def preview(result, page=0):
    """One complete, labelled page of the private UTF-8 JSON preview. Never writes a file."""
    lesson = LESSONS[result.mode]
    doc = {
        "schema": "vvpulse-teaching.reference-preview/1",
        "source": "教学合成 · 解析参考",
        "lesson": lesson.name,
        "assumptions": lesson.guide,
        "parameters": {k: _json_number(x) for k, x in zip(lesson.fields, result.parameters, strict=True)},
        "constants": [{"id": key, "name": name, "unit": unit, "value": x}
                      for (key, name, unit), x in zip(lesson.constants, result.constants, strict=True)],
    }
    if lesson.signals:
        doc["time_basis"] = "相对起点，单位 s"
        if result.clock is not None:
            doc["clock"] = dict(origin_ns=result.clock[0], interval_ns=result.clock[1])
        doc["signals"] = [dict(id=k, name=n, unit=u) for k, n, u in lesson.signals]
        doc.update(page=page+1, pages=result.pages, points=len(result.times), rows=[])
        for i in result.indices(page):
            row = {"index": i, "time_s": _json_number(result.times[i])}
            if result.clock is not None:
                row["timestamp_ns"] = result.stamp(i)
            for (key, _, _), column in zip(lesson.signals, result.columns, strict=True):
                row[key] = column[i]
            doc["rows"].append(row)
    return json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2)


def sample_rows(signals, snapshot):
    """Render a complete synthetic frame, matching only unmodified signal IDs."""
    for signal in signals:
        key = signal.id
        prefix = (key, signal.node, signal.unit or "未标单位")
        if key not in snapshot:
            yield (*prefix, "未采样", "—", "—")
            continue
        sample = snapshot[key]
        if sample.signal != key:
            raise InputError("合成快照的信号 ID 不匹配，请重新载入示例。")
        yield (*prefix, display(sample.value), display(sample.timestamp_ns), sample.quality)
