"""独立矩形正面积重叠检测。

本模块只提供纯函数 overlap，不依赖 GUI、文件、设备或全局可变状态。
矩形以最小坐标角 (x, y) 与正宽高 (w, h) 表示，向 x、y 的正方向延伸。
"""

from collections.abc import Iterable
from fractions import Fraction
import math
from typing import NamedTuple


_Number = int | float


class _Bounds(NamedTuple):
    """已校验矩形的精确有理数边界。"""

    identifier: str
    left: Fraction
    right: Fraction
    bottom: Fraction
    top: Fraction


def _finite_number(value: object, index: int, field: str) -> Fraction:
    """校验有限的内置数值并精确转换为有理数。"""
    if type(value) is int:
        return Fraction(value)
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"rectangles[{index}].{field} 必须为有限数值")
        return Fraction(value)
    raise ValueError(f"rectangles[{index}].{field} 必须为有限 int 或 float")


def _validated(rectangles: Iterable[tuple[str, _Number, _Number, _Number, _Number]]) -> list[_Bounds]:
    """一次消费输入并返回独立的精确边界列表。"""
    try:
        iterator = iter(rectangles)
    except TypeError as exc:
        raise ValueError("rectangles 必须为可迭代对象") from exc

    bounds: list[_Bounds] = []
    seen: set[str] = set()
    for index, row in enumerate(iterator):
        if not isinstance(row, (tuple, list)) or len(row) != 5:
            raise ValueError(
                f"rectangles[{index}] 必须是 (id, x, y, w, h) 五元组或五元素列表"
            )
        identifier, x, y, width, height = row
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f"rectangles[{index}].id 必须为非空字符串")
        if identifier in seen:
            raise ValueError(f"rectangles[{index}].id 与已有 ID 重复：{identifier!r}")
        seen.add(identifier)

        x_value = _finite_number(x, index, "x")
        y_value = _finite_number(y, index, "y")
        width_value = _finite_number(width, index, "w")
        height_value = _finite_number(height, index, "h")
        if width_value <= 0:
            raise ValueError(f"rectangles[{index}].w 必须大于 0")
        if height_value <= 0:
            raise ValueError(f"rectangles[{index}].h 必须大于 0")

        bounds.append(
            _Bounds(
                identifier,
                x_value,
                x_value + width_value,
                y_value,
                y_value + height_value,
            )
        )
    return bounds


def _overlaps(first: _Bounds, second: _Bounds) -> bool:
    """仅当两个轴的内部重叠长度都严格为正时返回 True。"""
    return (
        max(first.left, second.left) < min(first.right, second.right)
        and max(first.bottom, second.bottom) < min(first.top, second.top)
    )


def overlap(
    rectangles: Iterable[tuple[str, _Number, _Number, _Number, _Number]],
) -> list[tuple[str, str]]:
    """返回有正面积相交的矩形 ID 对。

    参数:
        rectangles: 可迭代的矩形记录。每条为五元组或五元素列表
            ``(id, x, y, w, h)``。``id`` 为非空、非纯空白字符串且互不重复；
            ``x, y, w, h`` 仅接受有限的内置 ``int`` 或 ``float``（排除
            ``bool``），其中 ``w > 0``、``h > 0``。``(x, y)`` 是矩形的最小
            坐标角，矩形向 x、y 的正方向延伸，覆盖
            ``[x, x+w] × [y, y+h]``。坐标与宽高的单位由调用方保持一致，
            本函数不换算单位。

    返回:
        list[tuple[str, str]]: 新建列表。每个元素是规范化为字典序的 ID 对
        ``(较小ID, 较大ID)``，整个列表再按二元组字典序升序排列。字典序
        使用 Python ``str`` 的 Unicode 码点顺序并区分大小写。输入为空或
        没有重叠对时返回 ``[]``。结果与输入顺序无关，不含自配对或重复对。

    重叠口径:
        两个矩形同时满足 ``max(x1,x2) < min(x1+w1,x2+w2)`` 与
        ``max(y1,y2) < min(y1+h1,y2+h2)`` 时才报告。只共边或只共角不算；
        完全相同或存在包含关系且交集面积为正时算。

    精度:
        每个输入数值先精确转换为 ``fractions.Fraction``，再用精确有理数
        计算右、上边界并比较；不转成 float，也不加 epsilon。任意精度 int
        不会因浮点转换丢失，float 按其实际二进制值参与运算，边界相加不会
        溢出。因此小数浮点是否相切取决于其实际二进制值，而非十进制写法。

    错误:
        结构错误、非法或重复 ID、非法数值、非正宽高均抛 ``ValueError``。
        不修改调用方传入的容器，也不返回部分结果。

    复杂度:
        设 N 为矩形数、K 为实际报告的重叠对数：时间
        ``O(N**2 + K log K)``，空间 ``O(N + K)``，其中
        ``0 <= K <= N*(N-1)/2``。精确有理数单次运算的成本随坐标位宽增长。

    副作用:
        只报告，不修改输入或移动任何对象；不访问 GUI、文件、设备或网络，
        不使用全局可变状态。
    """
    rects = _validated(rectangles)
    pairs: list[tuple[str, str]] = []
    count = len(rects)
    for first_index in range(count):
        first = rects[first_index]
        for second_index in range(first_index + 1, count):
            second = rects[second_index]
            if not _overlaps(first, second):
                continue
            if first.identifier < second.identifier:
                pairs.append((first.identifier, second.identifier))
            else:
                pairs.append((second.identifier, first.identifier))
    pairs.sort()
    return pairs
