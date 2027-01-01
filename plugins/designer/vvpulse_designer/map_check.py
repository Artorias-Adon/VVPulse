"""VVPulse D03：只读地预检一对一映射候选。"""

from collections import Counter


def map_check(
    sources: dict[str, str],
    targets: dict[str, str],
    candidates: list[tuple[str, str]],
) -> list[str]:
    """逐行检查源到目标的映射候选，不修改映射或候选。

    参数：
        sources: 源 ID 到单位文本的字典。必须是内建 ``dict``；键必须是
            非空字符串，值必须是字符串（允许空字符串）。
        targets: 目标 ID 到单位文本的字典，类型和值约束同 ``sources``。
            源与目标的 ID 命名空间相互独立。
        candidates: ``(源 ID, 目标 ID)`` 候选列表。必须是内建 ``list``，
            每一项必须是恰有两个非空字符串的内建 ``tuple``。列表顺序
            就是结果顺序，允许为空。

    返回：
        与 ``candidates`` 等长的新 ``list[str]``。每个位置只返回一个
        固定代码，且无论其他条件是否也成立，都按下列顺序取第一个
        成立者：

        1. ``"unknown_source"``：源 ID 不在 ``sources`` 中。
        2. ``"unknown_target"``：目标 ID 不在 ``targets`` 中。
        3. ``"unit_mismatch"``：源与目标的单位字符串不精确相等。
        4. ``"duplicate_source"``：源 ID 在整张候选表中出现超过一次。
        5. ``"duplicate_target"``：目标 ID 在整张候选表中出现超过一次。
        6. ``"ok"``：以上均不成立。

        重复次数对**全部原始候选行**统计，即使某行已有更早的错误也
        仍参与计数；源重复先于目标重复判断。计数超过一次时，所有
        符合重复判定的相关行都标记，包括每组的第一个出现，而不是
        只标记后续行。若一行同时有更早的错误，则只报告更早的代码。

    单位与 ID：
        单位为字符串标签，精确匹配且区分大小写，允许空字符串；不裁剪
        空白、不折叠大小写、不做 Unicode 规范化、不推断量纲或换算。
        单位相同不代表信号含义、比例或方向相同。ID 同样只按原字符串
        精确比较。没有显示名称、数值或时间参数，``bool`` 不是合法 ID
        或单位。

    异常：
        任一输入不是规定的内建容器，或包含非法 ID、非法单位及非法
        候选行时，抛 ``ValueError``，不返回部分结果。

    复杂度：
        设 ``sources``、``targets`` 分别有 ``s``、``t`` 项，候选有
        ``n`` 行。时间为 ``O(s+t+n)``，额外空间为 ``O(n)``（含计数和
        返回列表，不含输入）。

    本函数只做一对一建议，不自动修复、不写入或读取外部状态，不依赖
    GUI、文件、设备、网络或全局可变状态。
    """
    if type(sources) is not dict:
        raise ValueError("sources 必须是内建 dict")
    if type(targets) is not dict:
        raise ValueError("targets 必须是内建 dict")
    if type(candidates) is not list:
        raise ValueError("candidates 必须是内建 list")

    for name, mapping in (("sources", sources), ("targets", targets)):
        for identifier, unit in mapping.items():
            if not isinstance(identifier, str) or not identifier:
                raise ValueError(f"{name} 的 ID 必须是非空字符串")
            if not isinstance(unit, str):
                raise ValueError(f"{name} 的单位必须是字符串")

    for row in candidates:
        if type(row) is not tuple or len(row) != 2:
            raise ValueError("每个候选必须是恰有两个 ID 的内建 tuple")
        source, target = row
        if not isinstance(source, str) or not source:
            raise ValueError("候选的源 ID 必须是非空字符串")
        if not isinstance(target, str) or not target:
            raise ValueError("候选的目标 ID 必须是非空字符串")

    source_counts = Counter(source for source, _ in candidates)
    target_counts = Counter(target for _, target in candidates)

    results: list[str] = []
    for source, target in candidates:
        if source not in sources:
            result = "unknown_source"
        elif target not in targets:
            result = "unknown_target"
        elif sources[source] != targets[target]:
            result = "unit_mismatch"
        elif source_counts[source] > 1:
            result = "duplicate_source"
        elif target_counts[target] > 1:
            result = "duplicate_target"
        else:
            result = "ok"
        results.append(result)
    return results
