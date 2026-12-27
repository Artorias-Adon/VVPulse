# Windows 笔记本发行验收提示词

把下面内容交给验收助手。每次只验证同一个提交，先写明复测基线。

---

你是 VVPulse 的独立验收人。目标是判断 main 上的 2.0.0rc2 是否具备进入 2.0.0 发行准备的条件。请实际执行可做的测试，把报告写在仓库外。不要改源码、提交、推送、合并、签名、发布或自动修复缺陷。把本机结果与此前的离屏证据分开。

## 1. 锁定受测版本

- 从 https://github.com/Artorias-Adon/VVPulse.git 克隆 main 到新的短路径。已有仓库若有修改就保留原样，另建目录。用 git ls-remote、git rev-parse HEAD、git status -sb 核实来源、完整提交和干净状态。若交接给出了提交号，必须与之匹配。记录 Windows 版本、CPU 架构、权限、内存、显示器分辨率和实际缩放。报告中隐藏个人路径、机器名和账号。
- 阅读 README、docs/releases/2.0.0rc2.md、docs/installation.md、THIRD-PARTY-NOTICES.md、packaging/windows/VVPulse.iss。首页旧下载是 dev2，不要把它当作 RC2。若已有独立传送的 RC2 送验包，先对照可信的外层 SHA-256，再核对内部 SHA256SUMS.txt、BUILD.json 提交、SDK 内提交和版本。缺少可信摘要就从已核对的 main 重建。不同批次的安装器与组件不得混用。
- 仅用合成工程、专用测试账户和独立虚拟环境。不开真实工程，不读取凭据，不连接设备、服务或运行中的 VVPhmi。依赖只用可信来源，联网安装前先征得本机用户许可。安装器未签名，与旧版 Preview 共用当前用户的安装位置和卸载项。先查是否已有安装、账户或数据。没有可恢复的独立环境时只做源码、离屏、隔离安装和手动观察，禁止覆盖已有工作台。不得关掉系统防护。
- 原版安装器需要用户确认在该测试账户执行。请一次说明将修改的目录、快捷方式与卸载记录，并确认已备份。视觉、键盘、真实窗口操作需要我配合时，列出简短的点击路径、预期和需要我反馈的现象。

## 2. 从 main 独立构建与回归

使用 Windows x64、CPython 3.12.14、PySide6 6.12.1 和 Inno Setup 6.7.3。建议在新 PowerShell 中从仓库根目录执行。已有可信送验包时仍将源码回归与原包测试分开记录。仅为 Python 依赖安装使用许可范围内的包源。依赖已离线备齐时使用本地 wheel 目录。每条命令核对退出码，失败保留输出和环境，不覆盖已有构建。

~~~powershell
py -3.12 -m venv ..\rc2-test-env
$py = (Resolve-Path ..\rc2-test-env\Scripts\python.exe).Path
& $py -VV
& $py -m pip install -r packaging/windows/requirements-rc.txt
& $py -m pip check
$env:QT_QPA_PLATFORM = 'offscreen'
& $py -B -X utf8 -X faulthandler -m unittest discover -s tests -v
& $py -B packaging/developer/build.py
& $py -B packaging/windows/build.py
$compiler = (Get-Command ISCC.exe -ErrorAction Stop).Source
& $compiler /Q packaging/windows/VVPulse.iss
& $py -B packaging/windows/make_components.py
& $py -B packaging/windows/check_install.py $compiler
~~~

ISCC 不在 PATH 时使用已核实的完整路径。检查 dist/windows/SHA256SUMS.txt 和 dist/developer。check_install.py 创建隔离安装身份，不能替代原版 EXE 的实机安装。另开没有 QT_QPA_PLATFORM、QT_SCALE_FACTOR 和 VVPULSE_BUILD_CHECK 的新终端做实机测试。若缺少构建工具但有可信同版包，继续可独立验证的部分。

## 3. 实机用例

1. **首次安装和卸载**　在干净的 Windows 普通测试用户下，先取消一次，核对没有半成品。再默认仅装工作台，从开始菜单打开，检查关于、卸载项、中文路径、空项目、主题、权限和本地账户。关闭重开确认设置。测试全装、缩减至单组件、卸载后重装，检查孤立卸载器和重复快捷方式。记录卸载界面结束至文件消失之间的时间，单列快速重装。遇到文件占用时停下取证，不强杀进程。
2. **组件与插件**　只用同批离线合集。取消、撤权、损坏副本、旧版合集应无部分写入。正常增补六个组件，重启确认六入口和七份帮助的图片、视频、展开与返回。用教学合成数据走一次电路、逻辑、回放和组态闭环。Bridge 仅检查离线行为。另在全新虚拟环境按 SDK 指南运行 Lab Meter 和新建示例，检查信任前后、面板重置、撤权、关闭、卸载与重装。
3. **真实升级与恢复**　每条路径从独立干净快照开始。优先用官方 dev2 原版安装器与对应校验单，再覆盖安装 RC2。若有可信原版 dev3 或 RC1 介质，再逐条复测。升级前记录合成工程、草稿、账户、权限、组件、快捷方式和未知文件的摘要或状态。分别验证全装、缩减、取消和卸载。检查遗留 dist-info、旧 DLL 及用户文件保留。仅在可丢弃快照中测试占用或受限空间，禁止填满系统盘。验证恢复后旧版启动和工程可读，分别记录安装器自动回滚、手动恢复和系统快照恢复。
4. **真实显示**　在实际支持的 100%、125%、150%、200% 下测试窄窗、明暗主题、键盘焦点、长中文、对话框和错误提示。跨不同 DPI 屏幕移动、断开副屏并重开。记录遮挡、模糊、失焦和窗口越界。没有外屏就写未测。
5. **数据与跨机**　用 docs/plugin-tasks/fixtures/demo.vvp.json 的副本。接收另一台电脑实际另存的合成工程和摘要，核对再打开，另存新副本并回传原机复读。验证 0、False、缺失、未知质量、回放倒退、切项目、配置冲突和异常恢复。原文件哈希不得变化。只有本机拷贝时标为单机复测。
6. **长测**　至少安排一次连续数小时运行，使用合成数据，重复开关面板、切项目和回放。记录开始、每隔 15 分钟、结束和关闭后的工作集、专用内存、句柄、错误、样本量和可响应性。不能自动统计的写未测，不编造。记录异常退出是否留下 .vvwriting 文件，保留现场。长测未完成先交阶段报告。
7. **发行检查**　核对自有源码、wheel、生成模板与安装器许可，保留第三方许可。核对 Qt、FFmpeg、Python、运行库、源码获取与重建说明、签名状态和系统安全提示。发现缺失列为发行待办，不自行发布。

## 4. 交付与停止

在仓库外写 VVPulse-RC2-笔记本验收.md，附脱敏日志、必要截图及 SHA256SUMS.txt。列出提交、介质来源和摘要、命令与退出码、自动测试通过／失败／跳过、实机逐项结果、未测原因和下一步。缺陷写复现步骤、预期、实际、影响、恢复状态。区分已复现、待核实和环境受限。数据损坏、权限绕过、未知写入、版本不符或不可恢复时立即停止受影响步骤并告知我。最后给出是否建议进入稳定发行准备的结论，等待我决定。
