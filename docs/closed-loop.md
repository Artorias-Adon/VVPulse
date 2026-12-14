# 离线闭环实验

Simulation 按时间推进电路，Logic 周期性读取探针、计算控制量并改变驱动。可以同时查看切换前的反馈、切换后的电路波形和设备图。所有读数都是合成数据。实验只处理本地文件，不连接或写入设备。

## 从同一份实验复算

在安装了主包的同一 Python 环境中安装两个插件。

```sh
python -m pip install ./plugins/simulation ./plugins/logic
```

在 Simulation 的闭环实验窗口打开 `*.loop.json`。新建实验时，在「模型设置」载入电路和 Logic v2 逻辑图，检查时长、电路步长和控制周期。在「信号映射」逐项连接输入和驱动。可在「参数」调整元件值、逻辑常量和初值。在「设备图」中配置到同单位信号的映射。校验后运行，切换「波形对照」与「全部数据」核对同一时刻的值。

**保留完整实验请保存新的 `*.loop.json`。** 它包含电路、计算图、参数、连接以及可选的原理图布局、设备工程和映射。独立保存的设备工程只保留展示结构。导出或分享之前请核对嵌入的名称、标识和参数。

### 命令行

将文件名换成自己的路径。每次运行都从相同的电路和控制器初值开始。每条命令最多导出一类结果，目标必须是新的 CSV 文件。

```sh
python -m vvpulse_simulation validate-loop test.loop.json --json
python -m vvpulse_simulation loop test.loop.json --json
python -m vvpulse_simulation loop test.loop.json --output trace.csv --json
python -m vvpulse_simulation loop test.loop.json --controls controls.csv --json
python -m vvpulse_simulation loop test.loop.json --recording replay.csv --json
```

| 输出 | 如何使用 |
| --- | --- |
| `--output` | 电路完整轨迹，含 `time_s`、全部驱动、切换后探针、积分方法、子步和 `solver:origin=synthetic_loop`。用相同的原电路执行 `python -m vvpulse_simulation circuit model.circuit.json trace.csv --json`，无需 Logic 即可按记录的驱动复算电路。 |
| `--controls` | 控制拍长短由 `sample_ns` 决定。每拍一行，含 `time_ns`、`input:<ID>`、`output:<ID>`、`origin=synthetic_loop`。反馈列是控制器实际使用的切换前读数。 |
| `--recording` | 需有 `workspace`。导出 `time_ns,signal,value,quality` 长表，用 [Recordings](../plugins/recordings/README.md) 先打开对应设备工程，再打开此表回放。质量统一为 `simulation_synthetic`。 |

`validate-loop` 校验格式、电路可解性、逻辑依赖、单位、引用和基础网格。运行时还会检查控制量、实际边沿、数值和总点数。`--json` 成功返回 `ok=true`、`synthetic=true`、`origin`、时标、端口和映射。运行结果另含 `rows`、`probes` 和 `last_outputs`。文件、数据或缺少 Logic 的错误返回退出码 1 和 `ok=false`、`error`。命令参数错误退出码为 2。仅显式调用这两个闭环命令才会从 Simulation 命令行导入 Logic。独立脚本需自行确认插件来源。

## 一份可运行的 RC 实验

将下面的 JSON 保存为 `test.loop.json`。电阻 1 kΩ、电容 1 µF，时间常数为 1 ms。每毫秒以目标电压减去电容电压，所得差值直接驱动电源。目标在 2 ms 时从 1 V 变为 2 V。示例没有设备图，可运行前三类校验、计算和波形导出命令，也可导出控制拍。

```json
{
  "schema": "vvpulse.loop/1",
  "name": "RC 采样反馈",
  "circuit": {
    "schema": "vvpulse.circuit/1",
    "name": "RC",
    "nodes": ["g", "a", "b"],
    "ground": "g",
    "elements": [
      {"id": "s", "kind": "V", "p": "a", "n": "g", "channel": "u"},
      {"id": "r", "kind": "R", "p": "a", "n": "b", "value": 1000},
      {"id": "c", "kind": "C", "p": "b", "n": "g", "value": 0.000001}
    ],
    "probes": [
      {"id": "v", "kind": "voltage", "p": "b", "n": "g"},
      {"id": "i", "kind": "current", "element": "r"}
    ]
  },
  "logic": {
    "schema": "vvpulse.logic/2",
    "sample_ns": 1000000,
    "inputs": ["ref", "feedback"],
    "input_units": {"ref": "V", "feedback": "V"},
    "nodes": [{"id": "error", "op": "sub", "args": ["ref", "feedback"]}],
    "outputs": ["error"],
    "output_units": {"error": "V"}
  },
  "settings": {"duration_ns": 3000000, "step_ns": 10000, "substeps": 2, "method": "trapezoidal"},
  "inputs": {"ref": {"initial": 1, "at_ns": 2000000, "value": 2}, "feedback": {"probe": "v"}},
  "drives": {"u": {"output": "error"}}
}
```

应得到 301 行电路轨迹和 4 个控制拍。首拍电容电压为 0 V，电源施加 1 V。到 1 ms 时电容电压约 0.63212 V，控制器据此将电源改为约 0.36788 V。此时电容电压连续，电阻电流从正变负。可用这个跳变检查探针方向与采样顺序。

## 格式与连接

单个 UTF-8 JSON 文件最大 4 MiB，允许 BOM。顶层必填字段如示例，另允许 `schematic` 和 `workspace`。名称为 1 至 128 个可打印字符，不能全为空白。禁止重复键、未知字段、非有限数值和用布尔值代替数字。所有模型均内嵌，不能用文件路径或插件导入名代替。

