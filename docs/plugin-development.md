# VVPulse 插件开发预览包

[插件开发规范 v0.1](plugin-standard.md) · [登记与发布](plugin-registry.md) · [任务模板](plugin-task-template.md) · [验收模板](plugin-acceptance-template.md) · [面板契约](panels.md) · [任务库](plugin-tasks/README.md) · [贡献指南](../CONTRIBUTING.md)

适用版本为 2.0.0.dev3，推荐 Windows x64、标准版 Python 3.12 和 PowerShell。此版本的插件接口仍在试用，示例固定使用同版工作台。压缩包包含主程序 wheel、对应源码、可编辑的示例插件及测试，无需访问原仓库或安装六个官方插件。

## 第一次运行

先核对分享者提供的 ZIP 摘要，解压到普通用户可写的新目录。在包含 `start.py` 的目录打开 PowerShell。首次安装会联网从当前 Python 包源下载 PySide6 6.12.1、setuptools、wheel 及依赖，预留约 2 GB 磁盘空间。请只在信任开发包与包源后执行。命令中的 `python` 可换成 `py -3.12`。

```powershell
python --version
python start.py setup
python start.py test
python start.py run
```

1. `setup` 在当前目录创建独立的 `.venv`，安装本地工作台和 `example`。出现 `lab-meter` 及 `loaded: false` 说明入口可发现，尚未执行入口检查。安装 Python 包本身也可能执行构建代码。
2. `test` 会信任并执行随包示例。接口检查应列出 `meter`，兼容测试、tests 目录测试和 Qt 测试均应显示 OK。自测包括 Qt 面板创建、读数更新、回退重置和关闭。
3. `run` 启动 Studio。使用工程模式，按 Ctrl+Shift+E 打开插件中心，选中 Lab Meter，先点击「信任并打开」。工作台显示合成电源工程和 12.5 V。再次打开插件中心，点击「信任并打开面板」。右侧出现示例仪表。面板显示当前工程第一路信号，仅有结构时显示未采样。
4. 关闭工作台，把 `example/vvp_ext_lab_meter.py` 的 12.5 改为 13.0。重新执行 `python start.py run`，再普通打开一次示例，应看到新值。示例测试固定验证 12.5，试完请恢复原值，或在自己的项目中同步更新预期。

工作台会读取当前系统用户的 VVPulse 账户、设置与最近工程。建议用单独的测试用户和合成数据。Python 环境只隔离依赖，插件与宿主同进程，具有当前用户的系统权限。不要运行未知来源的安装包与插件。分享开发包使用原始 ZIP，插件按发布清单交付，不要分发已运行过的开发目录或虚拟环境。

## 开发你的第一个插件

