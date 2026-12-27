# VVPulse

**当前主线验收**　[Windows 实机验收提示词](docs/windows-acceptance.md) · [MIT 自有代码许可](LICENSE) · [第三方声明](THIRD-PARTY-NOTICES.md)

**开发自己的插件**　从[插件开发预览指南](docs/plugin-development.md)开始。使用独立 Python 环境创建插件、检查入口并在工作台验证。Windows 安装程序只接受同次构建的官方离线组件。

维护者可在干净的 Git 工作树中用 Python 3.12、pip、setuptools 77.0.3 以上及 wheel，执行 `python -B packaging/developer/build.py`。产物为 `dist/developer/VVPulse-2.0.0rc2-plugin-kit.zip`。打包脚本使用 Git 索引中的模块名单与工作树文件内容，构建前核对暂存及未暂存修改。已有同名 ZIP 时先保留旧版或换用新工作树。

当前源码为 **2.0.0rc2 发行候选版（实机验收中）**。下方公开下载仍为 dev2。新版可从[工程管理](docs/projects.md)保存工程、恢复草稿和检查插件需求，支持[本机账户](docs/accounts.md)与[旧工程迁移](docs/migration.md)。已有工程可在插件中心选择 Recordings，点击「信任并打开面板」观察单个信号。详见[候选版说明](docs/releases/2.0.0rc2.md)。

**在同一个离线实验里画电路、编辑控制器、看设备读数。** 修改目标电压或控制参数，复算后可直接比较两次响应。选中一个时刻，波形、探针和设备图会一起更新。

