# 从 VVPhmi 到 VVPulse 2.0

已有现场工程请继续用原有软件运行。VVPulse 的 [2.0.0.dev2 开发预览](releases/2.0.0.dev2.md) 适合在本机做设备组态、记录回放、实测对照与离散闭环实验。原有 `.iprj`、`project.json` 和协议驱动不能直接装入新工作台。

## 功能对照

保留原始工程和记录，先选一份副本核对以下任务。

| 任务 | VVPulse 现在可用 | 继续使用 VVPhmi |
| --- | --- | --- |
| 工程与布置 | [Designer](designer.md) 新建设备、连线和信号，调整布局与主读数。Studio 打开 `*.vvp.json` | 工程归档、参数表导入、通信地址和点位缩放配置 |
| 现场驱动与采集 | [Bridge](bridge.md) 经许可读取同一账户的本机只读标量缓存，生成离线快照 | 内置及外部协议驱动、启停采集、通信监视和真实设备操作 |
| 监视与单设备调试 | 在连接图选中设备，查看已载入的值、质量和时间 | 实时分组监视、悬浮观察、单设备调试工作台和点位操作 |
| 数据记录与回放 | [Recordings](../plugins/recordings/README.md) 使用设备工程和信号长表回放。[Simulation](simulation.md) 可从旧数据记录 CSV 选两列电压作分析 | 现场连续记录和原始点表管理 |
| 波形与示波器 | [仿真波形](using-circuits.md) 可缩放、平移，用双游标比较模型值，对照参考列 | 工程点位实时趋势、数组录波、多路分轨和外接示波器 |
| 报警 | 当前工作台可查看信号质量，尚无报警模块 | 规则、越限与恢复、历史统计和确认 |
| Agent | Bridge 仅使用旧版本机 Agent 的只读查询。仿真命令可输出本地 JSON | 旧版 Agent 的界面操作与采集控制 |
| 启动任务 | 可指定启动工程和[会话权限](permissions.md)，插件由用户手动打开 | 驱动预加载、仪器识别、自动启动仿真或采集 |
| 教学与仿真 | Teaching 提供合成实验。[Simulation](loop-studio.md) 配合 [Logic](logic.md) 计算电路和离散反馈，支持单步检查控制器、波形复算与设备图回放 | 旧工程配套的设备协议仿真和联调流程 |

已有 VVPulse 工程仍使用 `vvpulse.project/1`。`vvpulse.logic/1` 图可继续做单次求值和 C99 导出。准备闭环实验时请另建 `vvpulse.logic/2` 副本，补齐采样周期、输入和输出单位，再在 Simulation 核对信号映射。完整实验保存为 `.loop.json`，仅打开 `.vvp.json` 无法恢复控制器和电路。

## 先试一份数据

- **先用合成数据熟悉流程**。选装 Teaching、Simulation 和 Logic。在 Teaching 导出[闭环降压实验](control-lab.md)，再在 Simulation 选择「闭环实验」并打开 `buck-control/buck.loop.json`。无需打开任何现场工程。

- **只看已有读数**。使用 Bridge 导出配套的 `snapshot.vvp.json` 与 `recording.csv`，再在 Recordings 依次打开。快照可能遗漏轮询间的变化，读数仍可能敏感。
- **核对电路**。在 Simulation 选择「转换 VVPhmi 记录」，将「时间」表头的旧数据记录转换为 `time_s,input_v,measured_v`。打开配有驱动 `input_v` 和电压探针 `v` 的电路，载入转换后的 CSV。若要在自己的连接图上回放，请用[探针映射](bindings.md)另存信号长表。电路轨迹与 Recordings 长表用途不同。

## 后续模块的权限建议

以下是拆分建议，当前没有这些插件。现场协议与采集可分成驱动适配器和只读采集服务，按设备逐项授权。单设备调试和设备写入应独立确认。趋势与报警可先消费只读样本，报警确认和规则编辑另授权限。外接仪器应单独授权。Agent 和启动任务宜只调用已经明确允许的本机操作，默认关闭，不从工程文件自动执行。

## 开发自己的插件

源码版可参考 [Recordings 的包定义](../plugins/recordings/pyproject.toml)，在自己的包中加入入口。

```toml
[project.entry-points."vvpulse.providers"]
local_view = "local_view:provider"
```

`local_view` 模块导出实例或无参类 `provider`，其 `id` 必须等于入口名 `local_view`，并提供字符串 `title`、`description`。实现 `open(parent)`，用户确认后返回 `vvpulse.core.Runtime`，取消则返回 `None`。在运行 Studio 的同一个虚拟环境执行 `python -m pip install ./local_view`，重启后在工程模式的插件中心验证。插件随宿主进程运行，拥有当前用户权限，只应安装可信代码。

[Windows 安装版](installation.md) 只接收同一次构建清单内的组件，校验文件集合与 SHA-256。系统 Python 里的包不会自动加入安装版。新增组件需要纳入构建清单、依赖和测试后重新打包。文件校验不能证明发布者身份，现有会话权限也不提供进程隔离。详见[架构与信任边界](architecture.md)。
