# Windows 开发预览安装包

VVPulse 2.0.0.dev1 的 Windows x64 构建面向开发验证。安装包未签名，当前工作流只生成供检查的构建产物。请选择可信来源，运行前核对构建所对应的源码提交。

## 下载现有预览包

登录 GitHub，打开 [Windows preview installer](https://github.com/Artorias-Adon/VVPulse/actions/workflows/installer.yml)，选择带绿色对勾的成功运行，核对对应提交后展开 **Artifacts**，下载并解压 `VVPulse-Windows-preview-<提交 SHA>`。构建产物保留 7 天。手动构建需要仓库写入权限，下载现有产物无需触发构建。

## 安装、调整和移除

1. 运行 `VVPulse-2.0.0.dev1-win-x64-setup.exe`。默认安装到当前用户的本地程序目录，可更改到自己有写入权限的独立位置。无需管理员权限。不要使用共享写入目录。
2. 默认「仅安装工作台」，无需另外安装 Python。选「工作台和全部插件」可安装全部六项。「自定义安装」可分别勾选 Teaching、Simulation、Recordings、Logic、Designer 和 Bridge。要体验[设备组态](designer.md)和[同步降压实验](schematic.md)，建议选装 Designer、Teaching 和 Simulation。
3. 通过开始菜单启动 VVPulse。初次使用可从 Teaching 开始。需要从空白创建连接图时，请选装 Designer 并点「新建工程」。Bridge 只读取本机 VVPhmi 缓存，需要另外勾选会话许可。
4. 同次构建附有六个可选的 `.vvpplugin` 离线组件包和 `SHA256SUMS.txt`。核对来源和校验值后，在工程模式下点击「插件中心 → 添加离线插件…」。选择一个匹配的组件包，确认后重启。已有组件不会被覆盖。
5. 也可以关闭 VVPulse，重新运行同版本安装程序，保持原安装位置，通过自定义安装增减组件。请勾选全部需要保留的组件，包括后来离线添加的插件。请勿将个人文件放进安装目录。通过 Windows「已安装的应用」可以卸载。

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

首条命令为六个插件分别构建本地 wheel，将主程序冻结为独立目录，并在无组件、逐步加入组件和移除组件后验证入口发现。构建时另行核对临时目录内插件文件的哈希值，加载本地入口及预览模块，并离屏打开教学工作台。输出为 `dist/windows/VVPulse` 和 `dist/windows/components`。已有输出时构建脚本会退出，请先自行保留上一次结果或使用干净的工作区。第二条命令把文件编译为 `dist/windows/installer` 中的安装程序，不会启动安装。

最后一条命令从同一次构建的组件目录生成 `dist/windows/offline/*.vvpplugin`，在 `dist/windows/SHA256SUMS.txt` 写入校验值。不要在生成安装程序和离线组件包之间更改组件文件。

在 GitHub 的 Actions 页选择 **Windows preview installer**，点击 **Run workflow**，选择要构建的分支并运行。任务在 Windows 托管环境检查 ISCC，缺少编译器会明确失败。工作流仅在该临时环境中静默验证默认安装、选装全部插件、缩减到仅教学插件及卸载，还会检查离线组件的移除和无关文件保留。成功后从该次运行的 Artifacts 下载 `VVPulse-Windows-preview-<提交 SHA>`，保留期为 7 天。工作流不会创建 Release。

## 分发检查

项目与随附插件采用 GPL-3.0-or-later。安装目录中的 `licenses` 包含 GPLv3、LGPLv3 全文、Python 许可、PyInstaller 许可和引导程序例外。请查阅同目录下的 `THIRD-PARTY-NOTICES.md` 和 `components.txt`，了解 Qt、PySide6 与 Shiboken6 对应版本的源码获取和库文件替换方法。源码仓库中也可查阅[第三方声明](../THIRD-PARTY-NOTICES.md)。

正式分发前应核对 Python、PySide6、Qt、Shiboken、PyInstaller 引导程序及其例外、Inno Setup 和其他随包二进制依赖的许可与再分发条件。按采用的授权补齐对应版本的许可证文本、第三方声明、完整对应源码及必要的构建和重新链接说明。应先在干净的 Windows 账户验证安装、增减组件、升级与卸载，并完成签名检查。
