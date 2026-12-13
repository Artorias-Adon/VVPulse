# VVPulse

VVPulse 是 [VVPhmi](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools) 的后继项目。Studio 主程序专注于**连接图和信号读数**。选中节点即可查看信号名称、数值、单位、质量和采样时间。教学、仿真、录制数据查看和逻辑计算由四个独立插件提供，均可选装。

**2.0.0.dev1 是开发预览版。** 当前版本支持本地工程和离线数据分析。已有 VVPhmi 工程、设备通信和现场监视请继续使用 [VVPhmi 稳定版](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools/releases)。两个项目的工程格式不同。

![VVPulse Studio 选中 RC 滤波器，右侧显示时间常数和滤波输出](docs/assets/studio-teaching.png)

上图来自选装的教学插件。10 ms 时刻的 1.89 V 是合成信号。单独安装 Studio 会从空工作台启动。

## 安装和启动

### Windows x64 开发预览安装包

在 GitHub Actions 中手动运行 [Windows preview installer](.github/workflows/installer.yml)，构建成功后从本次运行的 Artifacts 下载安装包。该流程生成未签名的开发预览产物，不会创建正式发行版。

默认只安装 Studio。通过「自定义安装」勾选需要的插件。安装版无需另装 Python，详见[安装与构建说明](docs/installation.md)。

以后也可在 **插件中心 → 添加离线插件…** 选择与安装程序来自**同一次 Actions 构建**的 `*.vvpplugin` 文件。每个文件只含一个组件。Studio 会核对文件清单和 SHA-256，确认后写入安装目录中的 `user-plugins`。重启 Studio 后才能手动打开新插件。添加过程不会执行插件代码，也不会覆盖已有组件。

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
| 从五个虚拟设备认识信号流向，保存教学工程、导出合成波形 | `python -m pip install ./plugins/teaching` | Teaching |
| 计算一阶 RC 响应，用实测输出估计时间常数并检验误差 | `python -m pip install ./plugins/simulation` | [Simulation](docs/simulation.md) |
| 读取工程和多信号采样记录，查看指定时刻的最新读数 | `python -m pip install ./plugins/recordings` | [Recordings](plugins/recordings/README.md) |
| 校验并执行算术计算图，通过命令行导出 C99 计算函数 | `python -m pip install ./plugins/logic` | [Logic](docs/logic.md) |

- **第一次体验**可以选择 Teaching，点击「进入工作台」。先看脉冲源，再点 RC 滤波器和示波器，对照同一时刻的电压。
- **分析实测波形**时，Simulation 读取 `time_s,input_v`，可附加 `measured_v`。辨识时间常数时，按时间顺序用前约 70% 的采样点估计，留出其余约 30% 验证。教学插件导出的合成波形可直接读取。
- **浏览采样记录**时，Recordings 先选 `*.vvp.json`，再选 `time_ns,signal,value,quality` 四列长表。每行记录一个信号的一次采样，信号 ID 须与工程匹配。
- **计算多路输入**时，Logic 读取独立的 `*.logic.json`，填入数值即可预览结果。命令行支持 JSON 校验、求值和 C99 导出。Studio 的连接图只表达拓扑关系。

**只安装和打开来源可信的插件。** 插件通过 Python 的 `vvpulse.providers` 入口点注册。Studio 启动时读取入口元数据，确认打开时才加载对应代码。插件在当前用户权限下运行，目前没有权限隔离。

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
