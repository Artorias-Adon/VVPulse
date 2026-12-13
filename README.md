# VVPulse

VVPulse 是 [VVPhmi](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools) 的后继项目。Studio 主程序专注于**连接图和信号读数**。选中节点即可查看信号名称、数值、单位、质量和采样时间。工程设计、教学、仿真、录制回放、逻辑计算和本机快照由六个独立插件提供。

**2.0.0.dev1 是开发预览版。** 当前版本支持本地工程和离线数据分析。已有 VVPhmi 工程、设备通信和现场监视请继续使用 [VVPhmi 稳定版](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools/releases)。两个项目的工程格式不同。

![VVPulse Studio 选中 RC 滤波器，右侧显示时间常数和滤波输出](docs/assets/studio-teaching.png)

上图来自选装的教学插件。10 ms 时刻的 1.89 V 是合成信号。单独安装 Studio 会从空工作台启动。

## 从哪里开始

- **想先体验工作台**，选装 Teaching，在插件中心选择「信任并打开」，点击「进入工作台」。依次选中脉冲源、RC 滤波器和示波器，观察同一时刻的输入和输出。
- **想从空白设计设备连接图**，选装 [Designer](docs/designer.md)，在空白工作台点「新建工程」。添加设备并拖动排布，再添加连线和信号。先「另存为…」，再点「在工作台打开」。设备连接图不包含仿真方程。
- **已有实测波形**，选装 [Simulation](docs/using-circuits.md)，选择电路模型和对应的测量 CSV，对比电压、电流和实测输出。单独选择 CSV 可进入[一阶 RC 分析](docs/simulation.md)。
- **想查看正在运行的 VVPhmi 缓存**，选装 [Bridge](docs/bridge.md)，在同一台电脑、同一账户下手动读取只读快照。工作台显示选定的离线结果，不会持续刷新。

## 安装和启动

### Windows x64 开发预览安装包

在 GitHub Actions 中手动运行 [Windows preview installer](.github/workflows/installer.yml)，构建成功后从本次运行的 Artifacts 下载安装包。该流程生成未签名的开发预览产物，不会创建正式发行版。

默认只安装 Studio。通过「自定义安装」勾选需要的插件。安装版无需另装 Python，详见[安装与构建说明](docs/installation.md)。

以后也可在工程模式下点击 **插件中心 → 添加离线插件…**，选择与安装程序来自**同一次 Actions 构建**的 `*.vvpplugin` 文件。每个文件只含一个组件。Studio 会核对文件清单和 SHA-256，确认后写入安装目录中的 `user-plugins`。重启 Studio 后才能手动打开新插件。添加过程不会执行插件代码，也不会覆盖已有组件。

如没有匹配的离线包，或需要移除插件，请关闭 Studio，重新运行同版本安装程序，保持原安装位置并勾选所有需要保留的组件。请勿混用其他构建的离线包或向安装目录执行 pip 安装。

### 从 Python 源码启动

准备 Python 3.11 或更高版本，建议使用独立虚拟环境。下载并解压本仓库源码，进入包含 `pyproject.toml` 的根目录，执行以下命令。安装时会一并安装 PySide6。

```sh
python -m pip install .
python -m vvpulse
```

已有工程时，可以点击「打开工程」，也可以执行 `python -m vvpulse "path/to/project.vvp.json"`。滚轮缩放，拖动画布空白处平移，点「适应画面」查看全图。点选节点或使用右侧下拉列表切换设备。将鼠标悬停在信号上可查看完整读数和纳秒时间戳。

工程只保存结构。单独打开工程时显示「未采样」属于正常状态。加载数据后，时间沿用数据源的时间基准。请保留原始输入文件，切换工程前按需导出计算结果。

## 选择插件

下表中的命令仅适用于源码安装，请在与 Studio 相同的 Python 环境中，从源码根目录执行。重启 Studio，点击「插件中心」，选中插件并确认信任其来源。

| 用途 | 安装命令 | 入口 |
| --- | --- | --- |
| 创建、编辑和保存设备连接图与信号定义 | `python -m pip install ./plugins/designer` | [Designer](docs/designer.md) |
| 从五个虚拟设备认识信号流向，保存教学工程、导出合成波形 | `python -m pip install ./plugins/teaching` | Teaching |
| 计算线性 RLC 电路，比较实测波形，辨识一阶 RC 时间常数 | `python -m pip install ./plugins/simulation` | [Simulation](docs/using-circuits.md) |
| 读取工程和多信号采样记录，查看指定时刻的最新读数 | `python -m pip install ./plugins/recordings` | [Recordings](plugins/recordings/README.md) |
| 校验并执行算术计算图，通过命令行导出 C99 计算函数 | `python -m pip install ./plugins/logic` | [Logic](docs/logic.md) |
| 读取同一账户的 VVPhmi 标量缓存，保存离线记录 | `python -m pip install ./plugins/bridge` | [Bridge](docs/bridge.md) |

