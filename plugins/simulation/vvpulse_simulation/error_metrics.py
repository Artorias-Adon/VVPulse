"""同单位参考与实测数据的独立误差指标纯函数。"""

from __future__ import annotations

import math
from fractions import Fraction

__all__ = ("error_metrics",)


def _is_finite_number(value: object) -> bool:
    """仅接受有限的内置 int/float，排除 bool 和数值子类。"""
    if type(value) is int:
        return True
    return type(value) is float and math.isfinite(value)


def _validate_mapping(mapping: object, label: str) -> None:
    if type(mapping) is not dict:
        raise ValueError(f"{label}必须是内置 dict")
    for time_ns, value in mapping.items():
        if type(time_ns) is not int or time_ns < 0:
            raise ValueError(f"{label}的时间键必须是非负整数纳秒，不能是 bool")
        if not _is_finite_number(value):
            raise ValueError(
                f"{label}在时刻 {time_ns} 的数值必须是有限 int 或 float，不能是 bool"
            )


def _floor_log2_ratio(numerator: int, denominator: int) -> int:
    """返回正有理数 numerator/denominator 的 floor(log2(...))。"""
    exponent = numerator.bit_length() - denominator.bit_length()
    if exponent >= 0:
        if numerator < (denominator << exponent):
            exponent -= 1
    elif (numerator << -exponent) < denominator:
        exponent -= 1
    return exponent


def _round_half_even_ratio(numerator: int, denominator: int) -> int:
    """把非负精确分数舍入为整数，恰好一半时取偶数。"""
    quotient, remainder = divmod(numerator, denominator)
    twice = remainder << 1
    if twice > denominator or (twice == denominator and (quotient & 1)):
        return quotient + 1
    return quotient


