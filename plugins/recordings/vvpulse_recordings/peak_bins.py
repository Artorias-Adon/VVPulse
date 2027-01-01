"""R05 peak_bins：波形缩放保峰的独立纯算法草案。

本模块只使用 Python 标准库，不依赖 GUI、文件、设备或网络，也不保存跨调用状态。
函数只选择适合显示的原始采样下标，绝不替换原始波形、游标测量或统计数据。
"""

from __future__ import annotations

from collections.abc import Sequence
from math import isfinite

__all__ = ("peak_bins",)


def _require_sequence(value: object, name: str) -> Sequence[object]:
    """要求非文本 Sequence，返回原对象供只读访问。"""
    if isinstance(value, (str, bytes, bytearray, memoryview)) or not isinstance(
        value, Sequence
    ):
        raise ValueError(f"{name} 必须是非文本 Sequence（如 list、tuple 或 range）")
    return value


def _validate_inputs(
    times: object, values: object, width: int
) -> tuple[Sequence[object], Sequence[object]]:
    """先完整校验输入，再允许调用方开始计算，避免返回半成品。"""
    if type(width) is not int or width <= 0:
        raise ValueError("width 必须是正整数纳秒（精确内建 int，排除 bool）")

    checked_times = _require_sequence(times, "times")
    checked_values = _require_sequence(values, "values")
    if len(checked_times) != len(checked_values):
        raise ValueError("times 与 values 的长度必须相等")

    previous_time: int | None = None
    for index in range(len(checked_times)):
        time_ns = checked_times[index]
        if type(time_ns) is not int:
            raise ValueError(
                f"times[{index}] 必须是整数纳秒（精确内建 int，排除 bool）"
            )
        if previous_time is not None and time_ns <= previous_time:
            raise ValueError(
                f"times 必须严格递增：times[{index}]={time_ns} "
                f"不晚于前一项 {previous_time}"
            )

        value = checked_values[index]
        value_kind = type(value)
        if value_kind is int:
            pass
        elif value_kind is float:
            if not isfinite(value):
                raise ValueError(f"values[{index}] 必须是有限数值")
        else:
            raise ValueError(
                f"values[{index}] 必须是有限 int/float（精确内建类型，排除 bool）"
            )
        previous_time = time_ns

    return checked_times, checked_values


def peak_bins(
    times: Sequence[int],
    values: Sequence[int | float],
    width: int,
) -> list[int]:
    """按固定纳秒桶宽保留每个非空桶的首点、最小、最大、末点原始下标。

    参数
    ----
    times:
        非文本 ``Sequence``，元素为精确内建 ``int`` 纳秒时间（排除 ``bool``
        和子类）。时间必须严格递增；允许负整数时间戳，不排序、不插值、
        不去重、不补齐缺失时刻。时间始终以任意精度整数参与 ``t // width``，
        不转换为浮点数，因而超过 ``2**53`` 的时间仍被精确区分。
    values:
        与 ``times`` 等长的非文本 ``Sequence``，元素为精确内建 ``int`` 或有限
        ``float``（排除 ``bool``、子类和 ``Decimal``/``Fraction`` 等）。整数可
        为任意精度。数值单位由调用方定义；本函数不做换算、滤波、插值或算术
        运算，只用原始数值比较大小。并列按数值相等判断，例如 ``2`` 与 ``2.0``。
    width:
        正整数纳秒桶宽，精确内建 ``int``（排除 ``bool``）。每个时间属于且仅
        属于桶 ``t // width``；Python 的 ``//`` 对负数向下取整。空桶不生成、
        不占位，也不影响输出顺序。

    返回
    ----
    list[int]:
        新的原始下标列表，元素为精确内建 ``int``。对每个非空桶取
        ``{首点, 最早最小点, 最早最大点, 末点}`` 的并集，去重后按原始索引
        升序排列；由于输入时间严格递增，该顺序也就是时序。并列的最小值或
        最大值只保留首次出现的下标；末点即使与更早的极值数值相等也单独保留。
        空输入返回 ``[]``，单点返回 ``[0]``。返回列表与输入不共享存储，修改
        返回值不会影响后续调用。

    规则与边界
    ----------
    * 桶内只有一至两点时，首点、最小、最大、末点的并集自然保留这些点；
      三点及以上的单调桶可能丢弃数值居中的中间点，不会因为桶小就全量返回。
    * 极值并列取最早：只在候选值严格更小或严格更大时更新最小值、最大值下标。
    * 数值比较直接使用 Python 有限 ``int``/``float`` 的原生比较语义，支持
      巨大整数与有限浮点混排；不把整数提前转成浮点，也不对数值做运算。
    * 空桶跳过；极大桶宽可把所有点放入同一桶，最小桶宽 ``1`` 时每个不同
      整数时刻各自成桶。
    * 本函数只供显示选用原始采样下标。它不修改输入，也不替代、删除或改写
      原始波形、游标测量、寻峰统计或其他分析结果。

    异常
    ----
    ValueError:
        ``width`` 不是精确内建正整数；``times`` 或 ``values`` 不是非文本
        ``Sequence``；两者长度不等；时间不是精确内建 ``int``、重复或倒退；
        数值不是精确内建有限 ``int``/``float``。函数先校验全部输入再计算，
        非法输入不会返回部分结果，且不会修改输入。

    单位与复杂度
    ------------
    时间和 ``width`` 的单位均为整数纳秒；返回元素是输入序列的零基下标，
    无数值单位。数值保持调用方原始单位。

    设点数为 ``n``，输出数量为 ``k``。时间为 ``O(n)``；输出空间为 ``O(k)``，
    其中 ``k <= min(n, 4 * 非空桶数)``；除输出外只保存当前桶的常数个状态，
    额外工作空间为 ``O(1)``。不建立完整的桶表，也不复制输入序列。
    """
    checked_times, checked_values = _validate_inputs(times, values, width)

    point_count = len(checked_times)
    if point_count == 0:
        return []

    selected: list[int] = []

    first_index = 0
    last_index = 0
    min_index = 0
    max_index = 0
    current_bucket = checked_times[0] // width
    min_value = checked_values[0]
    max_value = checked_values[0]

    for index in range(1, point_count):
        bucket = checked_times[index] // width
        if bucket != current_bucket:
            selected.extend(
                sorted({first_index, min_index, max_index, last_index})
            )
            current_bucket = bucket
            first_index = index
            last_index = index
            min_index = index
            max_index = index
            min_value = checked_values[index]
            max_value = checked_values[index]
            continue

        value = checked_values[index]
        if value < min_value:
            min_value = value
            min_index = index
        if value > max_value:
            max_value = value
            max_index = index
        last_index = index

    selected.extend(sorted({first_index, min_index, max_index, last_index}))
    return selected
