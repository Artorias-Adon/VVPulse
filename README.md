# VVPulse

VVPulse 是 [VVPhmi](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools) 的后继项目。打开工程后，沿着连接图选择设备，就能看到这个节点的信号、数值、单位、质量和采样时间。教学、录制数据查看和仿真分别由可选插件提供。

**2.0.0.dev1 是开发预览版。** 当前版本支持本地工程和离线数据分析。已有 VVPhmi 工程、设备通信和现场监视请继续使用 [VVPhmi 稳定版](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools/releases)。两个项目的工程格式不同。

![VVPulse Studio 选中 RC 滤波器，右侧显示时间常数和滤波输出](docs/assets/studio-teaching.png)

上图来自选装的教学插件。10 ms 时刻的 1.89 V 是合成信号。单独安装 Studio 会从空工作台启动。

## 安装和启动

准备 Python 3.11 或更高版本，建议使用独立虚拟环境。下载并解压本仓库源码，进入包含 `pyproject.toml` 的根目录，执行以下命令。安装时会一并安装 PySide6。

```sh
python -m pip install .
python -m vvpulse
```

已有工程时，可以点击「打开工程」，也可以执行 `python -m vvpulse "path/to/project.vvp.json"`。滚轮缩放，拖动画布空白处平移，点「适应画面」查看全图。点选节点或使用右侧下拉列表切换设备。将鼠标悬停在信号上可查看完整读数和纳秒时间戳。

工程只保存结构。单独打开工程时显示「未采样」属于正常状态。加载数据后，时间沿用数据源的时间基准。切换工程或关闭窗口前，请在对应插件里导出需要保留的数据。

## 选择插件

在同一 Python 环境、同一源码根目录，按需执行下表中的命令。三个插件可独立安装。重启 Studio，点击「插件中心」，选中插件并确认信任其来源。

| 用途 | 安装命令 | 入口 |
| --- | --- | --- |
| 从五个虚拟设备认识信号流向，保存教学工程、导出合成波形 | `python -m pip install ./plugins/teaching` | Teaching |
| 计算一阶 RC 低通响应，比较模型与测量结果 | `python -m pip install ./plugins/simulation` | Simulation |
| 读取工程和多信号采样记录，查看指定时刻的最新读数 | `python -m pip install ./plugins/recordings` | Recordings |

- **第一次体验**可以选择 Teaching，点击「进入工作台」。先看脉冲源，再点 RC 滤波器和示波器，对照同一时刻的电压。
- **分析波形**时，用 Simulation 打开带 `time_s,input_v` 两列的 CSV。可增加 `measured_v` 列来计算偏差。教学插件导出的合成 CSV 也能直接使用。详见[计算方法和数据要求](docs/simulation.md)。
- **浏览采样记录**时，用 Recordings 先选 `*.vvp.json`，再选包含 `time_ns,signal,value,quality` 四列的 UTF-8 CSV。每行代表一个信号的一次采样，信号 ID 要与工程匹配。按纳秒时间升序排列，同一时刻可有不同信号。教学波形 CSV 与这种长表格式不同。

**只安装和打开来源可信的插件。** 插件通过 Python 的 `vvpulse.providers` 入口点注册。Studio 启动时读取入口元数据，确认打开时才加载对应代码。插件在当前用户权限下运行，目前没有权限隔离。

## 在终端检查工程

将下列路径替换成实际文件路径。两个子命令都支持 `--json`，运行时无需打开图形界面或加载插件。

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