def _rounded_scaled_sqrt(numerator: int, denominator: int, scale: int) -> int:
    """精确舍入 sqrt(numerator/denominator) * 2**scale 为整数。"""
    if scale >= 0:
        scaled_numerator = numerator << (2 * scale)
        scaled_denominator = denominator
    else:
        scaled_numerator = numerator
        scaled_denominator = denominator << (-2 * scale)

    # floor(sqrt(A / B)) == isqrt(floor(A / B))，再与 (s + 1/2)^2 精确比较。
    root_floor = math.isqrt(scaled_numerator // scaled_denominator)
    left = scaled_numerator << 2
    midpoint = (root_floor << 1) + 1
    right = scaled_denominator * midpoint * midpoint
    if left > right or (left == right and (root_floor & 1)):
        return root_floor + 1
    return root_floor


def _fraction_to_float(value: Fraction) -> float:
    """把精确分数一次正确舍入为有限 binary64；溢出抛 OverflowError。"""
    if value == 0:
        return 0.0
    negative = value < 0
    if negative:
        value = -value
    numerator = value.numerator
    denominator = value.denominator
    exponent = _floor_log2_ratio(numerator, denominator)
    if exponent > 1023:
        raise OverflowError

    if exponent >= -1022:
        shift = 52 - exponent
        if shift >= 0:
            significand = _round_half_even_ratio(numerator << shift, denominator)
        else:
            significand = _round_half_even_ratio(numerator, denominator << -shift)
        if significand == (1 << 53):
            significand = 1 << 52
            exponent += 1
        if exponent > 1023:
            raise OverflowError
        result = math.ldexp(float(significand), exponent - 52)
    elif exponent < -1075:
        result = 0.0
    else:
        significand = _round_half_even_ratio(numerator << 1074, denominator)
        result = math.ldexp(float(significand), -1074)

    if not math.isfinite(result):
        raise OverflowError
    return -result if negative else result


def _sqrt_fraction_to_float(value: Fraction) -> float:
    """把非负精确分数的平方根一次正确舍入为有限 binary64。"""
    if value < 0:
        raise ValueError("平方根的被开方数不能为负")
    if value == 0:
        return 0.0
    numerator = value.numerator
    denominator = value.denominator

    # floor(log2(sqrt(x))) == floor(floor(log2(x)) / 2)。
    exponent = _floor_log2_ratio(numerator, denominator) // 2
    if exponent > 1023:
        raise OverflowError

    if exponent >= -1022:
        significand = _rounded_scaled_sqrt(numerator, denominator, 52 - exponent)
        if significand == (1 << 53):
            significand = 1 << 52
            exponent += 1
        if exponent > 1023:
            raise OverflowError
        result = math.ldexp(float(significand), exponent - 52)
    elif exponent < -1075:
        result = 0.0
    else:
        significand = _rounded_scaled_sqrt(numerator, denominator, 1074)
        result = math.ldexp(float(significand), -1074)

    if not math.isfinite(result):
        raise OverflowError
    return result


def _public_error(measured: int | float, reference: int | float, time_ns: int) -> int | float:
    """按 M1 契约计算实测减参考的公开误差。"""
    measured_is_int = type(measured) is int
    reference_is_int = type(reference) is int
    if measured_is_int and reference_is_int:
        return measured - reference
    if not measured_is_int and not reference_is_int:
        error = measured - reference
        if not math.isfinite(error):
            raise ValueError(f"时刻 {time_ns} 的实测减参考结果超出有限范围")
        return error

    # 混合路径保留整数的任意精度和 float 的实际 binary64 值，只舍入最终结果。
    exact = Fraction(measured) - Fraction(reference)
    try:
        return _fraction_to_float(exact)
    except OverflowError:
        raise ValueError(f"时刻 {time_ns} 的混合精度误差溢出有限范围") from None


def _exact_public_error(value: int | float) -> Fraction:
    if type(value) is int:
        return Fraction(value, 1)
    return Fraction.from_float(value)


def error_metrics(
    reference: dict[int, int | float],
    measured: dict[int, int | float],
    start_ns: int,
    end_ns: int,
    steady_start_ns: int,
) -> dict[str, int | float | None]:
    """计算同单位参考值与实测值在显式闭区间内的独立验证误差。

    参数
    ----
    reference:
        内置 ``dict``，键为非负整数纳秒（排除 ``bool``），值为有限内置
        ``int`` 或 ``float``（排除 ``bool``、NaN 和无穷）。它表示参考值。
    measured:
        同样格式的内置 ``dict``，表示实测值。缺少某个参考时刻的键才表示
        该点缺失；键存在而值为 ``None`` 是非法输入，不按缺失处理。
    start_ns, end_ns:
        闭区间 ``[start_ns, end_ns]`` 的两个端点；必须是非负整数，
        ``start_ns <= end_ns``。端点相等表示单点闭区间。
    steady_start_ns:
        稳态统计起点；必须是非负整数且
        ``start_ns <= steady_start_ns <= end_ns``。它只限定统计窗口，
        不自动判断物理稳态。

    返回值
    ------
    dict
        每次调用返回新字典，固定六项：

        * ``common_count`` (``int``)：区间内精确共同时间点的数量。
        * ``reference_coverage`` (``float | None``)：共同点数除以区间内
          参考点数。参考窗口为空时为 ``None``；实测为空但参考窗口非空时
          为 ``0.0``。
        * ``rmse`` (``float | None``)：共同点上实测减参考的均方根误差。
          无共同点时 ``None``。
        * ``peak_abs_error`` (``int | float | None``)：共同点上最大绝对
          误差。类型跟随获胜点的公开误差：纯整数相减为精确 ``int``，
          其他为 ``float``。无共同点时 ``None``。
        * ``peak_time_ns`` (``int | None``)：达到 ``peak_abs_error`` 的
          最早整数纳秒时刻；并列按公开绝对误差显式比较时间戳。无共同点
          时 ``None``。全零误差仍返回 ``0`` 和最早共同时刻。
        * ``steady_mean_error`` (``float | None``)：区间内满足
          ``time_ns >= steady_start_ns`` 的共同点上，实测减参考的算术
          平均有符号误差。该窗口无共同点时为 ``None``。

    数值与边界
    ----------
    仅在两个字典都存在的精确时间键上统计，不插值、不取最近邻、不补零。
    误差方向为 ``measured - reference``。逐点公开误差采用 M1：纯整数任意
    精度精确相减；纯浮点做一次 binary64 减法并拒绝溢出；混合输入按精确
    有理数求差后只做一次 round-to-nearest, ties-to-even 舍入为有限
    binary64，溢出抛 ``ValueError``。精确零为 ``+0.0``；非零下溢保留
    结果符号的零。

    RMSE 的平方和与稳态和均为公开误差上的精确有理累计。RMSE 先精确计算
    均方，再用整数平方根与精确中点比较完成最终 round-to-nearest,
    ties-to-even 舍入，不把均方转换为浮点数再开方；覆盖率和稳态均值也
    各只在最终返回时舍入一次。若最终值超出有限 binary64，整次抛
    ``ValueError``，不返回 ``inf`` 或部分字典。聚合中的精确零返回
    ``+0.0``。

    单位与复杂度
    ------------
    本函数不接收单位，也不换算或推断单位；所有有量纲结果沿用输入数值的
    共同单位。覆盖率为无量纲比值，时间始终为整数纳秒。

    设参考、实测条目数为 ``r``、``m``，区间内参考点数为 ``w``。验证全部
    输入为 O(r + m)；统计扫描为 O(w) 次字典查找。精确整数与有理数运算
    还取决于输入数值的位数，但不进行排序。除这些任意精度中间数外，
    额外空间为 O(1)。函数不修改输入，不读取文件、GUI、设备或网络，
    不使用全局可变状态；非法输入均抛 ``ValueError`` 且不返回部分结果。
    """
    _validate_mapping(reference, "reference")
    _validate_mapping(measured, "measured")
    if type(start_ns) is not int or start_ns < 0:
        raise ValueError("start_ns 必须是非负整数纳秒，不能是 bool")
    if type(end_ns) is not int or end_ns < 0:
        raise ValueError("end_ns 必须是非负整数纳秒，不能是 bool")
    if type(steady_start_ns) is not int or steady_start_ns < 0:
        raise ValueError("steady_start_ns 必须是非负整数纳秒，不能是 bool")
    if start_ns > end_ns:
        raise ValueError("闭区间必须满足 start_ns <= end_ns")
    if not start_ns <= steady_start_ns <= end_ns:
        raise ValueError("稳态起点必须位于闭区间内")

    reference_count = 0
    common_count = 0
    sum_squares = Fraction(0, 1)
    steady_sum = Fraction(0, 1)
    steady_count = 0
    peak_abs_error: int | float | None = None
    peak_time_ns: int | None = None

    for time_ns, reference_value in reference.items():
        if not start_ns <= time_ns <= end_ns:
            continue
        reference_count += 1
        if time_ns not in measured:
            continue

        error = _public_error(measured[time_ns], reference_value, time_ns)
        common_count += 1
        exact_error = _exact_public_error(error)
        sum_squares += exact_error * exact_error

        magnitude = abs(error)
        if (
            peak_time_ns is None
            or magnitude > peak_abs_error
            or (magnitude == peak_abs_error and time_ns < peak_time_ns)
        ):
            peak_abs_error = magnitude
            peak_time_ns = time_ns

        if time_ns >= steady_start_ns:
            steady_count += 1
            steady_sum += exact_error

    coverage = (
        None
        if reference_count == 0
        else _fraction_to_float(Fraction(common_count, reference_count))
    )

    rmse = None
    if common_count:
        try:
            rmse = _sqrt_fraction_to_float(sum_squares / common_count)
        except OverflowError:
            raise ValueError("RMSE 超出有限 binary64 范围") from None

    steady_mean = None
    if steady_count:
        try:
            steady_mean = _fraction_to_float(steady_sum / steady_count)
        except OverflowError:
            raise ValueError("稳态平均误差超出有限 binary64 范围") from None

    return {
        "common_count": common_count,
        "reference_coverage": coverage,
        "rmse": rmse,
        "peak_abs_error": peak_abs_error,
        "peak_time_ns": peak_time_ns,
        "steady_mean_error": steady_mean,
    }
