"""T03 buck_ref：理想连续导通降压变换器的参考值。

本模块只计算题面定义的理想模型参考值，不推断实际工作模式，不代表测量值、
具体电路仿真结果或真实设备行为。仅使用 Python 标准库，不访问 GUI、文件、
设备或网络，也不保存跨调用状态。
"""

from __future__ import annotations

from fractions import Fraction
from math import isfinite

__all__ = ("buck_ref",)


def _require_finite_number(name: str, value: object) -> None:
    """仅接受精确的内建 int 或有限 float，排除 bool 和其他数值类型。"""
    kind = type(value)
    if kind is int:
        return
    if kind is float:
        if not isfinite(value):
            raise ValueError(f"{name} 必须为有限数值")
        return
    raise ValueError(f"{name} 必须为有限的内建 int/float，且排除 bool")


def _require_positive(name: str, value: object) -> None:
    _require_finite_number(name, value)
    if not value > 0:
        raise ValueError(f"{name} 必须严格大于 0")


def _to_finite_float(value: Fraction, name: str) -> float:
    """把精确结果一次性舍入为有限 binary64；下溢为零时返回 +0.0。"""
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} 超出有限 binary64 范围") from exc
    if not isfinite(result):
        raise ValueError(f"{name} 必须为有限 binary64 数值")
    if result == 0.0:
        return 0.0
    return result


def buck_ref(
    vin_v: int | float,
    duty: int | float,
    frequency_hz: int | float,
    inductance_h: int | float,
) -> tuple[float, float, float]:
    """计算理想连续导通（CCM）降压参考值，不推断实际工作模式。

    参数
    ----
    vin_v:
        正直流输入电压，单位 V。只接受精确的内建 ``int`` 或有限 ``float``，
        排除 ``bool``、``Decimal``、``Fraction``、复数及自定义子类。
    duty:
        固定占空比，无量纲，闭区间 ``[0, 1]``，包含两端。``-0.0`` 按零处理。
    frequency_hz:
        正开关频率，单位 Hz。零频率即使占空比为零也属非法输入。
    inductance_h:
        正电感，单位 H。

    返回
    ----
    tuple[float, float, float]:
        新建三元组 ``(vout_v, on_time_s, ripple_pp_a)``，按以下顺序：

        - ``vout_v``：平均输出电压 D*vin_v，单位 V；
        - ``on_time_s``：每周期开通时间 D/frequency_hz，单位 s；
        - ``ripple_pp_a``：电感峰峰纹波
          ``(vin_v-vout_v)*duty/(frequency_hz*inductance_h)``，单位 A。

        三个元素始终是有限的内建 ``float``；零结果统一为 ``+0.0``。

    异常
    ----
    ValueError:
        参数类型、有限性或取值范围非法；或者精确结果中的任一项最终正确
        舍入为非有限 binary64。校验失败或结果溢出时不返回部分结果。

    模型假设
    --------
    - 输入为恒定正直流电压，占空比、频率和电感在一个周期及连续周期内固定。
    - 理想无损开关网络，无开关/二极管压降、死区、寄生电阻、电容 ESR/ESL、
      电感饱和或控制延迟等非理想因素。
    - 处于周期稳态，并按题面假设理想连续导通；不提供电容、负载或电感电流，
      因此只返回平均量和题面给出的纹波公式，不返回瞬时波形，也不验证纹波
      是否足够小或实际是否处于 CCM。
    - ``duty=0`` 与 ``duty=1`` 仅是公式允许的代数边界，不据此宣称真实设备
      工作在 CCM；本函数不检查或推断 DCM、BCM、CCM，不计算效率、峰值电流、
      启动暂态或控制器。结果只是理论参考，不是真实设备行为或测量结果。

    数值口径
    --------
    输入 ``float`` 按其实际二进制值精确转为有理数，全部中间运算使用
    ``fractions.Fraction``，三个最终结果分别按 IEEE 754 就近偶数舍入一次
    成为 binary64。函数内不设 epsilon 或额外容差。正的非零精确结果若下溢
    舍入为零，返回 ``+0.0``；任一最终结果为无穷或不可有限表示时，整次调用
    抛出 ``ValueError``，不返回部分结果。

    复杂度
    ------
    算术运算次数和额外空间均为 O(1)（相对于输入个数）；运算代价随输入的
    整数位宽或浮点精度增长。函数不修改输入，也不使用全局可变状态。
    """
    _require_positive("vin_v", vin_v)
    _require_finite_number("duty", duty)
    if not 0 <= duty <= 1:
        raise ValueError("duty 必须位于闭区间 [0, 1]")
    _require_positive("frequency_hz", frequency_hz)
    _require_positive("inductance_h", inductance_h)

    vin = Fraction(vin_v)
    duty_ratio = Fraction(duty)
    frequency = Fraction(frequency_hz)
    inductance = Fraction(inductance_h)

    vout_exact = vin * duty_ratio
    on_time_exact = duty_ratio / frequency
    ripple_exact = (vin - vout_exact) * duty_ratio / (frequency * inductance)

    vout_v = _to_finite_float(vout_exact, "vout_v")
    on_time_s = _to_finite_float(on_time_exact, "on_time_s")
    ripple_pp_a = _to_finite_float(ripple_exact, "ripple_pp_a")
    return (vout_v, on_time_s, ripple_pp_a)
