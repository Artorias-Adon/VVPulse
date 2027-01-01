"""S03 步长收敛对照的独立纯算法草案。

本模块只提供误差指标，不判定是否收敛，不估计收敛阶，也不代表真实设备稳定。
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
import math


def _check_mapping(series: object, label: str) -> Mapping:
    if not isinstance(series, Mapping):
        raise ValueError(f"{label} 必须是从整数纳秒到数值的映射")
    for time_ns, value in series.items():
        if type(time_ns) is not int:
            raise ValueError(f"{label} 的时间键必须是整数纳秒（排除 bool）")
        if type(value) is int:
            continue
        if type(value) is float and math.isfinite(value):
            continue
        raise ValueError(f"{label} 在时刻 {time_ns} 的值必须是有限 int/float（排除 bool）")
    return series


def _abs_error(value: int | float, reference: int | float) -> int | float:
    """返回公开的单点绝对误差；混合类型只在此处舍入一次。"""
    if type(value) is int and type(reference) is int:
        return abs(value - reference)
    if type(value) is float and type(reference) is float:
        try:
            error = abs(value - reference)
        except OverflowError as exc:
            raise ValueError("浮点误差超出有限范围") from exc
        if not math.isfinite(error):
            raise ValueError("浮点误差超出有限范围")
        return error

    # 一侧为任意精度 int、另一侧为 binary64 float：按两者表示的精确有理数求差。
    exact_error = abs(Fraction(value) - Fraction(reference))
    try:
        error = float(exact_error)
    except OverflowError as exc:
        raise ValueError("混合数值误差超出有限浮点范围") from exc
    if not math.isfinite(error):
        raise ValueError("混合数值误差超出有限浮点范围")
    return error


def _public_max(current: int | float | None, candidate: int | float) -> int | float:
    """只在公开的误差数值之间比较；数值相等时优先保留精确整数表示。"""
    if current is None or candidate > current:
        return candidate
    if candidate == current and type(candidate) is int and type(current) is float:
        return candidate
    return current


def _ratio(coarse_error: int | float, fine_error: int | float) -> float | None:
    """由最终公开的最大误差计算有限比值。"""
    if fine_error == 0:
        return None
    exact_ratio = Fraction(coarse_error) / Fraction(fine_error)
    try:
        ratio = float(exact_ratio)
    except OverflowError as exc:
        raise ValueError("粗除细误差比超出有限浮点范围") from exc
    if not math.isfinite(ratio):
        raise ValueError("粗除细误差比超出有限浮点范围")
    return ratio


def convergence(reference: Mapping, coarse: Mapping, fine: Mapping) -> dict:
    """在参考、粗步、细步三组数据的共同整数时刻计算误差指标。

    参数
    ----
    reference, coarse, fine:
        三个只读映射，键为非负或负的精确 ``int`` 纳秒（排除 ``bool``），值为有限
        ``int`` 或 ``float``（排除 ``bool``）。三组数值应表示同一物理量且单位一致。
        只使用三组键的精确交集；不插值、不取最近点、不排序、不增加时间容差。
        所有条目（包括非共同时刻）都会先校验；函数不修改输入。

    返回
    ----
    dict
        新字典，固定四个键：

        ``count``
            共同时间点数，非负整数。
        ``coarse_max_abs_error``
            共同时刻上 ``|coarse(t) - reference(t)|`` 的最大值；与输入数值同单位。
            无共同点时是 ``None``。
        ``fine_max_abs_error``
            共同时刻上 ``|fine(t) - reference(t)|`` 的最大值；与输入数值同单位。
            无共同点时是 ``None``。
        ``ratio``
            ``coarse_max_abs_error / fine_max_abs_error``，无量纲；仅当细误差为零
            或没有共同点时是 ``None``。它不是收敛阶。

    数值规则
    --------
    * 纯整数求差保持任意精度精确整数，误差也为精确 ``int``。
    * 纯浮点保持普通 binary64 减法，误差为有限 ``float``。
    * 混合数值先按两输入的精确有理数求差，再把绝对差一次舍入为有限 ``float``。
    * 两组最大误差按上述公开数值逐点比较（数值相等时优先保留整数表示），不按内部
      精确有理数排序。
    * 比值只用最终公开的两个最大误差计算；用 ``Fraction`` 避免把大整数提前转成
      浮点再相除，最终一次舍入为有限 ``float`` 或返回 ``None``。
    * 任何浮点溢出、混合误差超出有限浮点范围、比值溢出均抛 ``ValueError``。

    非法输入（非映射、非法时间键、``bool``、非有限数、其他值类型或上述溢出）抛
    ``ValueError``，不会返回部分结果。空交集返回 ``count=0``、两项误差和比值均
    为 ``None``。只有一个共同点也正常返回，但单点不能说明趋势。

    单位与复杂度
    ------------
    输入时间单位是纳秒，函数仅在整数键上精确匹配；误差单位与输入数值相同，比值
    无量纲。设三组条目总数 n，时间为期望 O(n)（哈希查找），除输入和返回字典外
    辅助空间为 O(1)（忽略单个大整数/有理数的位数）。

    局限
    ----
    指标只取共同采样点的最大绝对误差，不能发现采样点之间或非共同时刻的偏差，也不
    判断物理系统是否稳定。误差为正负交替的持续振荡可与单调下降序列有相同的最大
    误差和比值；单次比值不能证明收敛、单调改善或收敛阶。
    """
    _check_mapping(reference, "reference")
    _check_mapping(coarse, "coarse")
    _check_mapping(fine, "fine")

    smallest = min((reference, coarse, fine), key=len)
    count = 0
    coarse_max: int | float | None = None
    fine_max: int | float | None = None

    for time_ns in smallest:
        if time_ns not in reference or time_ns not in coarse or time_ns not in fine:
            continue
        count += 1
        coarse_error = _abs_error(coarse[time_ns], reference[time_ns])
        fine_error = _abs_error(fine[time_ns], reference[time_ns])
        coarse_max = _public_max(coarse_max, coarse_error)
        fine_max = _public_max(fine_max, fine_error)

    if count == 0:
        return {
            "count": 0,
            "coarse_max_abs_error": None,
            "fine_max_abs_error": None,
            "ratio": None,
        }

    assert coarse_max is not None and fine_max is not None
    return {
        "count": count,
        "coarse_max_abs_error": coarse_max,
        "fine_max_abs_error": fine_max,
        "ratio": _ratio(coarse_max, fine_max),
    }