[下载 Windows x64 开发预览版](https://github.com/Artorias-Adon/VVPulse/releases/tag/v2.0.0.dev2) · [发行说明](docs/releases/2.0.0.dev2.md) · [安装指南](docs/installation.md) · [闭环实验](docs/loop-studio.md)

![同步降压闭环实验。目标电压在 10 ms 时从 8 V 变为 12 V，绿色曲线显示输出响应](docs/assets/closed-loop.png)

上图来自 Teaching 的合成实验。10.75 ms 时输出约为 9.97 V，控制器给出的占空比约为 48.52%。你可以沿着反馈线看出控制器读取了哪个探针。

## 安装与启动

**Windows x64 · 2.0.0.dev2**　从[发布页](https://github.com/Artorias-Adon/VVPulse/releases/tag/v2.0.0.dev2)下载 `VVPulse-2.0.0.dev2-win-x64-setup.exe`。这是未签名的开发预览版，运行前请核对来源和 `SHA256SUMS.txt`。安装程序包含工作台与六个可选插件，无需另装 Python。

- 默认只安装 **Studio**。可以打开本地 `.vvp.json`，在连接图查看设备、信号定义和采样状态。单独打开工程时，读数显示「未采样」。
- 初次体验建议自定义安装 **Teaching、Simulation 和 Logic**。如需编辑设备图或回放记录，再选 Designer 和 Recordings。
- 后续添加插件可下载 `VVPulse-2.0.0.dev2-offline-plugins.zip`，解压后在「插件中心」选择同次构建的 `.vvpplugin` 文件，确认后重启。下载完成后，安装、计算和帮助均可离线使用。

## 跑一次降压实验

1. 打开 **Teaching**，点「导出闭环降压实验…」，选一个父目录。关闭教学实验台，进入 **Simulation → 闭环实验**，点「打开…」，选择 `buck-control/buck.loop.json`。
2. 确认信任 **Logic** 的编译功能。点「校验」和「运行」，在「波形对照」选探针 `v` 和输入 `target`，查看 10 ms 前后的变化。左、右键放置两个游标，滚轮缩放。
3. 在「信号映射」点 `target`，把终值从 12 V 改为 13 V。点「复算」，选择「上次运行 · 同信号」比较两条曲线。切到「设备图」拖动滑块，查看目标、占空比、电感电流和输出电压。

![把终值改为 13 V 后的设备图。20 ms 时输出约为 13 V，PI 控制器的占空比约为 0.553](docs/assets/loop-workspace.png)

4. 要改设备布局，进入「设备图 → 配置映射…」，在工程模式下点「绘制设备图…」调用 **Designer**。核对各信号的单位和方向，点「将设备图加入实验」，再另存整份 `.loop.json`。
5. 要把当前结果带回 Studio，点「打开设备帧」。需要整段回放时，先在「设备图」中点「另存工程…」和「导出回放…」，再用 **Recordings** 依次选择导出的工程和 CSV。

[完整操作指南](docs/loop-studio.md) · [核对解析参考](docs/control-lab.md) · [从自己的原理图开始](docs/schematic.md) · [文件格式与计算顺序](docs/closed-loop.md)

## 单独检查控制器

在 Logic 中打开 `buck-control/buck.logic.json`，点「导入输入…」选择 `buck-inputs.json`。连续点两次「单步」，保持目标为 8 V、反馈为 0 V，可看到 `duty` 从 0.08 增至 0.10。虚线表示一拍延时。双击节点修改运算，复位后可从同一初值重算。

![Logic 显示离散 PI 图第二拍的节点值。积分状态为 0.02，占空比为 0.1](docs/assets/logic-editor.png)

单独试算使用手动输入。需要观察电路反馈时，在闭环实验的「模型设置」点「编辑控制图…」，修改后点「应用到实验」，再核对映射并复算。Logic 也可将计算图导出为 [C99 函数](docs/logic.md)。

## 六个可选插件

| 插件 | 适合的任务 |
| --- | --- |
| [Teaching](plugins/teaching/README.md) | 导出 RC、固定占空比降压和闭环降压实验，提供合成数据与参考值 |
| [Simulation](docs/using-circuits.md) | 绘制和求解电路，对照实测波形，辨识一阶 RC 参数。运行闭环实验时需要 Logic |
| [Logic](docs/logic.md) | 编辑离散控制图、逐拍查看节点值、导出 C99，保留单次算术图预览 |
| [Designer](docs/designer.md) | 设计设备连接图，编辑设备、信号、布局与主读数 |
| [Recordings](plugins/recordings/README.md) | 让设备图和数据表同步回放，核对各路信号原始采样时刻 |
| [Bridge](docs/bridge.md) | 经许可读取同一账户下本机 VVPhmi 的只读缓存，生成离线快照 |

**实测数据**可以用 [Simulation 导入本地 CSV](docs/simulation.md)，对照多元件模型或估计一阶 RC 时间常数。教学波形和闭环结果都是合成数据，不能代替实测验证。VVPulse 不直接打开原有现场工程，不提供现场驱动、设备写入或硬实时控制。[数据迁移与使用范围](docs/migration.md)

**帮助与权限**　按 **F1** 查看当前窗口的离线图文和视频，按 **Ctrl+F** 搜索。插件以当前系统账户的权限运行。首次跨插件调用会说明用途，核对来源后再授权。可在「权限」中收紧为离线分析或只看工程。[会话权限](docs/permissions.md)

## 源码安装与命令行

在 Python 3.11 或更高版本的独立环境中，从仓库根目录运行。第二条安装上面示例用到的五个插件，可按需删减。

```sh
python -m pip install .
python -m pip install ./plugins/teaching ./plugins/simulation ./plugins/logic ./plugins/designer ./plugins/recordings
python -m vvpulse
```

只校验设备工程需要主包。下列其余命令需要相应插件，路径以教学实验导出的父目录为基准。命令行不会弹出 Studio 的授权窗口，请自行核对所安装的插件。

```sh
python -m vvpulse validate buck-control/buck.vvp.json --json
python -m vvpulse_logic run buck-control/buck.logic.json buck-control/buck-inputs.json --json
python -m vvpulse_simulation validate-loop buck-control/buck.loop.json --json
python -m vvpulse_simulation loop buck-control/buck.loop.json --recording replay.csv --json
```

最后一条命令将设备回放长表写入新的 `replay.csv`。用 Recordings 先选 `buck-control/buck.vvp.json`，再选该 CSV。另有[电路轨迹和控制拍导出](docs/closed-loop.md#命令行)。

[架构与插件接口](docs/architecture.md) · [帮助编写](docs/help-authoring.md) · [电路求解方法](docs/circuit.md) · [路线图](docs/roadmap.md) · [贡献与测试](CONTRIBUTING.md) · [MIT](LICENSE)
