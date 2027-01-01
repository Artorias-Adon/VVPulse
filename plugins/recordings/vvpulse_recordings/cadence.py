"""R02：精确采样间隔与原始质量计数。

纯函数 ``cadence(rows)`` 只使用 Python 标准库；不排序输入、不展开时间轴、
不读写文件、不访问网络，也不依赖宿主或 SDK。
"""

from decimal import Decimal
from fractions import Fraction
import math


def _is_valid_value(value):
    """返回 value 是否为 bool 或有限的实数。"""
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Fraction):
        return True
    if isinstance(value, Decimal):
        return value.is_finite()
    return False


def _gap_statistics(gaps):
    """就地排序局部间隔列表，返回 (最小值, 精确中位数, 最大值)。"""
    if not gaps:
        return None, None, None

    gaps.sort()
    count = len(gaps)
    middle = count // 2
    if count % 2:
        median = gaps[middle]
    else:
        total = gaps[middle - 1] + gaps[middle]
        if total % 2 == 0:
            median = total // 2
        else:
            median = Fraction(total, 2)
    return gaps[0], median, gaps[-1]


def cadence(rows):
    """单次遍历已按全局时间非递减排列的四元组，返回逐信号统计。

    每个输入行必须是 ``(time_ns, signal, value, quality)`` 四元组。
    输入不合法时抛出 ``ValueError``，不返回部分结果。
    """
    try:
        iterator = iter(rows)
    except TypeError as exc:
        raise ValueError("rows 必须是可迭代的四元组序列") from exc

    stats = {}
    gaps_by_signal = {}
    last_global_ns = None

    while True:
        try:
            row = next(iterator)
        except StopIteration:
            break
        except TypeError as exc:
            raise ValueError("遍历 rows 时发生类型错误") from exc

        if not isinstance(row, tuple) or len(row) != 4:
            raise ValueError("每行必须是长度恰为 4 的 tuple")
        time_ns, signal, value, quality = row

        if (
            isinstance(time_ns, bool)
            or not isinstance(time_ns, int)
            or time_ns < 0
        ):
            raise ValueError("time_ns 必须是非负整数且不能为 bool")
        if last_global_ns is not None and time_ns < last_global_ns:
            raise ValueError("time_ns 必须全局非递减")
        if not isinstance(signal, str):
            raise ValueError("signal 必须是字符串")
        if not _is_valid_value(value):
            raise ValueError("value 必须是 bool 或有限数")
        if not isinstance(quality, str):
            raise ValueError("quality 必须是原始质量字符串")

        entry = stats.get(signal)
        if entry is None:
            stats[signal] = {
                "count": 1,
                "first_ns": time_ns,
                "last_ns": time_ns,
                "min_ns": None,
                "median_ns": None,
                "max_ns": None,
                "quality_counts": {quality: 1},
            }
            gaps_by_signal[signal] = []
        else:
            if time_ns == entry["last_ns"]:
                raise ValueError("同一信号同一时刻不可重复")
            gap = time_ns - entry["last_ns"]
            if gap <= 0:
                raise ValueError("同一信号的相邻间隔必须严格为正")
            entry["count"] += 1
            entry["last_ns"] = time_ns
            gaps_by_signal[signal].append(gap)
            quality_counts = entry["quality_counts"]
            quality_counts[quality] = quality_counts.get(quality, 0) + 1

        last_global_ns = time_ns

    result = {}
    for signal, entry in stats.items():
        min_ns, median_ns, max_ns = _gap_statistics(gaps_by_signal[signal])
        entry["min_ns"] = min_ns
        entry["median_ns"] = median_ns
        entry["max_ns"] = max_ns
        result[signal] = entry
    return result
