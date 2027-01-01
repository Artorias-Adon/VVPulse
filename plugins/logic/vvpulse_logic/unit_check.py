"""L01 中间量量纲代数建议原型。

本模块只检查显式声明的量纲指数并传播量纲，供后续人工审查或类型规则
设计参考。它不计算数值，不做单位倍率、前缀或符号换算，不把量纲映射为
导出单位名称，也不验证真实控制逻辑、量程或测量精度。
"""

from __future__ import annotations

_OPERATIONS = ("input", "add", "sub", "mul", "div")


def _checked_id(value: object, index: int, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"nodes[{index}].{field} 必须为非空且非纯空白字符串"
        )
    return value


def _input_dimension(value: object, index: int) -> tuple[int, int, int]:
    if type(value) is not tuple or len(value) != 3:
        raise ValueError(
            f"nodes[{index}].a 必须为 (V指数, A指数, s指数) 三元组"
        )
    if any(type(component) is not int for component in value):
        raise ValueError(
            f"nodes[{index}].a 的三个指数均须为整数（不接受 bool 或其他数值类型）"
        )
    volt, ampere, second = value
    return (volt, ampere, second)


def _prior_dimension(
    value: object,
    dimensions: dict[str, tuple[int, int, int]],
    index: int,
    field: str,
) -> tuple[int, int, int]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"nodes[{index}].{field} 必须为非空且非纯空白 ID 字符串"
        )
    try:
        return dimensions[value]
    except KeyError:
        raise ValueError(
            f"nodes[{index}].{field} 引用了尚未定义的 ID {value!r}"
        ) from None


def unit_check(
    nodes: list[tuple[str, str, object, object]],
) -> dict[str, tuple[int, int, int]]:
    """按拓扑顺序传播显式声明的量纲，返回全部节点的量纲。

    本函数只做量纲代数建议：不进行数值计算，不执行单位倍率、前缀或符号
    换算，不合并或命名导出单位，也不验证真实控制逻辑、限幅、采样时间或
    数值范围是否适合控制回路。

    参数:
        nodes: 拓扑有序的 ``list``。每项必须是四元组 ``(id, op, a, b)``。
            ``id`` 为全图唯一、非空且非纯空白的字符串；合法 ID 原样保留，
            不裁剪、不归一化，比较区分大小写。``op`` 只接受精确小写的
            ``"input"``、``"add"``、``"sub"``、``"mul"``、``"div"``。

            对 ``input``，``a`` 必须是明确的整数三元组
            ``(V指数, A指数, s指数)``，每个分量仅接受内置 ``int`` 且排除
            ``bool``；``b`` 必须为 ``None``。其余算子的 ``a``、``b`` 必须
            是此前节点已经定义的 ID。允许两处引用同一个先前 ID。

    返回:
        新 ``dict``：按输入顺序把每个 ID 映射到新的整数三元组
        ``(V指数, A指数, s指数)``。输出包含输入节点和派生节点。空图返回
        ``{}``。指数是任意精度 Python 整数，不发生浮点舍入。

    单位与规则:
        仅有显式给出的三种基本量纲指数。``add``/``sub`` 要求两侧三元组
        完全相等并返回共同量纲，不改变指数（``sub`` 不是向量相减）；
        ``mul`` 逐分量相加，``div`` 用左指数减右指数。没有隐含换算、
        自动推导或单位字符串解析。未知、缺失或空量纲一律拒绝，绝不默认
        为 ``(0, 0, 0)``；只有显式声明的零三元组才表示已知无量纲量。

    异常:
        任一契约违背均抛出 ``ValueError``，不返回部分结果，也不修改输入。
        ``add``/``sub`` 两侧量纲不同、ID 非法或重复、算子未知、前向引用、
        三元组缺失或类型不符均属于此类。

    复杂度:
        设节点数为 ``n``。字典查找按期望 ``O(1)`` 计，时间为 ``O(n)``，
        额外空间为 ``O(n)``（返回值本身包含 ``n`` 个三元组）。超大整数
        的指数运算受其位宽影响，但结果始终精确。
    """
    if type(nodes) is not list:
        raise ValueError("nodes 必须为列表")

    dimensions: dict[str, tuple[int, int, int]] = {}
    for index, node in enumerate(nodes):
        if type(node) is not tuple or len(node) != 4:
            raise ValueError(
                f"nodes[{index}] 必须为 (id, op, a, b) 四元组"
            )
        identifier, operation, left, right = node
        identifier = _checked_id(identifier, index, "id")
        if identifier in dimensions:
            raise ValueError(
                f"nodes[{index}].id 与已有 ID 重复：{identifier!r}"
            )
        if not isinstance(operation, str) or operation not in _OPERATIONS:
            raise ValueError(
                f"nodes[{index}].op 必须为 input、add、sub、mul 或 div"
            )

        if operation == "input":
            if right is not None:
                raise ValueError(f"nodes[{index}].b 对 input 必须为 None")
            dimension = _input_dimension(left, index)
        else:
            left_dimension = _prior_dimension(left, dimensions, index, "a")
            right_dimension = _prior_dimension(right, dimensions, index, "b")
            if operation == "add" or operation == "sub":
                if left_dimension != right_dimension:
                    raise ValueError(
                        f"nodes[{index}] 的 {operation} 要求两侧量纲相同："
                        f"{left_dimension!r} 与 {right_dimension!r}"
                    )
                dimension = (
                    left_dimension[0],
                    left_dimension[1],
                    left_dimension[2],
                )
            elif operation == "mul":
                dimension = (
                    left_dimension[0] + right_dimension[0],
                    left_dimension[1] + right_dimension[1],
                    left_dimension[2] + right_dimension[2],
                )
            else:
                dimension = (
                    left_dimension[0] - right_dimension[0],
                    left_dimension[1] - right_dimension[1],
                    left_dimension[2] - right_dimension[2],
                )

        dimensions[identifier] = dimension

    return dimensions
