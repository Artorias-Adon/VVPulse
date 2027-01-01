"""R03 十进制双记录对照。

公开接口只有 ``compare(a, b, tolerance=0)``。输入是两条已解析记录流，
每条记录为 ``(time_ns, signal, value, quality)``。本模块不读取文件、不访问
网络、不依赖第三方库，也不修改调用者的 Decimal 上下文。
"""

from __future__ import annotations

from decimal import Decimal
import math

__all__ = ["compare"]


def _parse_tolerance(tolerance):
    """校验容差并转成有限的非负 Decimal。"""
    if isinstance(tolerance, bool):
        raise ValueError("tolerance must be a number, not bool")
    if isinstance(tolerance, int):
        result = Decimal(tolerance)
    elif isinstance(tolerance, float):
        if not math.isfinite(tolerance):
            raise ValueError("tolerance must be finite")
        # 以浮点的十进制文本表示读取，而不是读取其二进制精确值。
        result = Decimal(str(tolerance))
    elif isinstance(tolerance, Decimal):
        if not tolerance.is_finite():
            raise ValueError("tolerance must be finite")
        result = tolerance
    else:
        raise ValueError("tolerance must be int, finite float, or finite Decimal")
    if result < 0:
        raise ValueError("tolerance must be non-negative")
    return result


