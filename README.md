# VVPulse

**画设备连接图，在每台设备上看关键读数，再用电路仿真对照实测波形。** 在 Designer 里组态，在 Simulation 里画电路、接探针、运行模型。把探针对应到设备信号后，同一张设备图既能查看选中帧，也能回放导出的仿真记录。

**2.0.0.dev1 开发预览** · [安装和启动](#安装和启动) · [设备组态](docs/designer.md) · [原理图与降压波形](docs/schematic.md) · [实测对照](docs/using-circuits.md)

![Studio 中五台设备的主读数，选中 RC 滤波器后右侧显示滤波输出和时间常数](docs/assets/studio-teaching.png)

上图来自选装的教学插件。合成脉冲输入为 3 V，10 ms 时滤波输出约为 1.89 V。卡片显示设备的第一个信号，点选设备可查看全部信号、质量和采样时间。

VVPulse 是 [VVPhmi](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools) 的后继项目。Studio 本体从空白工作台启动，负责打开本地工程、显示连接图和读数。已有 VVPhmi 工程、设备通信和现场监视请继续使用 [VVPhmi 稳定版](https://github.com/Artorias-Adon/VVVPrefect-elec-Tools/releases)。两者工程格式不同。

## 安装和启动

**Windows x64** 登录 GitHub 后进入 [Windows preview installer](https://github.com/Artorias-Adon/VVPulse/actions/workflows/installer.yml)，选择带绿色对勾的成功运行，展开 **Artifacts** 下载并解压预览包。产物保留 7 天，安装包未签名。只有具备仓库写入权限的成员可手动触发构建，下载已有产物无需触发。

默认「仅安装工作台」，初次体验可通过「自定义安装」选装 Teaching、Designer、Simulation 和 Recordings。安装后可在工程模式的「插件中心」添加同次构建的 `*.vvpplugin` 离线组件，重启生效。移除组件请按[安装说明](docs/installation.md)重新运行安装程序。

**Python 3.11+** 建议使用独立虚拟环境。在源码根目录执行以下命令。第二条安装四个可选插件，只看已有工程时可跳过。

```sh
python -m pip install .
python -m pip install ./plugins/teaching ./plugins/designer ./plugins/simulation ./plugins/recordings
python -m vvpulse
```

打开已有工程可用 `python -m vvpulse "path/to/project.vvp.json"`。工程文件只保存结构，单独打开时信号显示「未采样」。拖动空白处平移，滚轮缩放，点「适应画面」查看全图。

## 随时查看离线帮助

点击工作台右上角「帮助」或按 **F1**。左侧按工作台和已安装插件列出当前会话可用的主题。按 **Ctrl+F** 搜索标题、正文或关键词。点图片可放大，点「查看演示」播放本地视频。

在插件中心选择一项，点「插件帮助」即可先看用法，无需启动插件。在插件操作窗口里也可按 **F1** 查看对应说明。内置演示配有画面字幕，点「放大观看」可查看细节，按 **Esc** 回到原文。播放组件不可用时仍可阅读图文。[帮助使用与故障排查](docs/installation.md#离线帮助)

## 从设备组态到电路仿真

**[先看动态设备图](docs/bindings.md)** 只需 Teaching 和 Recordings。打开 Teaching，点「导出同步降压实验…」，选一个父目录。打开 Recordings，依次选新建的 `buck-lab/buck.vvp.json` 和 `buck-lab/buck-reference.csv`，点「播放」查看开关节点电压、电感电流和输出电压。数据来自合成解析参考，无需先建工程。早期预览版的 `buck-lab` 若只有两个文件，请用新版 Teaching 换一个父目录重新导出。

1. **创建连接图。** 在空白工作台点「新建工程」。添加设备并拖动排布，选起点后点「连线」。给设备添加单位为 `V` 或 `A` 的信号，选中一项点「设为主读数」。点「另存为…」保存工程，再点「在工作台打开」。
2. **画电路或导入教学实验。** 按上方步骤导出实验，已有 `buck-lab` 可直接使用。打开 Simulation，选「绘制或编辑电路」，打开 `buck-lab/buck.circuit.json`。也可[从空白放置元件、接线和添加探针](docs/schematic.md)。设备连线不定义电气连接。
3. **核对波形。** 点「运行仿真」，在「载入测量 CSV」页选择 `buck-lab/buck.csv`，将积分子步设为 2 后运行。选探针 `v` 比较模型和合成参考。关闭预览可返回原图修改和复算。使用实测记录时，按[数据要求](docs/using-circuits.md)核对时间、单位与方向。
4. **回到设备图。** 在波形上选时刻，点「映射到工程…」，逐个选择单位相同的目标信号。可用自己的工程，也可将 `sw_v`、`i`、`v` 手动映射到 `buck.vvp.json` 的同名信号。点「映射选中帧并打开」查看当前模型值。
5. **回放整段记录。** 需要整段模型值时，先在[映射窗口](docs/bindings.md)点「导出整段记录…」保存 CSV。在 [Recordings](plugins/recordings/README.md) 中先选目标工程，再选该 CSV。点「播放」观察读数变化，也可切到数据表逐帧核对。

## 六个可选插件

源码安装时，在同一 Python 环境中执行对应命令，重启 Studio。打开「插件中心」，核对插件来源后点「信任并打开」。

| 插件 | 用途 | 安装命令 |
| --- | --- | --- |
| Teaching | 教学实验台、合成数据与电路模型 | `python -m pip install ./plugins/teaching` |
| [Designer](docs/designer.md) | 设备连接、布局、信号和主读数 | `python -m pip install ./plugins/designer` |
| [Simulation](docs/using-circuits.md) | 绘制电路、仿真、实测对照和 RC 参数辨识 | `python -m pip install ./plugins/simulation` |
| [Recordings](plugins/recordings/README.md) | 在连接图和数据表中变速回放多信号记录 | `python -m pip install ./plugins/recordings` |
| [Logic](docs/logic.md) | 计算算术图，导出 C99 计算函数 | `python -m pip install ./plugins/logic` |
| [Bridge](docs/bridge.md) | 手动读取同一账户下本机 VVPhmi 的只读缓存快照 | `python -m pip install ./plugins/bridge` |

想复现首图，在 Teaching 点「进入工作台」，再选「RC 滤波器」。还可以在 Teaching 下拉列表逐项选择格式，点「保存到新文件…」，按下表依次打开配对文件。

| 插件 | 第一个文件 | 第二个文件 |
| --- | --- | --- |
| Simulation | `pulse.circuit.json` | `synthetic-pulse.csv` |
| Recordings | `pulse.vvp.json` | `synthetic-recording.csv` |
| Logic | `pulse.logic.json` | `pulse-inputs.json` |

## 会话与数据

- 「权限」可将工程模式收紧为离线分析或只看工程，也可执行 `python -m vvpulse --access offline` 或 `python -m vvpulse --access view`。放宽需重启。[会话权限](docs/permissions.md)限制工作台入口，插件仍以当前用户权限运行。请只加载可信代码。
- 读取本机快照前，先在 VVPhmi 的「设置 → AI Agent」选择「只读」。Bridge 需要本次许可，不启停采集，不写设备。导出的测量值仍可能敏感，请查看[限制与隐私说明](docs/bridge.md)。
- 导入 VVPhmi「数据记录」可在 Simulation 选「转换 VVPhmi 记录」。[一阶 RC 辨识](docs/simulation.md)按时间顺序用约 70% 采样点估计时间常数，余下部分验证。

## 终端与开发资料

以下命令分别校验工程、输出完整结构、转换波形。最后一条需安装 Simulation，假设第 1 列为时间、第 2 和 3 列为以全角 `（V）` 结尾的输入和实测输出。请按实际列号调整。

```sh
python -m vvpulse validate "path/to/project.vvp.json" --json
python -m vvpulse inspect "path/to/project.vvp.json" --json
python -m vvpulse_simulation import-vvphmi SOURCE.csv DEST.csv --input-column 2 --measured-column 3 --json
```

[架构与插件接口](docs/architecture.md) · [编写插件帮助](docs/help-authoring.md) · [电路求解方法](docs/circuit.md) · [路线图](docs/roadmap.md) · [贡献与测试](CONTRIBUTING.md) · [GPL-3.0-or-later](LICENSE)
