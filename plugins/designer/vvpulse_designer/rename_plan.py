"""按旧、新属性快照生成只读的信号 ID 改名计划。

参数:
    old: 内建 ``dict``，旧 ID -> ``(设备ID, 单位)`` 的内建二元 ``tuple``。
    new: 内建 ``dict``，新 ID -> ``(设备ID, 单位)`` 的内建二元 ``tuple``。
    manual: 内建 ``dict``，人工指定的旧 ID -> 新 ID。

返回:
    内建 ``dict``，以 ``old`` 中的每个旧 ID 为键，键顺序沿用 ``old`` 的
    迭代顺序，但该顺序不表示执行顺序。每个值是内建 ``dict``：

    * ``status``: ``"keep"``（保留）、``"suggest"``（建议）或
      ``"review"``（待核对）。
    * ``target``: 保留项为旧 ID 自身；建议项为人工目标；待核对项为人工
      目标，未人工指定时为 ``None``。待核对项的目标只是候选，不可执行。
    * ``reasons``: 原因码 ``tuple``。保留仅用 ``same_id_same_attrs``；
      建议仅用 ``unique_manual_match``；待核对按固定顺序收集全部适用原因：
      ``same_id_changed``、``manual_missing``、``target_missing``、
      ``target_locked``、``attr_mismatch``、``target_contention``。

单位与数值:
    所有 ID、设备 ID 和单位均为不透明字符串；不转换单位、不做数值运算，
    不规范化大小写、空白或 Unicode。ID 与设备 ID 必须非空且非纯空白，
    保留原文；单位允许空串。本题没有计数、时间或浮点结果。

复杂度:
    时间与空间均为 ``O(|old| + |new| + |manual|)``（哈希表期望时间）。

异常:
    三个参数不是内建 ``dict``、属性不是内建二元 ``tuple``、ID/设备 ID
    非法、单位不是字符串，或人工映射引用了未知旧 ID 时，抛出
    ``ValueError``。目标不在 ``new`` 中属于计划冲突，不抛出异常。
    函数不修改输入，不访问文件、GUI、设备、网络或全局可变状态。

语义:
    同 ID 同属性优先保留并锁定目标。其余仅在旧 ID 消失、有人工指定、
    目标存在、属性相同、目标未被保留项锁定且只有一个非保留人工请求指向
    该目标时建议。``suggest`` 仅是独立的属性映射建议，不证明整次迁移安全，
    也不表示可以按输出顺序自动执行；函数不会改名或替换任何工程引用。
"""

from __future__ import annotations


def _require_dict(value: object, name: str) -> None:
    """Validate the exact built-in dict type without coercing input."""
    if type(value) is not dict:
        raise ValueError(f"{name} 必须是内建 dict")


def _require_id(value: object, name: str) -> None:
    """Validate an opaque non-blank string ID, preserving its original text."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空且非纯空白的字符串")


def _require_attrs(value: object, name: str) -> None:
    """Validate an exact built-in two-tuple ``(device_id, unit)``."""
    if type(value) is not tuple or len(value) != 2:
        raise ValueError(f"{name} 必须是内建二元 tuple (设备ID, 单位)")
    device, unit = value
    _require_id(device, f"{name} 的设备 ID")
    if not isinstance(unit, str):
        raise ValueError(f"{name} 的单位必须是字符串")


def rename_plan(
    old: dict[str, tuple[str, str]],
    new: dict[str, tuple[str, str]],
    manual: dict[str, str],
) -> dict[str, dict[str, object]]:
    """生成保留、建议或待核对的重命名计划；详见模块文档字符串。"""
    _require_dict(old, "old")
    _require_dict(new, "new")
    _require_dict(manual, "manual")

    for old_id, attrs in old.items():
        _require_id(old_id, "old 的旧 ID")
        _require_attrs(attrs, f"old[{old_id!r}]")
    for new_id, attrs in new.items():
        _require_id(new_id, "new 的新 ID")
        _require_attrs(attrs, f"new[{new_id!r}]")
    for source, target in manual.items():
        _require_id(source, "manual 的旧 ID")
        _require_id(target, "manual 的目标 ID")
        if source not in old:
            raise ValueError(f"manual 引用了未知旧 ID: {source!r}")

    # A retained mapping keeps its own ID and owns (locks) that target.
    locked = {
        old_id
        for old_id, attrs in old.items()
        if old_id in new and new[old_id] == attrs
    }

    # Count every request from a non-retained old ID, even when that request
    # fails another condition. Manual entries for retained IDs are ignored.
    claims: dict[str, int] = {}
    for source, target in manual.items():
        if source not in locked:
            claims[target] = claims.get(target, 0) + 1

    plan: dict[str, dict[str, object]] = {}
    for old_id, attrs in old.items():
        if old_id in locked:
            plan[old_id] = {
                "status": "keep",
                "target": old_id,
                "reasons": ("same_id_same_attrs",),
            }
            continue

        reasons: list[str] = []
        if old_id in new:
            # Not retained, so the same ID remains with different attributes.
            reasons.append("same_id_changed")

        if old_id not in manual:
            reasons.append("manual_missing")
            plan[old_id] = {
                "status": "review",
                "target": None,
                "reasons": tuple(reasons),
            }
            continue

        target = manual[old_id]
        if target not in new:
            reasons.append("target_missing")
        else:
            if target in locked:
                reasons.append("target_locked")
            if new[target] != attrs:
                reasons.append("attr_mismatch")
        if claims.get(target, 0) > 1:
            reasons.append("target_contention")

        if reasons:
            plan[old_id] = {
                "status": "review",
                "target": target,
                "reasons": tuple(reasons),
            }
        else:
            plan[old_id] = {
                "status": "suggest",
                "target": target,
                "reasons": ("unique_manual_match",),
            }

    return plan
