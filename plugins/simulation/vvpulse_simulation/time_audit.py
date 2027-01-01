"""S01 time_audit：时钟与量程审计的纯算法草案。

本模块只使用 Python 标准库，不访问文件、GUI、设备或网络，也不保存跨调用状态。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Set
from math import isfinite
from typing import NamedTuple

__all__ = ("TimeAudit", "time_audit")


class TimeAudit(NamedTuple):
    """按原行顺序返回的审计结果。

    字段顺序固定，可直接解包为五个元组：

    - corrected_ns: 校正后的整数纳秒时间，长度与原行数相同。
    - duplicate_rows: 与紧邻前一行时间相同的原行零基下标。
    - regression_rows: 相对紧邻前一行时间倒退的原行零基下标。
    - long_gap_rows: 相对紧邻前一行间隔严格大于期望周期的原行零基下标。
    - out_of_range_rows: 数值不在闭区间 [lower, upper] 内的原行零基下标。
    """

    corrected_ns: tuple[int, ...]
    duplicate_rows: tuple[int, ...]
    regression_rows: tuple[int, ...]
    long_gap_rows: tuple[int, ...]
    out_of_range_rows: tuple[int, ...]


def _require_finite_number(value: object, name: str) -> None:
    """只接受精确的内建 int 或有限 float；int 不转成 float。"""
    kind = type(value)
    if kind is int:
        return
    if kind is float:
        if not isfinite(value):
            raise ValueError(f"{name} 必须为有限数值")
        return
    raise ValueError(f"{name} 必须为有限 int/float，且排除 bool")


def time_audit(
    rows: Iterable[Sequence[object]],
    period_ns: int,
    offset_ns: int,
    lower: int | float,
    upper: int | float,
) -> TimeAudit:
    """按原行顺序审计一路时间与数值量程，不排序、不修改输入。

    参数
    ----
    rows:
        有序可迭代对象，每行是长度为 2 的序列 ``(raw_ns, value)``。
        ``raw_ns`` 是原始非负整数纳秒；``value`` 是有限 ``int`` 或 ``float``。
        不接受字符串、字节、映射或集合作为行容器或单行。一次性迭代器会被消费；
        传入的列表、元组及其中的行不会被修改。
    period_ns:
        期望采样周期，正整数纳秒，排除 ``bool``。
    offset_ns:
        整数时间偏移，单位纳秒，可为任意符号和大小，排除 ``bool``。
        校正时间按 ``corrected_ns = raw_ns + offset_ns`` 计算，允许为负。
    lower, upper:
        数值量程的闭区间上下限，有限 ``int`` 或 ``float``，排除 ``bool``；
        要求 ``lower <= upper``。与 ``value`` 使用调用方原始数值单位，不做换算。

    返回
    ----
    TimeAudit:
        ``(corrected_ns, duplicate_rows, regression_rows, long_gap_rows,
        out_of_range_rows)``。五个字段都是不可变元组，异常列表保存原行零基下标；
        空输入返回五个空元组，单点输入只产生一个校正时间并可报告越界。

    判定口径
    --------
    - 重复、倒退、长间隔都只用当前行与紧邻前一行比较。重复仅指
      ``raw_ns[i] == raw_ns[i-1]``，**不是全局去重**；逆序后再次出现历史时刻
      只按当前相邻关系判定。
    - 相邻差值 ``delta = raw_ns[i] - raw_ns[i-1]``：``delta == 0`` 记重复；
      ``delta < 0`` 记倒退；``delta > period_ns`` 记长间隔；``0 < delta <=
      period_ns`` 不报时间异常。三类时间异常互斥。
    - 量程只检查 ``value``：``value < lower`` 或 ``value > upper`` 才报告；
      等于任一边界不报告，不设容差。越界与时间异常相互独立，可同时命中同一行。
    - ``raw_ns``、``period_ns``、``offset_ns`` 和校正时间始终用精确整数运算；
      整数不会转成浮点数，也不对整数调用浮点有限性检测，因而支持任意大整数及
      超过 ``2**53`` 的纳秒时间戳。量程比较直接在原 ``value`` 与上下限之间进行。

    异常
    ----
    ValueError:
        时间、周期或偏移不是所要求的精确 ``int``（含 ``bool``），原始时间为负，
        数值或上下限不是有限 ``int``/``float``，量程上下界颠倒，或行结构非法。
        校验失败不返回部分结果。

    单位
    ----
    所有时间参数、时间戳、周期和校正时间均为整数纳秒；数值、``lower`` 和
    ``upper`` 保持调用方原始数值单位，不换算为秒、毫秒或其他单位。

    复杂度
    ------
    时间 ``O(n)``，空间 ``O(n)``（校正时间和异常下标输出）；除输出外只保存
    上一行原始时间等常数个临时值，不排序、不去重、不插值、不推算丢包。
    """
    if type(period_ns) is not int or period_ns <= 0:
        raise ValueError("period_ns 必须为正整数纳秒（排除 bool）")
    if type(offset_ns) is not int:
        raise ValueError("offset_ns 必须为整数纳秒（排除 bool）")
    _require_finite_number(lower, "lower")
    _require_finite_number(upper, "upper")
    if lower > upper:
        raise ValueError("lower 不能大于 upper")

    if isinstance(rows, (str, bytes, bytearray, memoryview, Mapping, Set)):
        raise ValueError("rows 必须是有序可迭代的行序列")
    try:
        iterator = iter(rows)
    except TypeError:
        raise ValueError("rows 必须是有序可迭代的行序列") from None

    corrected_ns: list[int] = []
    duplicate_rows: list[int] = []
    regression_rows: list[int] = []
    long_gap_rows: list[int] = []
    out_of_range_rows: list[int] = []
    previous_raw: int | None = None

    for index, row in enumerate(iterator):
        if (
            isinstance(row, (str, bytes, bytearray, memoryview, Mapping, Set))
            or not isinstance(row, Sequence)
        ):
            raise ValueError(f"rows[{index}] 必须是长度为 2 的 (raw_ns, value) 序列")
        if len(row) != 2:
            raise ValueError(f"rows[{index}] 必须包含且仅包含 raw_ns 和 value 两项")
        raw = row[0]
        value = row[1]
        if type(raw) is not int or raw < 0:
            raise ValueError(f"rows[{index}].raw_ns 必须为非负整数纳秒（排除 bool）")
        _require_finite_number(value, f"rows[{index}].value")

        corrected_ns.append(raw + offset_ns)
        if value < lower or value > upper:
            out_of_range_rows.append(index)

        if previous_raw is not None:
            delta = raw - previous_raw
            if delta == 0:
                duplicate_rows.append(index)
            elif delta < 0:
                regression_rows.append(index)
            elif delta > period_ns:
                long_gap_rows.append(index)
        previous_raw = raw

    return TimeAudit(
        tuple(corrected_ns),
        tuple(duplicate_rows),
        tuple(regression_rows),
        tuple(long_gap_rows),
        tuple(out_of_range_rows),
    )