在同一目录执行以下命令。模板会创建全新目录，已有目录不会被覆盖。ID 使用小写英文字母开头，后续用小写字母、数字、单连字符，总长不超过 48。避免官方 ID 和其他插件的同名别名。

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -I -m vvpulse plugin new my-meter
& $python -I -m pip install --no-index --no-deps --no-build-isolation -e .\my-meter
& $python -I -m vvpulse plugin list
& $python -I -m vvpulse plugin check my-meter
& $python -I -m vvpulse plugin check my-meter --trust
& $python -I .\my-meter\test_meter.py
& $python -I -m unittest discover -s .\my-meter\tests -v
python start.py run
```

- 编辑 `my-meter/vvp_ext_my_meter.py` 的 `Meter.open`、`create_meter` 和面板标题，同步维护 examples/sample.json、tests 和 test_meter.py。修改代码后重启 Studio。修改包名、版本、入口或依赖时重新安装。引入依赖先提交审查。
- `plugin list` 和默认 `check` 只读取可发现的入口信息。核对包名、版本、入口后再使用 `--trust`。它会执行导入、提供方构造及面板声明读取，检查函数参数，不会打开窗口或验证业务逻辑。命令失败时退出码非零。检查命令独立于界面账户权限。
- Windows 安装版仅接受同次构建的官方离线组件。自制插件请交给使用 **同版本 Python 开发包** 的用户，不要复制进安装版目录。工作台的只看模式不加载插件，离线分析模式仅允许指定官方组件。第三方插件使用工程模式。

## 接口约定

| 接口 | 最小约定 |
| --- | --- |
| 包注册 | `pyproject.toml` 中 `[project.entry-points."vvpulse.providers"]` 的键为插件 ID，值如 `vvp_ext_my_meter:provider`。提供方对象或无参类需有相同的 `id`、非空 `title`、字符串 `description` |
| 普通入口 | `open(parent)` 返回 `vvpulse.core.Runtime` 以请求切换工程，取消或仅显示工具窗口时返回 `None`。不要自行创建第二个 QApplication。模块导入时不弹窗、不访问设备 |
| 工程与样本 | `Project` 包含节点、连接和信号元组。用 `Runtime.apply` 提交 `Sample(signal, value, timestamp_ns, quality)`，值为有限数字或布尔，时标为非负整数纳秒，质量为非空文本。运行时只保存各路最新样本 |
| 面板声明 | 可省略 `panels`。需要时，使用 `{("meter", 1): PanelSpec("仪表", create_meter)}`。从 `vvpulse.sdk` 导入 PanelSpec。工厂接收 `parent, session`，同步返回直接以 parent 为父对象的非顶层 QWidget |
| 读取与订阅 | `session.project` 是当前工程，`snapshot()` 读取当前帧。`subscribe(callback, interval_ms=0)` 返回取消函数。正间隔按信号合并更新。回调签名为 `callback(changes, *, reset)`，重置时清空旧值，允许时间倒退 |
| 生命周期 | 在 UI 线程操作会话。用 `session.theme` 和 `on_theme_changed` 适配主题。关闭、换工程或撤权后会话失效，释放自己的定时器和资源。不要依赖宿主私有控件或跨插件内部对象 |
| 配置 | 先检查 `session.can_edit`。用 `revision, data = session.read_config()` 读取，再用 `session.save_config(revision, data)` 更新本插件的 JSON 配置。冲突时重新读并让用户核对，工程仍需另存。不要保存凭据 |

可查阅同包 `source/vvpulse/core.py`、`source/vvpulse/sdk.py` 和 `source/vvpulse/panel_api.py`。预览版不承诺私有接口兼容。开发包不包含官方业务插件。

## 打包和交付

```powershell
& $python -I -m pip wheel --no-cache-dir --no-index --no-deps --no-build-isolation .\my-meter -w .\out
Get-FileHash .\out\*.whl -Algorithm SHA256
```

完整交付按登记与发布清单准备。先核对开发包外部摘要和 BUILD.json。独立验收在新目录用 `python start.py setup`，再用该目录的 `.venv` 卸载随包示例 `python -I -m pip uninstall -y vvp-ext-lab-meter`（此处 python 指 .venv 内的解释器）。以 plugin list 确认没有其他插件。静态检查并信任目标包后在开发包根目录安装。以下文件名适用于未改版本号的模板。

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -I -m pip install --no-index --no-deps .\vvp_ext_my_meter-0.1.0-py3-none-any.whl
& $python -I -m vvpulse plugin check my-meter
python start.py run
```

移除用 `& $python -I -m pip uninstall vvp-ext-my-meter`，然后重启。若入口消失，检查当前 Python、安装包名、权限、停用状态和重复 ID。大小写及连续的点、下划线、连字符按同一类 ID 判断冲突，冲突时全部停用。若只有普通入口，请先打开一份工程再尝试面板。移动开发目录后请重新解压建环境，单独迁移自己的插件源码。

## 许可与构建

工作台和随包示例按 GPL-3.0-or-later 提供。许可与第三方说明在 `source/LICENSE`、`source/LICENSES`、`source/THIRD-PARTY-NOTICES.md`。Qt 依赖由接收者在本机安装。再分发前请核对相应源码与许可义务。在已完成 setup 的开发包根目录运行 `& $python -I -m pip wheel --no-cache-dir --no-index --no-deps --no-build-isolation .\source -w .\out` 可从附带源码重新构建工作台 wheel。
