# VVPulse Windows 开发预览版 · 第三方声明

从 2.0.0rc2 起，VVPulse 自有源码、六个官方插件及模板采用 MIT，见仓库 LICENSE 与安装目录 licenses/VVPulse.txt。历史发行包保留原许可。MIT 不覆盖第三方库或整个组合发行物。上游代码及二进制文件的版权属于各自权利人。安装目录下的 `licenses/components.txt` 记录构建环境中使用的版本、Qt 系列源码标签链接和实际打包的 DLL、Python 扩展文件相对路径。版本清单与下列说明应一并阅读。

## Qt、PySide6 和 Shiboken6

本程序使用 The Qt Company Ltd. 及贡献者开发的 Qt 6、Qt for Python 的 PySide6 绑定及 Shiboken6 运行库，按开源许可分发。对于可按 LGPLv3 使用的核心库和绑定，采用 LGPL-3.0-only。Qt 模块有不同的许可条款。若清单包含 `Qt6VirtualKeyboard.dll` 或对应的虚拟键盘插件，按 [Qt Virtual Keyboard 的 GPLv3 条款](https://doc.qt.io/qt-6/qtvirtualkeyboard-index.html#licenses-and-attributions) 处理。项目不会因 wheel 附带商业许可说明而向用户授予商业授权。

- 源码仓库的 `LICENSES/GPL-3.0.txt` 与 `LICENSES/LGPL-3.0-only.txt` 分别是 GPLv3 和 LGPLv3 全文。安装目录中的对应文件为 `licenses/GPL-3.0.txt` 和 `licenses/LGPL-3.0-only.txt`。LGPLv3 的附加条款与 GPLv3 一起阅读。LGPLv3 原文取自 CMake 4.4 发行包随附的 `Licenses/LGPLv3.txt`，可对照 [SPDX 许可文本](https://spdx.org/licenses/LGPL-3.0-only.html)。
- 上游资料包括 [Qt 许可与模块例外](https://doc.qt.io/qt-6/licensing.html)、[Qt for Python 第三方声明](https://doc.qt.io/qtforpython-6/licenses.html) 与 [Qt 对开源分发的说明](https://www.qt.io/development/open-source-lgpl-obligations)。Qt 及其插件所含第三方代码可能另有许可和声明。

### 获取对应版本的上游源码

1. 在 `components.txt` 中分别找到 Qt、PySide6-Essentials 和 shiboken6 的版本。打开条目下的源码链接，按相应的 `v版本号` 标签获取该次构建所用版本的上游源码。
2. Qt 源码可从 [Qt 官方归档](https://download.qt.io/archive/qt/) 按「主版本.次版本 → 完整版本 → single」下载完整源码包，或从 [Qt 超级仓库](https://code.qt.io/cgit/qt/qt5.git/) 检出对应标签和其记录的子模块。该仓库的历史名称为 qt5，也包含 Qt 6。
3. PySide6 与 Shiboken6 的源码均在 [Qt for Python 仓库](https://code.qt.io/cgit/pyside/pyside-setup.git/)，分别查看 `sources/pyside6` 与 `sources/shiboken6`。构建脚本直接收集已安装的共享库，未修改这些库的源代码。
4. VVPulse 源码与构建脚本可从 [项目仓库](https://github.com/Artorias-Adon/VVPulse) 取得，选用与构建任务提交号一致的版本。开源分发者仍需为实际交付的二进制文件提供完整对应源码、相关补丁和必要构建材料。上面的上游索引用于定位版本。

### 替换共享库与重新构建

本版使用 PyInstaller 目录模式。关闭程序，备份安装目录，在工作副本内按 `components.txt` 的相对路径替换共享库。Qt DLL、PySide6 扩展和 Qt 插件通常位于 `_internal/PySide6`，Shiboken6 位于 `_internal/shiboken6`。保留文件名和子目录，使用相同平台、架构和接口兼容的库，必要时同时更换对应依赖。启动副本中的 `VVPulse.exe`，验证窗口、连接图及插件加载。若需改动归档中的 Python 代码，可在独立环境安装修改后的依赖，依照 `installation.md` 从源码重建目录版。

用户可按适用许可修改、替换相关库，并为调试这些修改进行逆向工程。离线组件校验针对可选插件包。安装程序再次运行时可能覆盖本地改动，建议保留修改后的副本和构建记录。

## Qt PDF 和 Windows 运行库

RC2 构建时，Qt 图像格式插件 qpdf.dll 可能带入 Qt6Pdf.dll。构建脚本比对后者与安装的 PySide6-Pdf 文件，实际版本见 components.txt。PySide6-Pdf 的包版本含独立修订号，不直接当作 Qt 主仓库标签。发行复核需包含 [Qt PDF](https://doc.qt.io/qt-6/qtpdf-index.html) 和 [Qt WebEngine 第三方代码](https://doc.qt.io/qt-6/qtwebengine-licensing.html) 的对应源码、构建配置、许可证和归属。Python 解释器附带的 OpenSSL、libffi 和运行时库需分别对照来源版本及许可。此说明不代替上游许可文件。

Windows 构建仅给冻结进程提供解释器与系统路径。若检测到额外的应用本地 UCRT 文件，构建将停止以待核对。不要从其他工具的目录手动补 DLL，不自动删除旧安装目录中的未知文件。

## 帮助视频与 FFmpeg

帮助中心通过 Qt Multimedia 播放本地视频。Windows 预览包包含 PySide6 提供的 Qt 多媒体插件及 FFmpeg 项目贡献者开发的共享库。构建时从实际使用的 `avutil` 读取 FFmpeg 版本和库报告的许可，写入 `licenses/components.txt`。该文件还列出随包的媒体后端及音视频 DLL。请核对实际构建的文件清单和许可，不同 Qt 发行包的配置可能有差别。

可对照 [Qt Multimedia 的许可与归属说明](https://doc.qt.io/qt-6/qtmultimedia-index.html#licenses-and-attributions)、[FFmpeg 许可说明](https://ffmpeg.org/legal.html)和[FFmpeg 源码归档](https://ffmpeg.org/releases/)。若随包库报告 LGPL 2.1 或更高版本，本预览包选用随附的 LGPLv3 条款。重新分发前仍需核对具体 Qt 构建使用的 FFmpeg 源码、补丁和配置，并按适用许可提供对应源码和构建资料。

## 其他运行时与构建工具

- **CPython** 由 Python Software Foundation 及贡献者提供。安装包的 `licenses/Python.txt` 保留当前解释器随附的许可说明。对应版本可从 [Python 源码发布页](https://www.python.org/downloads/source/) 获取。
- **PyInstaller** 引导程序随应用分发。其许可和引导程序例外保存在 `licenses/PyInstaller-COPYING.txt`。详见 [PyInstaller 官方说明](https://pyinstaller.org/en/stable/license.html)。
- 安装向导由 Inno Setup 生成。Windows 运行库、OpenSSL、图像与字体处理库以及其他依赖的具体内容可能随打包环境变化。发布者应逐项核对适用许可与归属，并补充必要声明。此清单未完成全面分发合规审查。
