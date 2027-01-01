"""理想零初值 RC/RL 直流阶跃参考模型（纯算法，无 GUI、文件或设备依赖）。

公式
----
RC 串联电路，电容初始电压为 0 V，t = 0 s 施加直流阶跃 U（V）：

    tau = R * C
    v_C(t) = U * (1 - exp(-t / tau)) = -U * expm1(-t / tau)

RL 串联电路，电感初始电流为 0 A，t = 0 s 施加直流阶跃 U（V）：

    tau = L / R
    i_L(t) = (U / R) * (1 - exp(-t / tau))
           = -(U / R) * expm1(-t / tau)

这里 t >= 0 是相对阶跃时刻的秒数。RC 返回电容电压（V），RL 返回电感
电流（A）。输出始终是零初值理想集中参数模型的解析参考，不是实机测量。

参数
----
mode : str
    必须恰为 ``"RC"`` 或 ``"RL"``（区分大小写）。
R : int 或 float
    电阻，单位欧姆（Ω）；必须有限且严格大于 0，排除 bool。
C_or_L : int 或 float
    RC 时为电容 C，单位法拉（F）；RL 时为电感 L，单位亨利（H）。
    必须有限且严格大于 0，排除 bool。
U : int 或 float
    直流阶跃电压，单位伏特（V）；必须有限，排除 bool；允许 0 和负数。
times : collections.abc.Sequence
    相对阶跃时刻的非负时间序列，单位秒（s）。元素仅限有限 int 或 float，
    排除 bool；拒绝负数和 NaN/无穷。接受 list、tuple、range 等非文本/
    二进制序列，不排序、不去重、不修改输入；空序列合法。

返回
----
(tau_s, values) : tuple[float, tuple[float, ...]]
    ``tau_s`` 为精确时间常数的 binary64 舍入值，单位 s，有限且大于 0。
    ``values`` 与输入时间等长、同序：RC 为电容电压（V），RL 为电感电流
    （A），所有元素均为有限 float。t = 0 时输出精确的 0.0。

数值策略
--------
输入先按实际精确值转换为 ``Fraction``（整数保留全部精度，float 保有其
精确二进制值）。tau、RL 的 U/R 以及每个 t/tau 比值均由精确值计算，
不先把巨大整数时间转成 float。0 < t/tau < 2**-10 时使用数学等价的
交错级数，以有理数求值后再舍入，避免 t/tau 先下溢为 0；常规范围
[2**-10, 60) 转换为 float 后使用 ``math.expm1``；比值 >= 60 时
1 - exp(-t/tau) 已在 binary64 精度内等于 1，直接返回有限稳态幅值。
溢出的参数或结果抛 ``ValueError``，不返回 inf、nan 或半成品。

异常
----
ValueError
    模式非法、数值类型或范围非法、序列容器非法、时间非法、tau 或
    响应幅值非有限，或结果超出有限 binary64 范围。

复杂度
------
时间 O(n)，额外输出空间 O(n)，n = len(times)；不保存跨调用可变状态。
"""

from collections.abc import Sequence
from fractions import Fraction
from math import expm1, isfinite

__all__ = ("step_ref",)

_SMALL_RATIO = Fraction(1, 1024)       # 2**-10
_SATURATION_RATIO = Fraction(60, 1)    # 1 - exp(-60) 的差异远低于 binary64 精度
_SERIES_LAST_INDEX = 10


def _finite_binary64_parameter(value, name, *, positive):
    """验证参数为内置 int/float（非 bool）且处于有限 binary64 范围。"""
    if type(value) not in (int, float):
        raise ValueError(f"{name} 必须为内置 int 或 float，且不能是 bool 或其他类型")
    if type(value) is float:
        if not isfinite(value):
            raise ValueError(f"{name} 必须为有限数")
    else:
        try:
            float(value)
        except OverflowError as exc:
            raise ValueError(f"{name} 超出有限 binary64 范围") from exc
    if positive and value <= 0:
        raise ValueError(f"{name} 必须严格大于 0")
    return value


def _validated_time(value, position):
    """验证单个时间；整数直接保留，绝不先转换为 float。"""
    if type(value) not in (int, float):
        raise ValueError(
            f"times 第 {position} 项必须为内置 int 或 float，且不能是 bool 或其他类型"
        )
    if type(value) is float:
        if not isfinite(value) or value < 0:
            raise ValueError(f"times 第 {position} 项必须为有限非负秒数")
    elif value < 0:
        raise ValueError(f"times 第 {position} 项必须为非负秒数")
    return value


