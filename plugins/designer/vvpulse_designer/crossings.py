"""独立正交线段真交叉检测。

本模块只提供纯函数 crossings，不依赖 GUI、文件、设备、网络或全局可变状态。
输入线段保持原样，本模块不修改、拼接、绕行或持久化任何线段或工程。
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from typing import NamedTuple


_REMOVE = 0
_QUERY = 1
_ADD = 2


class _Horizontal(NamedTuple):
    """已校验的水平线段：固定 y 与严格递增的 x 区间。"""

    identifier: str
    y: int
    left: int
    right: int


class _Vertical(NamedTuple):
    """已校验的垂直线段：固定 x 与严格递增的 y 区间。"""

    identifier: str
    x: int
    bottom: int
    top: int


def _validated(
    segments: Iterable[tuple[str, int, int, int, int]],
) -> tuple[list[_Horizontal], list[_Vertical]]:
    """一次消费输入并返回已校验、已规范方向但互不修改的线段。"""
    try:
        iterator = iter(segments)
    except TypeError as exc:
        raise ValueError("segments 必须为可迭代对象") from exc

    horizontals: list[_Horizontal] = []
    verticals: list[_Vertical] = []
    seen: set[str] = set()
    for index, row in enumerate(iterator):
        if not isinstance(row, (tuple, list)) or len(row) != 5:
            raise ValueError(
                f"segments[{index}] 必须为 (id, x1, y1, x2, y2) 五元组或五元素列表"
            )
        identifier, x1, y1, x2, y2 = row
        # 与 D01 一致：只拒绝空串和纯空白 ID，合法 ID 不裁剪、不归一化。
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(
                f"segments[{index}].id 必须为非空且非纯空白字符串"
            )
        if identifier in seen:
            raise ValueError(
                f"segments[{index}].id 与已有 ID 重复：{identifier!r}"
            )
        seen.add(identifier)

        for field, value in (("x1", x1), ("y1", y1), ("x2", x2), ("y2", y2)):
            if type(value) is not int:
                raise ValueError(
                    f"segments[{index}].{field} 必须为内置 int"
                    "（排除 bool、float 和 int 子类）"
                )

        if x1 == x2 and y1 == y2:
            raise ValueError(f"segments[{index}] 长度必须大于 0")
        if y1 == y2:
            left, right = (x1, x2) if x1 < x2 else (x2, x1)
            horizontals.append(_Horizontal(identifier, y1, left, right))
        elif x1 == x2:
            bottom, top = (y1, y2) if y1 < y2 else (y2, y1)
            verticals.append(_Vertical(identifier, x1, bottom, top))
        else:
            raise ValueError(
                f"segments[{index}] 必须为水平或垂直线段，拒绝斜线"
            )
    return horizontals, verticals


def crossings(
    segments: Iterable[tuple[str, int, int, int, int]],
) -> list[tuple[str, str, int, int]]:
    """返回水平与垂直整数线段的严格内部真交叉。

    参数:
        segments: 可迭代对象，一次消费。每项必须是
            ``(id, x1, y1, x2, y2)`` 五元组或五元素列表。``id`` 须为
            非空、非纯空白字符串且在本次调用内唯一，区分大小写；合法 ID
            原样保留，不裁剪、不折叠。坐标仅接受内置 ``int``，排除
            ``bool``、``float`` 和 ``int`` 子类；端点顺序可反，坐标可负。
            每条线段必须恰为水平或垂直，且长度大于 0；斜线、零长度、
            错误结构、非法 ID、非法坐标或重复 ID 均抛 ``ValueError``。

    返回:
        list[tuple[str, str, int, int]]: 新建列表。每项为严格内部真交叉
        ``(水平ID, 垂直ID, x, y)``，其中 ``x``、``y`` 为精确的整数交点。
        整个列表按该四元组使用 Python 元组字典序升序排列；字符串比较使用
        Unicode 码点顺序并区分大小写，不做数字自然排序。结果与输入顺序
        无关；无交叉时返回 ``[]``。每个水平/垂直 ID 对至多对应一项。

    交叉口径:
        水平段在固定 y 上覆盖闭区间 ``[xmin_h, xmax_h]``，垂直段在固定
        x 上覆盖闭区间 ``[ymin_v, ymax_v]``。仅当同时满足
        ``xmin_h < xv < xmax_h`` 和 ``ymin_v < yh < ymax_v`` 时报告
        ``(xv, yh)``。任一端点接触都不算；只比较水平组与垂直组，故平行、
        重叠或共线线段不会产生交叉。同一 y 上多个同时活跃的水平段各自
        独立保留，同一 x 上多个垂直线段分别查询，不合并结果。

    单位与精度:
        坐标为调用方保持一致的任意整数坐标单位，本函数不做单位换算、
        缩放或舍入，也不涉及时间字段。全程使用 Python 整数比较，不使用
        浮点或 epsilon，因此任意精度的大整数保持精确。

    错误与不可变:
        先完成全部记录校验再计算。非法输入抛 ``ValueError``，不返回部分
        结果；不修改调用方传入的外层容器或任一线段记录。对生成器只消费
        一次。合法输入不会被自动改线、连线、绕行或写回。

    复杂度:
        设 N 为线段总数、H 为水平段数、V 为垂直段数、K 为实际报告的
        交叉数。时间为 ``O(N log N + K log N + K log K)``，空间为
        ``O(N + K)``。当 K = 0 时为 ``O(N log N)``；最坏情况下
        ``K = Theta(H*V)``，显式结果与最终排序本身需要相应时间和空间。
        大整数单次比较的成本随其位宽增长。

    副作用:
        只读分析给定线段；不访问 GUI、文件、设备或网络，不使用全局可变
        状态，不改变工程或任何外部对象。
    """
    horizontals, verticals = _validated(segments)
    if not horizontals or not verticals:
        return []

    ys = sorted({row.y for row in horizontals})
    y_index = {y: index for index, y in enumerate(ys)}
    bucket_count = len(ys)
    leaf_count = 1 << (bucket_count - 1).bit_length()
    tree = [0] * (2 * leaf_count)
    # 每个桶只保存当前活跃项：紧凑数组、反向槽位索引，删除时以末项补位。
    # 枚举只看数组长度，不扫描历史删除留下的空槽；增删均为均摊 O(1) 桶操作。
    buckets: list[list[int]] = [[] for _ in range(bucket_count)]
    bucket_positions = [-1] * len(horizontals)

    events: list[tuple[int, int, int]] = []
    for index, row in enumerate(horizontals):
        # 同一 x 上按 REMOVE(0) -> QUERY(1) -> ADD(2) 排序，保证严格开区间。
        events.append((row.left, _ADD, index))
        events.append((row.right, _REMOVE, index))
    for index, row in enumerate(verticals):
        events.append((row.x, _QUERY, index))
    events.sort()

    def activate(horizontal_index: int, delta: int) -> None:
        """加入、交换删除活跃水平段，并按该 y 的活跃数更新线段树。"""
        position = y_index[horizontals[horizontal_index].y]
        bucket = buckets[position]
        if delta > 0:
            bucket_positions[horizontal_index] = len(bucket)
            bucket.append(horizontal_index)
        else:
            slot = bucket_positions[horizontal_index]
            last = bucket.pop()
            if slot < len(bucket):
                bucket[slot] = last
                bucket_positions[last] = slot
            bucket_positions[horizontal_index] = -1
        node = leaf_count + position
        tree[node] = len(bucket)
        node >>= 1
        while node:
            tree[node] = tree[node << 1] + tree[(node << 1) | 1]
            node >>= 1

    results: list[tuple[str, str, int, int]] = []
    for x, kind, index in events:
        if kind == _REMOVE:
            activate(index, -1)
            continue
        if kind == _ADD:
            activate(index, 1)
            continue

        vertical = verticals[index]
        left = bisect_right(ys, vertical.bottom)
        right = bisect_left(ys, vertical.top)
        if left >= right:
            continue

        # 取出 y 开区间对应的线段树节点，再只沿非空子树下探到活跃叶子。
        nodes: list[int] = []
        low = left + leaf_count
        high = right + leaf_count
        while low < high:
            if low & 1:
                if tree[low]:
                    nodes.append(low)
                low += 1
            if high & 1:
                high -= 1
                if tree[high]:
                    nodes.append(high)
            low >>= 1
            high >>= 1

        while nodes:
            node = nodes.pop()
            if node >= leaf_count:
                for horizontal_index in buckets[node - leaf_count]:
                    horizontal = horizontals[horizontal_index]
                    results.append(
                        (
                            horizontal.identifier,
                            vertical.identifier,
                            vertical.x,
                            horizontal.y,
                        )
                    )
                continue
            child = node << 1
            if tree[child]:
                nodes.append(child)
            if tree[child | 1]:
                nodes.append(child | 1)

    results.sort()
    return results
