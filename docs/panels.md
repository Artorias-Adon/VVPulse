# 在 Studio 中提供插件面板

[插件开发规范 v0.1](plugin-standard.md) · [开发包上手](plugin-development.md) · [任务库](plugin-tasks/README.md) · [贡献指南](../CONTRIBUTING.md)

用户先打开工程，再从插件中心选择「信任并打开面板」。普通「信任并打开」仍调用提供方的 `open(parent)`。可参考 [Recordings 入口](../plugins/recordings/vvpulse_recordings/__init__.py)与[信号观察控件](../plugins/recordings/vvpulse_recordings/preview.py)。

## 声明与首次渲染

提供方在 `panels` 中声明面板。键由名称和正整数版本组成。名称用 1 至 64 个 ASCII 字母、数字、点、下划线或连字符，首字符必须是字母或数字。最多声明 32 项。Studio 识别版本 1，忽略其他版本。没有兼容声明时，用户仍可通过普通入口运行插件。

下面的示例在已有提供方上添加一个读数统计面板。只有用户打开面板才导入 Qt 并创建控件。

```python
from vvpulse.panel_api import PanelSpec


def create_count(parent, session):
    from PySide6.QtWidgets import QLabel

    label = QLabel("", parent)
    seen = set()

    def render(changes, *, reset):
        if reset:
            seen.clear()
        seen.update(changes)
        label.setText(f"已采样 {len(seen)} 路")

    render(session.snapshot(), reset=True)
    session.subscribe(render, interval_ms=200)
    return label


provider.panels = {("count", 1): PanelSpec("采样统计", create_count, area="right")}
```

`PanelSpec` 接受不超过 48 个字符的可打印标题、创建函数和停靠区域。区域可选 `left`、`right`、`top`、`bottom`，默认靠右。工厂需同步返回直接以指定容器为父对象的非顶层 QWidget。不要自行创建停靠窗口或在导入时访问设备。

## 数据、主题与配置

| 接口 | 调用约定 |
| --- | --- |
| `session.project`、`session.mode` | 当前工程结构和数据来源模式。工程切换会结束授权 |
| `session.snapshot()` | 读取当前已采样信号的只读映射。缺失值应显示未采样 |
| `session.subscribe(callback, interval_ms=0)` | 返回取消函数。间隔为 0 至 60000 的整数毫秒。0 时立即发送变更，正值在窗口内按信号保留最新样本 |
| `session.theme`、`session.on_theme_changed(callback)` | 手动应用初始主题，之后接收主题变化。注册返回取消函数 |
| `session.can_edit`、`session.read_config()` | 先确认可编辑，再读取当前插件的修订标记和 JSON 对象。无配置时返回空对象。需要入口、版本、权限均匹配 |
| `session.save_config(revision, data)` | 只更新本插件配置，返回新标记。工程须另行保存。重新读取会替换旧标记，结构变更、保存后要重新读取。遇到冲突应让用户核对修改 |

普通批次只传变化的信号。收到 `reset=True` 时丢弃旧读数，包括当前帧中缺失的信号。重置立即发送，会清空计时器中等待合并的更新。这样即使回放时间倒退，面板也和工作台当前帧一致。

## 授权与关闭

只在工作台 UI 线程调用会话接口和取消函数。会话仍有效时 `session.active` 为真。重复打开相同面板会定位已有窗口。布局恢复不会自行加载提供方。用户关闭面板、切换工程、停用插件、会话失效或权限不再允许时，宿主关闭关联面板并取消订阅。插件自身创建的计时器和资源应跟随控件销毁。

提供方与 Studio 同进程运行，请只加载可信来源。创建失败时宿主撤销临时会话。数据或主题回调抛错时，宿主关闭该面板、记录警告并继续处理其他面板。配置冲突和权限变化可能抛出 `ProjectError` 或 `PluginError`，需要插件在自己的交互流程中处理。
