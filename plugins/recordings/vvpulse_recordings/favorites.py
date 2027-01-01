"""R01 信号收藏：纯内存、最多 32 路的信号读数收藏器。

本模块只使用 Python 标准库，不执行文件、网络、界面或宿主操作。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Final, TypeAlias

__all__ = ["Favorites", "MAX_FAVORITES"]

MAX_FAVORITES: Final[int] = 32

NumberValue: TypeAlias = bool | int | float
Reading: TypeAlias = tuple[NumberValue, int, str]
Row: TypeAlias = tuple[str, Reading | None]
ChangeMap: TypeAlias = Mapping[object, object]


def _is_valid_id(key: object) -> bool:
    """合法 ID 取非空字符串；任务书没有规定更具体的格式。"""
    return isinstance(key, str) and len(key) > 0


def _copy_reading(raw: object) -> Reading:
    """校验读数并复制成新的不可变三元组，不保留对输入容器的引用。"""
    try:
        value, timestamp, quality = raw  # type: ignore[misc]
    except (TypeError, ValueError) as exc:
        raise TypeError("读数必须是可解包为三个字段的 (值, 纳秒时间, 质量字符串)") from exc

    # bool 是 int 的子类，必须先单独接受；数值本身保持原类型，不做 0/False 合并。
    if isinstance(value, bool):
        pass
    elif isinstance(value, int):
        pass
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("读数值必须是布尔或有限数，不能是 NaN 或无穷大")
    else:
        raise TypeError("读数值必须是 bool、int 或有限 float")

    # 时间必须是 int，且显式排除 bool；允许 0，拒绝负数。
    if isinstance(timestamp, bool) or not isinstance(timestamp, int):
        raise TypeError("读数时间必须是非负整数纳秒，且不能是 bool")
    if timestamp < 0:
        raise ValueError("读数时间必须是非负整数纳秒")

    if not isinstance(quality, str):
        raise TypeError("读数质量必须是字符串")

    return (value, timestamp, quality)


class Favorites:
    """有顺序上限的信号收藏器；构造参数只定义已知 ID，初始收藏为空。"""

    __slots__ = ("_known_ids", "_favorites", "_readings")

    def __init__(self, valid_ids: Iterable[str]) -> None:
        # 单个字符串按字符迭代通常不是调用者本意，明确拒绝以免静默拆字。
        if isinstance(valid_ids, (str, bytes, bytearray)):
            raise TypeError("valid_ids 必须是 ID 的可迭代集合，不能是单个字符串或字节串")
        try:
            supplied = tuple(valid_ids)
        except TypeError as exc:
            raise TypeError("valid_ids 必须是可迭代的合法 ID 集合") from exc

        known: set[str] = set()
        for key in supplied:
            if not _is_valid_id(key):
                raise TypeError("valid_ids 中的每个 ID 必须是非空字符串")
            known.add(key)

        # 只保留成员集合的副本；不回存传入列表或其元素容器。
        self._known_ids: frozenset[str] = frozenset(known)
        self._favorites: list[str] = []
        self._readings: dict[str, Reading] = {}

    def add(self, key: object) -> bool:
        """收藏已知 ID 并返回是否改变；重复、未知、非法或已满时不变。"""
        if not _is_valid_id(key) or key not in self._known_ids:
            return False
        if key in self._favorites:
            return False
        if len(self._favorites) >= MAX_FAVORITES:
            return False

        self._favorites.append(key)
        return True

    def remove(self, key: object) -> bool:
        """移除收藏并返回是否改变；保留该已知 ID 的读数缓存。"""
        if not _is_valid_id(key) or key not in self._known_ids:
            return False
        try:
            self._favorites.remove(key)
        except ValueError:
            return False
        return True

    def update(self, changes: ChangeMap, reset: bool = False) -> None:
        """更新读数；未知或非法 ID 的条目被忽略。

        对已知 ID 的非法读数会抛出 TypeError 或 ValueError，并在任何状态
        变更前完成全部校验，因此不会留下半更新状态。reset=True 时，新纳入
        的读数映射就是完整新帧，旧帧中其余所有读数（包括未收藏缓存）被清空。
        """
        if not isinstance(changes, Mapping):
            raise TypeError("changes 必须是 ID 到读数三元组的映射")

        accepted: dict[str, Reading] = {}
        for key, raw in changes.items():
            # 先判定 ID，再解析读数；未知或非法 ID 的载荷不参与校验、不改变状态。
            if not _is_valid_id(key) or key not in self._known_ids:
                continue
            accepted[key] = _copy_reading(raw)

        if reset:
            # 替换读数字典而非逐项修补，得到完整新帧并丢弃所有旧读数。
            self._readings = accepted
        else:
            # 普通更新只覆盖本次传入且被接受的已知 ID，不清除其他读数。
            self._readings.update(accepted)

    def rows(self) -> tuple[Row, ...]:
        """返回按收藏次序排列的不可变快照；缺失读数严格用 None 表示。"""
        result: list[Row] = []
        for key in self._favorites:
            if key in self._readings:
                result.append((key, self._readings[key]))
            else:
                # 不使用读数或首字段的真值判断，避免 0、False 被误认成缺失。
                result.append((key, None))
        return tuple(result)
