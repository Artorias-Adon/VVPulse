"""L02 多拍参考轨迹：先输出旧状态，再更新并限幅。"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
import math

__all__ = ("delay_trace",)


def _number(value: object, name: str) -> int | float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} 必须是有限的 int 或 float，且不能是 bool")
    if type(value) is float and not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值")
    return value


def _finite_float(value: Fraction) -> float:
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("中间结果超出有限 binary64 范围") from exc
    if not math.isfinite(result):
        raise ValueError("中间结果超出有限 binary64 范围")
    return result


def _multiply(left: int | float, right: int | float) -> int | float:
    if type(left) is int and type(right) is int:
        return left * right
    if type(left) is float and type(right) is float:
        result = left * right
        if not math.isfinite(result):
            raise ValueError("乘法中间结果超出有限 binary64 范围")
        return result
    return _finite_float(Fraction(left) * Fraction(right))


def _add(left: int | float, right: int | float) -> int | float:
    if type(left) is int and type(right) is int:
        return left + right
    if type(left) is float and type(right) is float:
        result = left + right
        if not math.isfinite(result):
            raise ValueError("加法中间结果超出有限 binary64 范围")
        return result
    return _finite_float(Fraction(left) + Fraction(right))


def delay_trace(
    inputs: Sequence[int | float],
    gain: int | float,
    lower: int | float,
    upper: int | float,
    initial: int | float,
) -> tuple[tuple[int | float, ...], int | float]:
    """按原任务书计算多拍限幅状态轨迹。

    逐拍先输出当前旧状态，再按 ``gain * x`` 与旧状态相加，最后限幅作为
    新状态。本函数不涉及时间戳、事件配对、插值或时钟同步。

    参数:
        inputs: 有限 ``Sequence``，按索引顺序提供每拍输入；允许 ``list``、
            ``tuple``、``range`` 等，拒绝字符串、字节、映射、集合和迭代器。
        gain: 增益，可为负或零。
        lower: 闭区间下界，不得大于 ``upper``。
        upper: 闭区间上界，允许与 ``lower`` 相等。
        initial: 初值，必须位于闭区间 ``[lower, upper]`` 内。

    上述数值均只接受有限 ``int`` 或 ``float``，并排除 ``bool``；整数不设
    固定位宽，任意有限大小均可。

    返回:
        ``(outputs, final_state)``。``outputs`` 是与输入等长的元组，第 k 项
        是第 k 拍更新前的旧状态；``final_state`` 是处理完所有输入后的状态。
        空输入返回 ``((), initial)``。

    数值规则:
        - 纯整数运算保持精确整数。
        - 纯 float 运算保持普通 binary64 行为。
        - 混合 int/float 的乘法与加法分别把精确有理结果单次舍入为有限
          binary64，不合并成一次乘加，也不先转换大整数再运算。
        - 乘法与加法结果分别在限幅前检查有限性；任一中间溢出均抛
          ``ValueError``，即使限幅本会得到界内值。
        - 限幅使用闭区间比较，不引入额外容差或舍入。

    单位:
        所有数值使用同一无名单位，不做单位换算；没有时间参数或纳秒输出。

    异常:
        非法容器、非法类型、非有限浮点、上下界无序、初值越界、元素非法或
        中间溢出均抛 ``ValueError``。失败时不返回部分结果，也不修改 inputs。

    复杂度:
        时间 O(n)；返回输出元组需 O(n) 空间，除输入输出及数值自身位宽外，
        额外状态为 O(1)。本函数无全局可变状态、文件、设备或 GUI 依赖。
    """
    gain = _number(gain, "gain")
    lower = _number(lower, "lower")
    upper = _number(upper, "upper")
    initial = _number(initial, "initial")

    if lower > upper:
        raise ValueError("上下界必须满足 lower <= upper")
    if initial < lower or initial > upper:
        raise ValueError("初值必须位于闭区间 [lower, upper] 内")
    if isinstance(inputs, (str, bytes, bytearray, memoryview)) or not isinstance(
        inputs, Sequence
    ):
        raise ValueError("inputs 必须是有限 Sequence，不能是字符串、字节、映射、集合或迭代器")

    state = initial
    outputs: list[int | float] = []
    for index, value in enumerate(inputs):
        current = _number(value, f"inputs[{index}]")
        outputs.append(state)
        product = _multiply(gain, current)
        updated = _add(state, product)
        if updated < lower:
            state = lower
        elif updated > upper:
            state = upper
        else:
            state = updated

    return tuple(outputs), state