def _tiny_response(scale, ratio):
    """对 0 < ratio < 2**-10 精确求 scale * (1 - exp(-ratio))。

    S = 1 - x/2! + x^2/3! - x^3/4! + ... 在第 10 阶截断。
    对 x < 2**-10，交替级数余项的绝对值小于 x^11/12!；相对误差远低于
    binary64 的半个 ULP，因此最终 float 舍入不受截断影响。
    """
    series = Fraction(1)
    power_over_factorial = Fraction(1)
    for k in range(1, _SERIES_LAST_INDEX + 1):
        power_over_factorial *= -ratio / k
        series += power_over_factorial / (k + 1)
    return float(scale * ratio * series)


def step_ref(mode, R, C_or_L, U, times):
    """返回 (tau_s, values)：零初值 RC 电容电压或 RL 电感电流理想阶跃响应。

    参数
    ----
    mode : str
        "RC" 或 "RL"，区分大小写。
    R : int 或 float
        电阻，单位欧姆（Ω）；有限且严格大于 0，排除 bool。
    C_or_L : int 或 float
        RC 时为电容 C（单位法拉 F），RL 时为电感 L（单位亨利 H）；
        有限且严格大于 0，排除 bool。
    U : int 或 float
        直流阶跃电压，单位伏特（V）；有限，排除 bool；允许 0 和负数。
    times : collections.abc.Sequence
        非负秒序列，元素为有限 int 或 float（排除 bool，整数不受
        binary64 范围限制）。不排序、不去重、不修改输入；空序列合法。

    返回
    ----
    (tau_s, values) : tuple[float, tuple[float, ...]]
        tau_s 为时间常数（秒，s）的 binary64 舍入值，有限且大于 0；
        RC 时 values 为电容电压（V），RL 时为电感电流（A），长度和顺序
        与 times 相同，所有元素有限；t = 0 时输出精确的 0.0。

    异常
    ----
    ValueError
        模式、数值类型、范围、容器、时间、tau、稳态幅值或结果非法/
        非有限，或结果超出有限 binary64 范围。异常前不返回半成品。

    公式：RC 为 -U*expm1(-t/tau)，RL 为 -(U/R)*expm1(-t/tau)；
    完整推导与数值策略见模块文档字符串。不修改输入，不使用文件、GUI、
    设备、网络或全局可变状态。时间复杂度 O(n)，输出空间 O(n)，
    n 为时间点个数。
    """
    if type(mode) is not str or mode not in ("RC", "RL"):
        raise ValueError('mode 必须为字符串 "RC" 或 "RL"')
    _finite_binary64_parameter(R, "R", positive=True)
    storage_name = "C" if mode == "RC" else "L"
    _finite_binary64_parameter(C_or_L, storage_name, positive=True)
    _finite_binary64_parameter(U, "U", positive=False)
    if (
        not isinstance(times, Sequence)
        or isinstance(times, (str, bytes, bytearray, memoryview))
    ):
        raise ValueError("times 必须为非文本/二进制的序列，例如 list、tuple 或 range")

    resistance = Fraction(R)
    storage = Fraction(C_or_L)
    voltage = Fraction(U)
    if mode == "RC":
        tau = resistance * storage
        scale = voltage
    else:
        tau = storage / resistance
        scale = voltage / resistance

    try:
        tau_s = float(tau)
    except OverflowError as exc:
        raise ValueError("时间常数超出有限 float 范围") from exc
    if not isfinite(tau_s) or tau_s <= 0.0:
        raise ValueError("时间常数必须为有限正 float")

    try:
        scale_s = float(scale)
    except OverflowError as exc:
        raise ValueError("响应稳态幅值超出有限 float 范围") from exc
    if not isfinite(scale_s):
        raise ValueError("响应稳态幅值必须为有限 float")

    values = []
    for position, raw_time in enumerate(times, start=1):
        _validated_time(raw_time, position)
        time = Fraction(raw_time)
        if time == 0 or voltage == 0:
            values.append(0.0)
            continue

        ratio = time / tau
        if ratio >= _SATURATION_RATIO:
            value = scale_s
        elif ratio < _SMALL_RATIO:
            try:
                value = _tiny_response(scale, ratio)
            except OverflowError as exc:
                raise ValueError("模型结果超出有限 float 范围") from exc
        else:
            factor = -expm1(-float(ratio))
            if not isfinite(factor) or factor < 0.0 or factor > 1.0:
                raise ValueError("指数计算未得到有限有效因子")
            try:
                value = float(scale * Fraction(factor))
            except OverflowError as exc:
                raise ValueError("模型结果超出有限 float 范围") from exc

        if not isfinite(value):
            raise ValueError("模型结果必须为有限 float")
        values.append(value)

    return tau_s, tuple(values)