def _normalize_value(value):
    """返回 ``(is_bool, normalized)``；数值统一为精确 Decimal。"""
    if isinstance(value, bool):
        return True, value
    if isinstance(value, int):
        return False, Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("value must be finite")
        # str(float) 是十进制文本形式；构造 Decimal 时不受上下文精度影响。
        return False, Decimal(str(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("value must be finite")
        return False, value
    raise ValueError("value must be bool, int, finite float, or finite Decimal")


def _parse_row(row, side, row_number):
    """校验一行并返回 ``(time_ns, signal, is_bool, value, quality)``。"""
    if not isinstance(row, (tuple, list)) or len(row) != 4:
        raise ValueError(f"{side} row {row_number}: expected a 4-item row")
    time_ns, signal, value, quality = row

    if isinstance(time_ns, bool) or not isinstance(time_ns, int) or time_ns < 0:
        raise ValueError(
            f"{side} row {row_number}: time_ns must be a non-negative int"
        )
    if not isinstance(signal, str):
        raise ValueError(f"{side} row {row_number}: signal must be str")
    if not isinstance(quality, str) or quality == "":
        raise ValueError(f"{side} row {row_number}: quality must be a non-empty str")

    is_bool, normalized = _normalize_value(value)
    return time_ns, signal, is_bool, normalized, quality


def _finish_group(rows, side, time_ns):
    """按信号 ID 排序同刻记录，并拒绝同一侧的重复键。"""
    if len(rows) > 1:
        rows.sort(key=lambda item: item[0])
        previous = None
        for row in rows:
            signal = row[0]
            if previous is not None and signal == previous:
                raise ValueError(
                    f"{side} contains duplicate key ({time_ns!r}, {signal!r})"
                )
            previous = signal
    return rows


def _iter_groups(rows, side):
    """流式校验一条记录流，逐个时间戳产出按信号排序的已校验分组。"""
    try:
        iterator = iter(rows)
    except TypeError as exc:
        raise ValueError(f"{side} must be an iterable of rows") from exc

    seen_any = False
    current_time = 0
    current_rows = []
    row_number = 0

    for row in iterator:
        row_number += 1
        time_ns, signal, is_bool, value, quality = _parse_row(
            row, side, row_number
        )

        if not seen_any:
            current_time = time_ns
            seen_any = True
        elif time_ns < current_time:
            raise ValueError(
                f"{side} row {row_number}: timestamps must be non-decreasing"
            )
        elif time_ns > current_time:
            finished = current_rows
            finished_time = current_time
            current_time = time_ns
            current_rows = []
            yield finished_time, _finish_group(finished, side, finished_time)

        current_rows.append((signal, is_bool, value, quality))

    if seen_any:
        yield current_time, _finish_group(current_rows, side, current_time)


def _within_tolerance(left, right, tolerance):
    """精确判断 ``abs(left - right) <= tolerance``，不使用 Decimal 算术上下文。"""
    if left == right:
        return True
    if tolerance.is_zero():
        return False

    # 判断 tolerance - max + min 的符号。仅存有效数字，避免按指数跨度展开整数。
    high, low = (left, right) if left > right else (right, left)
    columns = {}
    for number, factor in ((tolerance, 1), (high, -1), (low, 1)):
        sign, digits, exponent = number.as_tuple()
        if sign:
            factor = -factor
        for position, digit in enumerate(reversed(digits), exponent):
            if digit:
                columns[position] = columns.get(position, 0) + factor * digit

    # 从低位向高位做整除，余数恒非负。进位在 [-3, 3] 内，
    # 穿过一个或多个空位后只可能为 -1 或 0，故可直接跳过。
    carry = 0
    previous = None
    for position in sorted(columns):
        if previous is not None and position > previous + 1:
            carry //= 10
        carry = (columns[position] + carry) // 10
        previous = position
    return carry >= 0


def _next_group(groups):
    """取下一个分组；没有更多分组时返回 None。"""
    try:
        return next(groups)
    except StopIteration:
        return None


def compare(a, b, tolerance=0):
    """对照两个按时间非递减的记录迭代器，返回差异分组。

    参数
    ----
    a, b:
        四元组迭代器 ``(time_ns, signal, value, quality)``。每一侧的时间必须
        为非负整数且全局非递减，键 ``(time_ns, signal)`` 在单侧不得重复。
    tolerance:
        非负容差，支持非 bool 整数、有限 float、有限 Decimal；默认 0。

    返回
    ----
    dict
        含 ``common``、``equal`` 两个计数，以及 ``only_a``、``only_b``、
        ``type_diff``、``value_diff``、``quality_diff`` 五个键序列。键序列按
        ``(time_ns, signal)`` 升序排列，元素为 ``(time_ns, signal)``。

    异常
    ----
    ValueError
        任一侧出现坏行、时间回退、重复键，或容差非法时抛出。
    """
    tolerance_decimal = _parse_tolerance(tolerance)

    only_a = []
    only_b = []
    type_diff = []
    value_diff = []
    quality_diff = []
    common = 0
    equal = 0

    groups_a = _iter_groups(a, "a")
    groups_b = _iter_groups(b, "b")
    next_a = _next_group(groups_a)
    next_b = _next_group(groups_b)

    while next_a is not None and next_b is not None:
        time_a, rows_a = next_a
        time_b, rows_b = next_b

        if time_a < time_b:
            only_a.extend((time_a, row[0]) for row in rows_a)
            next_a = _next_group(groups_a)
            continue

        if time_b < time_a:
            only_b.extend((time_b, row[0]) for row in rows_b)
            next_b = _next_group(groups_b)
            continue

        # 同一时间戳内，两侧分组均已按 signal 排序，做归并匹配。
        index_a = 0
        index_b = 0
        length_a = len(rows_a)
        length_b = len(rows_b)
        while index_a < length_a and index_b < length_b:
            signal_a, bool_a, value_a, quality_a = rows_a[index_a]
            signal_b, bool_b, value_b, quality_b = rows_b[index_b]

            if signal_a < signal_b:
                only_a.append((time_a, signal_a))
                index_a += 1
                continue
            if signal_b < signal_a:
                only_b.append((time_b, signal_b))
                index_b += 1
                continue

            # 命中共同键：类型差异与值差异互斥，质量差异独立重叠。
            common += 1
            key = (time_a, signal_a)
            is_type_diff = bool_a != bool_b
            is_value_diff = False
            is_quality_diff = quality_a != quality_b

            if is_type_diff:
                pass  # bool 与数值只计类型差异，不继续比较数值。
            elif bool_a:
                is_value_diff = value_a != value_b
            else:
                is_value_diff = not _within_tolerance(
                    value_a, value_b, tolerance_decimal
                )

            if is_type_diff:
                type_diff.append(key)
            if is_value_diff:
                value_diff.append(key)
            if is_quality_diff:
                quality_diff.append(key)
            if not (is_type_diff or is_value_diff or is_quality_diff):
                equal += 1

            index_a += 1
            index_b += 1

        while index_a < length_a:
            only_a.append((time_a, rows_a[index_a][0]))
            index_a += 1
        while index_b < length_b:
            only_b.append((time_b, rows_b[index_b][0]))
            index_b += 1

        next_a = _next_group(groups_a)
        next_b = _next_group(groups_b)

    # 继续耗尽剩余流，确保较晚位置上的坏行也会触发 ValueError。
    while next_a is not None:
        time_a, rows_a = next_a
        only_a.extend((time_a, row[0]) for row in rows_a)
        next_a = _next_group(groups_a)

    while next_b is not None:
        time_b, rows_b = next_b
        only_b.extend((time_b, row[0]) for row in rows_b)
        next_b = _next_group(groups_b)

    return {
        "common": common,
        "equal": equal,
        "only_a": only_a,
        "only_b": only_b,
        "type_diff": type_diff,
        "value_diff": value_diff,
        "quality_diff": quality_diff,
    }
