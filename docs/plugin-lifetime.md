# Studio 插件会话失效契约 · Astra R1 送审稿

## R1 修订边界

工作台关闭、工程代次和快照发布次序分别判断。工作台接受关闭或发生析构时先关闭会话入口，所有调用和受管面板的 active 都为假，随后才能执行失效回调。直接销毁宿主容器也终止对应面板的订阅。正常取消关闭不换代。工程切换、关闭工程或重新打开文档产生新文档代次。相同工程的快照 reset 保留文档代次和面板实例，不延长任何已经结束的许可。

宿主为每次快照发布分配内部修订标记。在调用任何订阅者前，先把数据暂存到本批的全部有效订阅。重入发布会替代旧批次尚未执行的分发。同键只送最新值，其他键的未交付变化须保留。reset 清除旧的待发值，随后在尚未交付的 reset 上合并新增量。合法回放倒退按新快照处理，不用采样时间判定发布先后。同一订阅的回调不递归执行。某个订阅者可能在重入前已收到中间值，宿主保证最终交付不倒序，不保证所有面板收到相同次数的通知。

面板 generation 标识会话，不能作为每个快照的任务号。回调应在进入嵌套事件循环前标记当前任务，重入后再检查会话、任务和窗口存活状态。插件仍需使 finished、失效和销毁路径共用幂等清理，先停止回调并清理数据再退订。若 finished 先退订，原有语义允许尚未执行的监听回调被撤销。不要直接销毁宿主管理的 Pane 或工作台。

适用于 RC2 38367cc3 的隔离宿主候选。审阅对象是兼容扩展，未发布。各插件只改自己的业务窗口与测试，不各自修改 Studio、SDK、权限表、构建清单。插件在同一进程内运行，本机制不提供安全隔离或内存擦除。

## 如何取得会话

| 入口 | 获取方法 | 失效范围 |
|---|---|---|
| 普通回放及其他 provider.open(parent) | 进入回调后立即从 Studio 取得 `parent.plugin_session()`，将返回对象显式传给自己的子窗口 | 本次调用及其子任务。提供方失权、工程更换、工作台关闭或调用结束后不得复用 |
| edit_project、edit_graph v1 | 使用 Studio 作为调用环境。在编辑器创建时捕获同一方法的返回值。若父控件为嵌套对话框，由接入层传入工作台取得的会话，不能把任意父控件假定为 Studio | 每次实际调用独立分配，同时绑定授权所用的调用方和提供方。已缓存能力句柄不能延长正在运行的编辑会话 |
| PanelSpec.create(parent, session) | 仍用原 session，支持扩展的宿主额外提供 generation 和 on_invalidated | 显式关闭面板、切工程、禁用、撤权、工作台退出。标签切换、临时隐藏、布局恢复和相同工程快照 reset 不等于关闭 |
| 后台计算 | 只接收输入副本、任务号和取消事件 | 禁止跨线程读会话、操作 UI。结果交回 UI 时再次验明当前任务 |

公开类型位于 `vvpulse.panel_api`。新增 `PluginSession`、`ManagedPanelSession`，保留原 PanelSession 协议、open 签名、编辑能力 v1 和无 UI 编译器。无需新增权限，不需要通过 v2 重复授权。该方案取代为每个插件各设 open_with_session 或专用撤权钩子的草案。旧宿主可能没有这一扩展。接入前检查方法是否可调用，必须实时撤销的增强功能在能力缺失时提示宿主版本不支持并停止。基础功能仍按原契约运行。不能从私有成员推断授权。

嵌套编辑器的 parent 可能是 Simulation 的子对话框。可按现有 request_capability 的查找方式，仅沿 Qt 公开 parentWidget() 链查找可调用的 plugin_session。在编辑回调入口立即调用一次并捕获该次编辑的会话。不可复用外层打开时保存的会话，不可扫描其他窗口。没有调用作用域或跨线程取得会话会抛 PluginError。

## 生命周期

