"""R04 seek_frame：按整数纳秒定位不晚于目标的最后一个样本。

本模块只使用 Python 标准库，不访问文件、GUI、设备或网络，也不保存跨调用状态。
"""

from __future__ import annotations

from bisect import bisect_right

__all__ = ("FrameIndex", "seek_frame")


def _validated_times(times_ns: object) -> tuple[int, ...]:
    """把内置 list/tuple 规整为内部元组并验证时间表，返回不可变元组。"""
    kind = type(times_ns)
    if kind is tuple:
        times = times_ns
    elif kind is list:
        # 只在这里复制一次；之后的验证和查询都只读取这个不可变元组。
        times = tuple(times_ns)
    else:
        raise ValueError("times_ns 必须是内置 list 或 tuple")

    previous = 0
    for index, value in enumerate(times):
        if type(value) is not int:
            raise ValueError(f"times_ns[{index}] 必须是内置 int，且排除 bool")
        if value < 0:
            raise ValueError(f"times_ns[{index}] 必须是非负整数纳秒")
        if value < previous:
            raise ValueError("times_ns 必须按非递减顺序排列")
        previous = value
    return times


def _validate_target(target_ns: object) -> None:
    """只接受内置 int 目标；bool、浮点、整数子类和其他类型均拒绝。"""
    if type(target_ns) is not int:
        raise ValueError("target_ns 必须是内置 int 纳秒整数，且排除 bool")


class FrameIndex:
    """已验证的有序纳秒时间表，可反复进行二分定位。

    构造索引时对外部时间表验证一次并保存内部的不可变元组：

    - 传入内置 ``tuple`` 时直接引用该元组，不复制。
    - 传入内置 ``list`` 时只在构造阶段复制一次为元组；调用方之后修改原列表
      不会影响已经建立的索引。

    时间表元素必须是非负的内置 ``int`` 纳秒（排除 ``bool``、浮点和整数子类），
    并且按非递减顺序排列。相等时间合法，表示重复采样时刻。空列表和空元组均合法。

    单位均为整数纳秒；不排序、不去重、不插值，也不展开时间轴。
    """

    __slots__ = ("_times_ns",)

    def __init__(self, times_ns: list[int] | tuple[int, ...]) -> None:
        """验证内置 list/tuple 时间表并建立可复用索引。

        参数
        ----
        times_ns:
            非负整数纳秒的有序时间表，只接受内置 ``list`` 或 ``tuple``，
            不接受它们的子类或其他容器。元素只接受内置 ``int``（排除 ``bool``、
            浮点和整数子类）。空序列合法；允许相邻或连续重复值，不允许负值或倒序。
            不修改输入。``list`` 在此阶段复制一次为内部元组，``tuple`` 不复制。

        异常
        ----
        ValueError:
            容器或元素类型非法、时间为负或时间表出现倒序。验证失败不会产生
            可用的索引，也不返回部分结果。

        复杂度
        ------
        - ``tuple`` 输入：时间 ``O(n)``，除输入自身外额外空间 ``O(1)``，
          仅保存原元组的引用。
        - ``list`` 输入：时间 ``O(n)``，额外空间 ``O(n)``，用于一次复制得到的
          不可变元组；不复制其中的整数元素。
        """
        self._times_ns = _validated_times(times_ns)

    def seek(self, target_ns: int) -> int | None:
        """返回不晚于目标纳秒的最后一个样本原下标，无命中返回 ``None``。

        参数
        ----
        target_ns:
            目标整数纳秒，只接受内置 ``int``，排除 ``bool``、浮点和整数子类。
            可以为负，也可以远大于 ``2**53`` 或 ``2**63``；负数作为范围外目标，
            不抛异常。

        返回
        ----
        int | None:
            命中的原始零基下标（内置 ``int``）。目标等于重复时间时返回该时间
            最后一个重复项的原下标；目标位于两时刻之间时返回前一个样本下标；
            目标超过末样本时返回最后一个原下标。空表、目标小于首样本或目标为负
            时返回 ``None``，不会钳制为下标 ``0``。

        异常
        ----
        ValueError:
            目标不是所要求的内置 ``int``。查询不重新验证时间表，且不修改索引。

        复杂度
        ------
            时间 ``O(log n)`` 次整数比较，额外空间 ``O(1)``；仅做一次常数时间的
            目标类型检查，然后使用标准库 ``bisect_right`` 查询，不扫描全表。
        """
        _validate_target(target_ns)
        position = bisect_right(self._times_ns, target_ns) - 1
        return position if position >= 0 else None


def seek_frame(
    times_ns: list[int] | tuple[int, ...], target_ns: int
) -> int | None:
    """单次定位：返回不晚于目标纳秒的最后一个样本原下标。

    这是任务书要求的独立函数，等价于先构造 ``FrameIndex(times_ns)``，再调用
    其 ``seek(target_ns)``。需要重复查询同一时间表时，应显式复用
    ``FrameIndex``；本函数不缓存，也不保存全局状态。

    参数
    ----
    times_ns:
        非负整数纳秒的有序时间表，只接受内置 ``list`` 或 ``tuple``。时间必须
        非递减，允许重复和空表；元素必须是内置 ``int``，排除 ``bool``、浮点、
        负数和整数子类。传入 ``list`` 时本次调用在构建阶段复制一次为元组，
        调用方之后修改原列表不会影响已完成的查询；传入 ``tuple`` 时不复制。
        输入本身不被修改。
    target_ns:
        目标整数纳秒，只接受内置 ``int``，排除 ``bool``、浮点和整数子类。
        可为负或任意大。负数在非负样本表中无命中，返回 ``None``。

    返回
    ----
    int | None:
        命中的原始零基下标（内置 ``int``）；重复时间取最后一个原下标。
        空表、目标小于首样本或目标为负时返回 ``None``。不插值，不钳制为 0。

    异常
    ----
    ValueError:
        时间容器、时间元素或目标类型非法，时间为负，或时间表出现倒序。
        先验证时间表，再验证目标；失败时不返回部分结果。

    单位
    ----
    时间表和目标的单位均为整数纳秒，不换算为秒或毫秒，不经过浮点路径；
    支持超过 ``2**53``、``2**63`` 的精确整数时间。

    复杂度
    ------
        每次调用都重新验证时间表，因此总体时间为 ``O(n)``（``O(n)`` 验证加
        ``O(log n)`` 查询），不是 ``O(log n)``。额外空间：``tuple`` 输入
        ``O(1)``，``list`` 输入 ``O(n)``（构建阶段一次复制的元组）。
        重复调用本函数不会共享或复用索引。
    """
    return FrameIndex(times_ns).seek(target_ns)
