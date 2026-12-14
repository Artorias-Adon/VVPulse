# 为插件提供本地帮助

工作台先显示自己的帮助，再读取本次会话允许的插件说明。帮助页只读包内的文字、图片和视频。打开帮助不会调用插件的 `open()`，也不会为了找文档导入插件模块。发布前先在独立环境检查自己的 wheel。

当插件通过[已授权的编辑功能](architecture.md#插件之间怎样协作)打开另一个插件的窗口时，F1 会跟随当前编辑器。请把嵌套对话框的父窗口设为调用方提供的窗口。退出后 F1 恢复为上层说明。文件选择框、消息框和窗口已占用的快捷键保留原行为。

## 文件放在哪里

假设入口名为 `scope_notes`，入口对象位于 `scope_notes.panel:provider`。在顶层 Python 包 `scope_notes` 中新建 `help/index.json`。图片和视频放在同一层。保持插件本身符合 [Provider 接口](architecture.md)，帮助目录无需添加 Python 文件。

采用 setuptools 时，把以下段落合并到插件的 `pyproject.toml`。已声明过入口的包只需补充包数据。

```toml
[project.entry-points."vvpulse.providers"]
scope_notes = "scope_notes.panel:provider"

[tool.setuptools.package-data]
scope_notes = ["help/index.json"]
```

发布图文和视频时，将对应的文件名逐个列入包数据，如 `["help/index.json", "help/overview.png", "help/intro.mp4"]`。建议在已有的 `[tool.setuptools]` 中设置 `include-package-data = false`，并检查最终 wheel 清单，避免误带工作截图、录制数据或未使用的文件。

## 最小可用索引

保存为 UTF-8 JSON。将示例中的 `id` 改成你的完整入口名，保留大小写。插件不能使用帮助中心保留的 `studio` 标识。

```json
{
  "schema": "vvpulse.help/1",
  "id": "scope_notes",
  "title": "波形笔记",
  "summary": "了解时间与读数单位。",
  "topics": [
    {
      "id": "start",
      "title": "核对单位",
      "keywords": ["时间", "电压"],
      "blocks": [
        {"kind": "p", "text": "先确认横轴时间单位和纵轴电压单位。"},
        {"kind": "step", "text": "找到横轴刻度，区分秒和毫秒。"},
        {"kind": "note", "text": "单位不同的数值需先换算再比较。"}
      ]
    }
  ]
}
```

每个正文块都需要 `kind` 和 `text`。如需加入媒体，在 `blocks` 数组中追加下面的对象，并把文件一并打包。图片可放大，视频需点击播放。

```json
[
  {"kind": "image", "text": "横轴的秒刻度", "file": "overview.png"},
  {"kind": "video", "text": "核对时标", "file": "intro.mp4"}
]
```

## 校验与降级

- 单份索引最多 256 KiB。字段须与示例一致，不接受重复键、未知字段或其他格式版本。每份说明 1 至 64 个主题，每主题 0 至 32 个关键词、1 至 64 个内容块。
- 标题最多 128 字符，摘要 512 字符，每个关键词 64 字符，正文或图注 4096 字符。使用非空、可打印的纯文本，正文可用 `\n` 换行。不要写 HTML、网址、脚本或控制字符。中文和其他语言可直接使用。
- 入口 ID 和主题 ID 最长 96 字符，以 ASCII 字母或数字开头，其后允许 ASCII 字母、数字、点、下划线和短横线。主题 ID 在同一本说明中须唯一。插件入口冲突由 SDK 处理。
- 媒体仅限同目录普通文件。主文件名最长 80 字符，以小写英文字母或数字开头，其余可用小写字母、数字、短横线和下划线。后缀限定为 `.png`、`.mp4` 或 `.webm`。不可用绝对路径、子目录、跨目录引用、链接、设备名或 URL。
- 单个媒体最多 4 MiB，每本帮助引用的媒体合计最多 8 MiB。PNG 单边不超过 4096 像素，总计不超过 1200 万像素。使用真的 PNG、MP4 或 WebM 文件，加载器会校验文件头。建议提供简短的静音或带字幕演示，并在正文保留关键步骤。
- 索引缺失、路径不合规、链接、未知格式或大小超限时，该本说明会提示不可用，其他组件的说明不受影响。若名称和格式符合约定，单个媒体缺失、不可读或文件头损坏时，运行时保留图注和其余内容。通过文件头检查后仍无法解码的媒体，查看器会在对应位置提示。
- 源码版遇到媒体缺失时可继续阅读。打包时 `read_guide` 默认严格检查每个文件。Windows 安装版还会在加载可选插件前核对完整文件清单和哈希，组件文件缺失或被改写会停用插件，不能靠帮助降级绕过校验。
- 请使用普通安装的解包 wheel。加载器通过入口所属分发包定位顶层包，不扫描当前工作目录。可编辑安装、压缩包内导入或手动注入的第三方实例可能没有可定位的说明。

## 离线自测

在已经安装 VVPulse 的测试虚拟环境中，使用自己构建并核验过的 wheel。把命令中的文件名和入口名换成实际值。第二条命令不需要启动图形界面。

```sh
python -m pip install --no-index --no-deps ./dist/scope_notes-1.0-py3-none-any.whl
python -I -c "from vvpulse.sdk import discover; from vvpulse.help_catalog import load_catalog; guides = {g.id:g for g in load_catalog(discover())}; g = guides['scope_notes']; assert g.available and all(b.path for t in g.topics for b in t.blocks if b.kind in ('image','video')); print(g.title, len(g.topics))"
python -m vvpulse
```

在工程模式打开帮助中心，按关键词查找主题，逐项验证图片、播放和暂停。若参与嵌套编辑，分别检查进入编辑器、取消、异常退出后三种情况下 F1 的目标。帮助校验只约束显示内容。插件代码仍随宿主以当前用户权限执行，安装前必须核对来源。

[Windows 安装版](installation.md) 只接受本次构建清单中的离线组件，整个插件压缩后不超过 4 MiB、展开后不超过 8 MiB，包含代码与元数据。第三方开发使用源码版验证。要把新组件纳入安装版，需更新发布白名单并重新构建和验收。