可选的 `schematic` 是 [vvpulse.schematic/1 原理图](schematic.md)，保留元件的位置、旋转、端子连线和网络标签。校验时按导线重新编译，核对名称、节点、参考地、元件参数、端子、驱动通道与探针。若图与电路不一致，须先核对来源，加载过程不会自动改写。仅在明确修改元件数值后，编辑器才调用 `refresh_schematic(schematic, circuit)` 按 ID 更新草稿副本。

- `circuit` 和 `logic` 分别遵循[电路 v1](circuit.md)和[离散逻辑 v2](logic.md)。控制周期来自 `logic.sample_ns`。旧版无状态图可继续由 Logic 独立运行，接入闭环前需补齐 v2 的周期和端口单位。
- `settings` 中的时长、步长及控制周期均为正的 64 位有符号整数纳秒。步长不能大于时长。允许末段不足一步，允许控制周期与步长互不整除。`method` 为 `be` 或 `trapezoidal`，`substeps` 为 1 至 64 的整数。
- `inputs` 要覆盖全部逻辑输入，`drives` 要覆盖全部电路驱动通道，均不允许多余 ID。可只接常量做开环对照。电压、电流和无量纲端口的单位分别写成 `V`、`A`、`1`，不自动换算。独立电流源的元件类型是 `I`，所需端口单位是 `A`。

| 位置 | 绑定对象 | 含义 |
| --- | --- | --- |
| 输入 | `{"probe":"v"}` | 读取同单位探针 |
| 输入或驱动 | `{"value":2}` | 该端口单位下的常量。门控只接受数字 0 或 1 |
| 输入 | `{"initial":1,"at_ns":15,"value":2}` | 在首个不早于 15 ns 的控制拍改用 2。切换时刻须在实验时段内，若之后没有控制拍就不会生效 |
| 驱动 | `{"output":"error"}` | 同单位输出直接保持到下一拍。开关门控逐拍检查 0 或 1 |
| 开关驱动 | `{"pwm":"duty","invert":false}` | 以本拍无量纲输出为占空比。反相门控绑定同一输出并将 `invert` 改为 `true` |

### 采样与边沿

1. 起点固定电容初始电压和电感初始电流。常量通道取指定值，所有受控通道初始为 0，包括反相 PWM。先解出切换前状态。
2. 从 0 开始，每个控制拍先读取切换前探针和本拍设定，再计算一次逻辑图。所有输出同时生效。图中的 `delay` 只在控制拍推进，增加积分子步不会改变控制拍数。
3. 每拍 PWM 周期等于 `sample_ns`。正向门控先高后低，占空比 0 和 1 分别整拍低、整拍高。中间占空比的高、低持续时间各须至少 1 ns。按输出的十进制表示计算下降沿，非整数纳秒向上取整。互补门共用同一边沿。两个不同边沿若落入同一纳秒会报错。模型不自动添加死区。
4. 电路时间轴合并步长点、控制拍、PWM 边沿和终点。同一时刻仅保留一行，记录该时刻切换后的瞬时量。区间内保持左端驱动，按 `substeps` 等分积分。若终点恰好是控制拍，仍计算该拍并记录新驱动，随后停止。控制记录和电路轨迹即使同一时刻也可能显示不同的跳变量。

### 设备图与回放

可选的 `workspace.project` 是完整的 [vvpulse.project/1](architecture.md) 对象。`workspace.targets` 至少将一个探针 ID 映射到工程信号 ID。可选的 `input_targets` 和 `output_targets` 将逻辑输入和输出分别映射到其他信号。三个映射表共用目标集合，每个目标只能出现一次，须存在、单位一致且 ID 为 1 至 256 个可打印字符。设备图连线不参与计算。

设备帧显示所选时刻的探针值和最近一拍的端口值，两者各自保留原采样时间。回放导出只在控制拍写入控制信号。长表条数等于电路行数乘以所选探针数，加上控制拍数乘以所选输入输出数。上限为 100000 条。超限或目标 ID 存在[电子表格公式风险](bindings.md)时可以查看设备帧，无法导出长表。

## Python 接口与计算上限

```python
from vvpulse_logic import compile_graph
from vvpulse_simulation.loop import compile_loop, load_loop, run_loop

plan = compile_loop(load_loop("test.loop.json"), compiler=compile_graph)
result = run_loop(plan)
print(result.control_times_ns, result.inputs["feedback"], result.outputs["error"])
print(result.analysis.trace.values["v"][-1])
```

`load_loop` 只读取文件并检查基本结构，不加载 Logic。`compile_loop` 由调用方提供已获准的编译器，完成校验并保留实验快照。`plan.to_dict()` 返回独立副本，`plan.save(path)` 写入新的 `*.loop.json`。每次运行新建逻辑会话与电路积分状态。一个实验中复用编译计划与矩阵分解，不逐拍重算先前区间。

`run_loop(plan, cancel=event, progress=callback)` 的进度参数为已推进的纳秒数和总纳秒数。设置 `threading.Event` 会抛出 `concurrent.futures.CancelledError`，不返回部分轨迹。`result.analysis.export(path)` 导出完整电路轨迹，`result.export_controls(path)` 导出控制拍。含工程时用 `result.workspace_binding().runtime_at(index)` 生成设备帧，或用同一映射的 `export(path)` 导出回放。

电路网格最多 10 万行、200 万个驱动值、100 万个积分子步。控制输入和输出合计最多 200 万个值，控制拍数乘以图槽位数最多 1000 万。超过上限会停止并提示调整。可缩短实验时长或减少不必要的端口。加大步长会改变积分误差，改变采样周期还会改变控制器和 PWM 的时序。请用[收敛测试](../tests/test_loop_engine.py)核对数值精度，合成结果不能代替真实系统验证。