- `active` 只读。失效后永远为假。即便 A→B→A 或禁用又立刻启用，也须另开新会话。等值的 set_runtime 快照刷新延续原会话，面板按 reset 清旧读数。真正打开新文档即使内容相同也换代。
- `generation` 是本次调用或面板实例的只读不透明标记。仅在 UI 线程以对象身份比较。不是工程 ID、权限凭据、样本时基或持久化键。同一窗口多次启动计算还须单独比较任务号。
- `on_invalidated(callback)` 注册无参数回调，返回幂等退订函数。仅可在有效期内订阅。每个未退订回调最多执行一次。UI 线程收紧权限、禁用、移除时在许可锁释放后通知。跨线程变更由 Qt 排回 UI 线程，读 active 时仍即时检查权限代次。外部账户变化按既有用户状态复核，启用账户的窗口另以 500 ms 定时检查，实际延迟受事件循环影响。
- 先失效再通知，内层调用先清理。清理回调不得阻塞、等待工作线程、发起新的工程操作或弹出确认。某个回调抛异常不阻碍其余清理。主动取消可按原规则保留上次合法结果，撤权必须清除。切换失败或用户取消关闭不应提前失效。
- Studio 复核普通入口返回、确认后的接收和编辑能力返回。现有以工作台为父级的模态 QDialog 在调用中被跟踪，失效时尝试 reject。文件选择器、消息框、非模态及无父窗口不靠此兜底。它不能代替插件取消工作线程、清空缓存和禁止再次启动。
- 面板的主题、数据订阅、配置修订与 reset 仍按原契约。下文的清屏回调只操作该窗口持有的 UI 和私有数据。会话失效后不得再调用 snapshot、save_config 等受控操作。

## 对齐示意

在每个窗口初始化时登记一次清理。所有结果回调在 UI 线程执行。不同任务使用独立停止事件，不在工作线程访问 grant。

~~~python
def bind(self, grant):
    self.grant = grant
    self.generation = grant.generation
    self.job = None
    self.unsubscribe = grant.on_invalidated(self.invalidate)

def invalidate(self):
    job, self.job = self.job, None
    if job is not None:
        job.stop.set()
    self.timer.stop()
    self.run_button.setEnabled(False)
    self.clear_inputs_views_and_reports()
    self.reject()

def deliver(self, job, result):
    if (self.job is not job or job.stop.is_set() or not self.grant.active
            or self.grant.generation is not self.generation):
        return
    self.render(result)
~~~

窗口正常完成时先取消任务、停止轮询、退订再释放控件。每次启动前复查有效性。若确认框或其他事件循环允许重入，返回后再查一次。宿主也会拒收过期返回值。直接销毁父对象时须保证清理函数不调用已销毁的 Qt 控件。

## 分线复验

| 负责人 | 必测路径 |
|---|---|
| Designer | 普通打开和工程编辑，已有报告、在途和已完成待轮询三态。撤权后清输入、画布、建议与定位，拒绝把旧草稿带回工作台 |
| Simulation | 嵌套分析窗取消、晚到结果及更换输入快照，确认主工程与 dirty 未变 |
| Recordings | 普通回放、B 对照和 R01 面板分开。清原文、波形及旧帧，A→B→A 不复活，单独测试重新授权 |
| Teaching | 普通参考对话框和面板分别覆盖任务替换、reset 和撤权。保留正常取消行为 |
| Logic | 普通编辑和 edit_graph 两条路径。禁用再启用、父窗销毁、已完成待显示的轨迹均不得回填。后台编译器不读 UI 会话 |
| Bridge / X01 | 离线合成输入。Bridge 读取许可变更、断流和宿主撤权分别处理，失去同基证明后重新确认。X01 保留受管面板语义，不新增私有时标字段 |

宿主回归在 `tests/test_host_lifetime.py`、`tests/test_capabilities.py`、`tests/test_workspace_panels.py`。各线另交实际窗口和异步任务证据，包含多窗互不影响、队列迟到、清理异常、确认中换图及退出。仅测回调返回值不能证明数据已清屏。
