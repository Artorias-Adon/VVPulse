# Windows 开发预览安装包

## RC2 本地验收构建

当前分支使用 2.0.0rc2。下面的公开下载和安装说明适用于 dev2。构建 RC2 时，`make_components.py` 同时生成单个插件包及 `VVPulse-2.0.0rc2-offline-plugins.zip`，外层校验清单覆盖合集和分包。安装版可直接在「插件中心 → 添加离线插件…」选择同次构建的合集，勾选需要的组件。逐项确认后才开始写入，取消任一确认会取消整批。重启后使用新插件。

从 dev1、dev2、dev3 或 RC1 升级的安装脚本仅按清单处理旧组件元数据，不自动清理未知文件。升级前请保存工程、退出程序，在安装器勾选所有需要保留的组件。实际安装、升级和卸载仍须在 Windows 安装包上验证。

## dev2 已发布版本

VVPulse 2.0.0.dev2 是 Windows x64 开发预览版。安装包未签名。请从项目发布页取得文件，运行前核对来源、版本和校验值。

## 下载现有预览包

打开 [v2.0.0.dev2 预览发行版](https://github.com/Artorias-Adon/VVPulse/releases/tag/v2.0.0.dev2)。项目提供三份附件。

| 附件 | 内容 |
| --- | --- |
| `VVPulse-2.0.0.dev2-win-x64-setup.exe` | 默认安装工作台，安装时可勾选插件 |
| `VVPulse-2.0.0.dev2-offline-plugins.zip` | 可选下载。解压后有六个 `.vvpplugin` 文件和一份用于校验这六个分包的 `SHA256SUMS.txt` |
| `SHA256SUMS.txt` | 发布页单独提供的校验文件，包含安装程序和整个插件 ZIP 的 SHA-256 |

在下载目录中用 PowerShell 核对文件，比较发布页校验文件中对应文件名之前的 64 位摘要。没有下载插件 ZIP 时跳过第二条。请将插件包解压到新目录，避免与外层的同名校验文件混淆。

```powershell
Get-FileHash -LiteralPath .\VVPulse-2.0.0.dev2-win-x64-setup.exe -Algorithm SHA256
Get-FileHash -LiteralPath .\VVPulse-2.0.0.dev2-offline-plugins.zip -Algorithm SHA256
```

开发者也可登录 GitHub，打开 [Windows preview installer](https://github.com/Artorias-Adon/VVPulse/actions/workflows/installer.yml)，选择成功运行，在 **Artifacts** 下载并解压 `VVPulse-Windows-preview-<提交 SHA>`。这里保留构建时的 `installer/`、`offline/` 两个目录及一份列出安装程序和六个插件相对路径的 `SHA256SUMS.txt`。构建产物保留 7 天。请勿在不同构建之间混用组件。

## 安装、调整和移除

1. 运行 `VVPulse-2.0.0.dev2-win-x64-setup.exe`。默认安装到当前用户的本地程序目录，可更改到自己有写入权限的独立位置。无需管理员权限。不要使用共享写入目录。
2. 默认「仅安装工作台」，无需另外安装 Python。选「工作台和全部插件」可安装全部六项。「自定义安装」可分别勾选 Teaching、Simulation、Recordings、Logic、Designer 和 Bridge。体验[闭环降压课](control-lab.md)请选 Teaching、Simulation 和 Logic。编辑设备图需要 Designer，回放完整信号长表需要 Recordings。
3. 通过开始菜单启动 VVPulse。初次使用可从 Teaching 开始。需要从空白创建连接图时，请选装 Designer 并点「新建工程」。Bridge 只读取本机 VVPhmi 缓存，需要另外勾选会话许可。
4. 若之后需要加装插件，先用解压目录内的校验文件核对所需的 `.vvpplugin`，再在工程模式下点击「插件中心 → 添加离线插件…」。选择单个匹配的组件包，确认后重启。已有组件不会被覆盖。
5. 也可以关闭 VVPulse，重新运行同版本安装程序，保持原安装位置，通过自定义安装增减组件。请勾选全部需要保留的组件，包括后来离线添加的插件。请勿将个人文件放进安装目录。通过 Windows「已安装的应用」可以卸载。

从 2.0.0.dev1 升级时请先关闭工作台，沿用原位置并勾选全部需要保留的插件。安装程序仅按清单清理 dev1 的旧组件元数据和空目录，替换选中的组件，移除未选组件的已知文件。不会递归清空插件目录。若保留了无法识别的旧文件，完整性检查仍会停用组件，按下方说明恢复。

安装版本在可执行文件旁的 `user-plugins` 下查找组件，不读取系统 Python 已安装的插件，也不会向导入路径添加工作目录或工程所在目录。请不要手动混用 pip 安装或修改安装目录。本版不提供自动更新、远程下载插件或签名校验。

启动时如果发现组件缺失文件、版本不符或包含未知内容，安装版会停用全部插件。请先关闭程序，备份并移出 `user-plugins` 目录，再使用同一构建的安装程序恢复组件。

## 离线帮助

1. 点击右上角「帮助」或按 **F1**。没有工程时也能打开。在插件中心选中一项，点击「插件帮助」或按 **F1** 可查看用法，查看帮助不会启动该插件。插件弹窗没有自行使用 F1 时，按键会打开对应说明。系统文件选择框和消息提示框保留各自的按键行为。
2. 在左侧选主题，或按 **Ctrl+F** 搜索标题、正文和关键词。多个搜索词用空格分隔，可进一步缩小范围。清空搜索框恢复完整目录。
3. 点击图片或「放大图片」，滚轮缩放，拖动平移。「适应窗口」可恢复全图。
4. 点「查看演示」或「播放视频」加载本地播放器。可暂停、拖动进度条和重播。点「放大观看」可在独立窗口查看细节。按 **Esc** 或点「返回原文」保留播放进度和暂停状态。切换主题或关闭帮助会停止播放。

工作台和随附插件的视频均为无声演示，操作提示写在画面里。含音轨的视频默认静音，点击「取消静音」可打开声音。

![帮助中心显示工作台主题、分步操作、可放大配图和本地演示入口](assets/help-center.png)

帮助随工作台和插件安装，增减组件后请重启。目录只显示本会话允许使用的插件。「只看工程」仍能查看工作台说明。若某个插件没有主题，请检查会话权限及该插件是否随包提供[离线帮助](help-authoring.md)。

若视频无法播放，可继续阅读操作步骤和配图。请确认使用的是完整安装包，未手动移动视频或 Qt 播放组件。安装版可关闭程序后用同次构建的安装程序修复，并重新勾选需要的组件。帮助中心不会联网下载内容或调用外部播放器。

## 选择会话权限

默认的「工程模式」可用所有已安装的可信插件。「离线分析」仅可打开核验通过的教学、仿真、录制和逻辑插件。「只看工程」停用全部插件。点击工具栏「权限」可查看近期操作并收紧本次会话，放宽需要重启。也可用 `VVPulse.exe --access offline` 或 `VVPulse.exe --access view` 启动。会话权限限制 Studio 提供的操作入口，插件代码仍在当前用户权限下执行。

## 本地构建

使用 Windows x64、Python 3.12 x64 和干净的虚拟环境。先准备好当前项目所需的 PySide6，以及 PyInstaller 6、setuptools 77.0.3 以上和 wheel。编译安装向导还需本机已有 Inno Setup 6.3 以上的 ISCC。构建脚本只使用当前环境和本地源码。

```powershell
python -B packaging/windows/build.py
ISCC.exe packaging/windows/VVPulse.iss
python -B packaging/windows/make_components.py
```

首条命令为六个插件分别构建本地 wheel，将主程序冻结为独立目录，并在无组件、逐步加入组件和移除组件后验证入口发现。构建探针核对组件清单和哈希，离屏检查帮助媒体、Teaching 导出、Logic 编译、401 拍闭环仿真、Recordings 回放及 Designer 的嵌入编辑能力。输出为 `dist/windows/VVPulse` 和 `dist/windows/components`。已有输出时构建脚本会退出，请保留上一次结果或使用干净的工作区。第二条命令把文件编译为 `dist/windows/installer` 中的安装程序，不会启动安装。

最后一条命令从同一次构建的组件目录生成 `dist/windows/offline/*.vvpplugin`，在 `dist/windows/SHA256SUMS.txt` 写入校验值。不要在生成安装程序和离线组件包之间更改组件文件。

在 GitHub 的 Actions 页选择 **Windows preview installer**，点击 **Run workflow**，选择要构建的分支并运行。任务在 Windows 托管环境检查 ISCC，缺少编译器会明确失败。工作流只在该临时环境中静默验证默认安装、选装全部插件、模拟 dev1 至 RC1 旧元数据残留、缩减到仅教学插件及卸载，还会检查离线组件添加、移除和无关文件保留。成功后从该次运行的 Artifacts 下载构建产物。工作流不会自动创建 Release。

## 本机隔离安装检查

完成本地构建后，在仓库根目录运行 `python -B packaging/windows/check_install.py (Get-Command ISCC.exe).Source`。请只使用自己信任的构建目录和编译器。脚本会编译测试专用安装程序并实际运行安装与卸载。测试使用随机应用标识、临时安装目录，不创建开始菜单快捷方式和卸载注册表项。原安装程序及校验表保持不变。

覆盖仅工作台、全部组件、自定义缩减、旧版组件元数据模拟、离线包增装、取消、损坏包以及重装后无关文件保留。正式安装器的系统集成、真实旧版升级及干净机器测试仍需分别验证。

## 分发检查

RC2 自有代码和官方插件采用 MIT。dev2 等旧版沿用各自的许可，第三方库适用各自条款。安装目录中的 `licenses` 包含 GPLv3、LGPLv3 全文、Python 许可、PyInstaller 许可和引导程序例外。请查阅同目录下的 `THIRD-PARTY-NOTICES.md` 和 `components.txt`，了解 Qt、PySide6 与 Shiboken6 对应版本的源码获取和库文件替换方法。源码仓库中也可查阅[第三方声明](../THIRD-PARTY-NOTICES.md)。

正式分发前应核对 Python、PySide6、Qt、Shiboken、PyInstaller 引导程序及其例外、Inno Setup 和其他随包二进制依赖的许可与再分发条件。按采用的授权补齐对应版本的许可证文本、第三方声明、完整对应源码及必要的构建和重新链接说明。应先在干净的 Windows 账户验证安装、增减组件、升级与卸载，并完成签名检查。