## 用同一组教学数据完成四项练习

1. **Teaching** 提供五台虚拟设备和一组脉冲波形。在导出列表中逐项选择文件并点「保存到新文件…」。下列三项练习各用一对文件，可独立完成。
2. **Simulation** 先打开实验电路 `pulse.circuit.json`，再选合成波形 `synthetic-pulse.csv`。切换电压探针和电流探针，比较模型输出与合成读数。也可直接打开波形，按一阶 RC 模型辨识时间常数。辨识按时间顺序使用前约 70% 采样点估计，其余点验证。
3. **Recordings** 先选教学工程 `pulse.vvp.json`，再选录制长表 `synthetic-recording.csv`。拖动滑条查看 0 至 80 ms 的信号。长表的四列是 `time_ns,signal,value,quality`，与仿真波形 CSV 格式不同。
4. **Logic** 打开 `pulse.logic.json` 和输入文件 `pulse-inputs.json`，计算电阻压降和电流，与工作台上 10 ms 的读数对照。命令行还可导出独立的 C99 计算函数。

## 会话权限

从工具栏的「权限」查看近期操作或收紧当前窗口的权限。收紧后仍可查看已有读数，放宽需要重新启动。可用 `python -m vvpulse --access offline` 或 `python -m vvpulse --access view` 指定启动模式。

| 模式 | 本次会话可用功能 |
| --- | --- |
| 工程模式（默认） | 查看工程，按需打开可信插件。新建和编辑需 Designer。Windows 安装版可添加离线组件 |
| 离线分析 | 查看工程，使用通过本地包核验的 Teaching、Simulation、Recordings 和 Logic |
| 只看工程 | 打开工程和查看节点读数，停用全部插件 |

**只安装和打开来源可信的插件。** 插件通过 Python 的 `vvpulse.providers` 入口点注册。Studio 启动时读取入口元数据，确认打开时才加载对应代码。插件在当前用户权限下运行，目前没有权限隔离。

## 读取本机 VVPhmi 快照

在 VVPhmi 的「设置 → AI Agent」选择「只读」。在 Studio 工程模式中打开 Bridge，填写实例名、勾选本次许可，再点「读取一次」或「读取 10 次」。控制模式会被拒绝。Bridge 不启停采集，不写设备。用完后请关闭 VVPhmi 的本机接口。

快照保留原设备与点位名。Bridge 的「导出工程和记录…」默认改用编号和相对时间，不导出实例名、原始名称、地址或绝对采样时间。读数本身仍可能敏感。导出的工程和长表可用 Recordings 回放。缓存轮询可能漏掉中间变化，详见[限制和隐私说明](docs/bridge.md)。

## 从 VVPhmi 数据记录导入波形

在装有 Simulation 的 Python 环境中，将 VVPhmi「数据记录」导出的 CSV 转成新的仿真输入文件。下面假设第 1 列为时间，第 2、3 列分别为输入和实测输出。请按实际列号修改，所选两列的标题须以全角 `（V）` 结尾。

```sh
python -m vvpulse_simulation import-vvphmi SOURCE.csv DEST.csv --input-column 2 --measured-column 3 --json
```

转换保留源文件，不覆盖已有目标文件。用 Simulation 打开 `DEST.csv`，核对初值和采样间隔后再计算。VVPhmi 记录的是主机时间，多通道读数可能不同步。详见[数据要求和辨识方法](docs/simulation.md)。

## 在终端检查工程

以下命令适用于 Python 环境。将路径替换成实际文件路径，运行时无需打开图形界面或加载插件。

```sh
python -m vvpulse validate "path/to/project.vvp.json" --json
python -m vvpulse inspect "path/to/project.vvp.json" --json
```

`validate` 返回校验结果和节点、连线、信号的数量。`inspect` 输出完整工程结构，可能包含自定义设备和信号名称，请在分享前检查内容。

## 开发资料

- [工程格式、数据更新与插件接口](docs/architecture.md)
- [路线图和验证目标](docs/roadmap.md)
- [贡献与测试](CONTRIBUTING.md)

许可证为 [GPL-3.0-or-later](LICENSE)。
