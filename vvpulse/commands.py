"""Search and keyboard bindings for the host's actual, permission-aware actions."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QKeySequenceEdit, QLabel, QLineEdit,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .workspace_theme import current_theme, surface

_ALIASES = {
    "project.new": "创建 新建 空白 create blank",
    "project.open": "载入 打开 文件 load file",
    "project.edit": "修改 设计 编辑 designer",
    "project.save": "保存 写入",
    "project.save_as": "另存 副本 copy",
    "project.close": "关闭",
    "project.manage": "工程 属性 管理 properties",
    "project.restore": "恢复 草稿 recover draft",
    "project.clear_recent": "清空 历史 最近 history",
    "view.zoom_in": "放大",
    "view.zoom_out": "缩小",
    "view.fit": "适应 全图 居中 center",
    "view.nodes": "元件 器件 节点 components",
    "view.signals": "通道 信号 channels",
    "view.search": "查找 设备 信号 find devices signals",
    "view.focus": "专注",
    "view.fullscreen": "全屏 full screen",
    "view.save_layout": "布局 保存",
    "view.layouts": "布局 管理",
    "view.reset_layout": "默认 恢复 布局 default",
    "view.recall": "找回 面板 windows panels",
    "studio.quit": "关闭 退出 exit",
    "studio.plugins": "插件 组件 安装 components install",
    "studio.access": "权限 会话 审计 permissions audit",
    "studio.accounts": "账号 用户 角色 口令 登录 users roles login",
    "studio.preferences": "设置 偏好 主题 外观 启动 键盘 快捷键 settings options shortcuts theme",
    "studio.commands": "命令 搜索 面板 palette search",
    "studio.help": "帮助 教程 指南 manual guide tutorial",
}
_GROUPS = {"studio": "工作台", "project": "工程", "view": "视图"}
_PORTABLE = QKeySequence.PortableText


def dialog_style(host=None):
    preferences = getattr(host, "preferences", None)
    theme = current_theme(preferences.theme if preferences else "system")
    compact = preferences is not None and preferences.density == "compact"
    return surface(theme, compact) + f"""
        QDialog, QTabWidget::pane {{ background: {theme.paper}; border: 0; }}
        QTabBar::tab {{ color: {theme.muted}; background: {theme.paper};
            border-bottom: 2px solid {theme.line}; padding: 9px 22px; }}
        QTabBar::tab:selected {{ color: {theme.accent}; border-color: {theme.accent}; }}
        QCheckBox {{ color: {theme.ink}; spacing: 8px; font-weight: 600; }}
        QTreeWidget {{ alternate-background-color: {theme.canvas}; }}
        QTreeWidget::item {{ padding: {4 if compact else 7}px 9px; }}
        QTreeWidget::item:hover {{ background: {theme.inset}; }}
        QTreeWidget::item:selected {{ color: {theme.accent}; background: {theme.selected}; }}
        QHeaderView::section {{ color: {theme.muted}; background: {theme.inset};
            border: 0; padding: 4px 9px; }}
        QLineEdit:disabled, QComboBox:disabled {{ color: {theme.muted}; }}
        QPushButton {{ border-color: {theme.edge}; }}
    """


def title(action):
    return action.text().replace("&", "").strip()


def _search(key, action):
    return " ".join((title(action), _GROUPS.get(key.partition(".")[0], ""),
                     key, key.replace(".", " ").replace("_", " "),
                     _ALIASES.get(key, ""), action.shortcut().toString(_PORTABLE))).casefold()


def _sequence(text):
    seq = QKeySequence.fromString(text, _PORTABLE)
    if seq.count() != 1 or not seq.toString(_PORTABLE) or seq[0].key() == Qt.Key_unknown:
        raise ValueError("请输入一组有效的快捷键。")
    key = seq[0].key()
    mods = seq[0].keyboardModifiers()
    if not (Qt.Key_F1 <= key <= Qt.Key_F35 or mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)):
        raise ValueError("请使用功能键，或同时按住 Ctrl、Alt 或 Meta。")
    if seq.toString(_PORTABLE) in {"Ctrl+C", "Ctrl+X", "Ctrl+V", "Ctrl+Z", "Ctrl+Y", "Ctrl+A"}:
        raise ValueError("此快捷键已保留给文本编辑。")
    return seq


class Keymap:
    def __init__(self, actions):
        self.actions = actions
        self.defaults = {}

    def register(self, overrides):
        for key, action in self.actions.items():
            if key not in self.defaults:
                self.defaults[key] = [seq.toString(_PORTABLE) for seq in action.shortcuts()]
        try:
            self.apply(overrides)
        except ValueError:
            # A prior build may have used different defaults. Never leave an
            # ambiguous or partially applied keymap after an upgrade.
            self.apply({})
            return {}
        return overrides

    def keys(self, key, overrides):
        if key not in overrides:
            return self.defaults[key]
        value = overrides[key]
        return [_sequence(value).toString(_PORTABLE)] if value else []

    def validate(self, overrides):
        claimed = {}
        for key in self.actions:
            for shortcut in self.keys(key, overrides):
                prior = claimed.setdefault(shortcut, key)
                if key != prior:
                    first, second = title(self.actions[prior]), title(self.actions[key])
                    raise ValueError(f"{shortcut} 同时分配给了「{first}」和「{second}」。请更改其中一项。")

    def apply(self, overrides):
        self.validate(overrides)
        for key, action in self.actions.items():
            action.setShortcuts([QKeySequence.fromString(item, _PORTABLE)
                                 for item in self.keys(key, overrides)])


def _tree(headers):
    tree = QTreeWidget()
    tree.setHeaderLabels(headers)
    tree.setRootIsDecorated(False)
    tree.setUniformRowHeights(True)
    tree.setAlternatingRowColors(True)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
    for column in range(1, len(headers)):
        tree.header().setSectionResizeMode(column, QHeaderView.ResizeToContents)
    return tree


class CommandDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.setWindowTitle("查找命令")
        self.setStyleSheet(dialog_style(host))
        self.resize(570, 430)
        self.chosen = None
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索命令、英文名称或快捷键")
        self.query.setClearButtonEnabled(True)
        self.query.installEventFilter(self)
        self.results = _tree(["命令", "位置", "快捷键"])
        self.results.setHeaderHidden(True)
        self.hint = QLabel()
        self.hint.setObjectName("hint")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 14)
        layout.addWidget(self.query)
        layout.addWidget(self.results)
        layout.addWidget(self.hint)
        self.query.textChanged.connect(self.refresh)
        self.query.returnPressed.connect(self.choose)
        self.results.itemActivated.connect(self.choose)
        self.refresh()
        self.query.setFocus()

    def refresh(self):
        tokens = self.query.text().casefold().split()
        self.results.clear()
        for key, action in self.parent().actions_by_id.items():
            if key == "studio.commands" or not action.isVisible() or not action.isEnabled():
                continue
            search = _search(key, action)
            if all(token in search for token in tokens):
                item = QTreeWidgetItem([title(action), _GROUPS.get(key.partition(".")[0], ""),
                                        action.shortcut().toString()])
                item.setData(0, Qt.UserRole, key)
                item.setIcon(0, action.icon())
                self.results.addTopLevelItem(item)
        count = self.results.topLevelItemCount()
        self.hint.setText(f"{count} 条可用命令    ↑ ↓ 选择    Enter 执行    Esc 关闭"
                          if count else "没有匹配的可用命令。请尝试其他关键词。")
        if count:
            self.results.setCurrentItem(self.results.topLevelItem(0))

    def eventFilter(self, watched, event):
        if watched is self.query and event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Up, Qt.Key_Down):
            count = self.results.topLevelItemCount()
            if count:
                row = self.results.indexOfTopLevelItem(self.results.currentItem())
                row = (row + (1 if event.key() == Qt.Key_Down else -1)) % count
                self.results.setCurrentItem(self.results.topLevelItem(row))
            return True
        return super().eventFilter(watched, event)

    def choose(self):
        item = self.results.currentItem()
        if item is not None:
            key = item.data(0, Qt.UserRole)
            action = self.parent().actions_by_id.get(key)
            if action and action.isVisible() and action.isEnabled():
                self.chosen = (key, action)
                self.accept()
                return
        self.refresh()


class KeyboardPage(QWidget):
    def __init__(self, keymap, overrides):
        super().__init__()
        self.keymap = keymap
        self.overrides = dict(overrides)
        self.query = QLineEdit()
        self.query.setPlaceholderText("查找命令")
        self.query.setClearButtonEnabled(True)
        self.rows = _tree(["命令", "快捷键", "默认值"])
        self.editor = QKeySequenceEdit()
        self.editor.setMaximumSequenceLength(1)
        self.editor.setAccessibleName("录入快捷键")
        self.clear = QPushButton("清除")
        self.restore = QPushButton("还原此项")
        reset = QPushButton("全部还原")
        for button in (self.clear, self.restore, reset):
            button.setAutoDefault(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.query)
        layout.addWidget(self.rows)
        layout.addWidget(QLabel("选中命令后，在下方按下新的组合键或功能键。"))
        controls = QHBoxLayout()
        controls.addWidget(self.editor, 1)
        controls.addWidget(self.clear)
        controls.addWidget(self.restore)
        controls.addWidget(reset)
        layout.addLayout(controls)
        self.notice = QLabel()
        self.notice.setObjectName("status")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        layout.addWidget(self.notice)
        for key, action in keymap.actions.items():
            item = QTreeWidgetItem([title(action), "", " / ".join(keymap.defaults[key]) or "—"])
            item.setData(0, Qt.UserRole, key)
            self.rows.addTopLevelItem(item)
        self.rows.currentItemChanged.connect(self.select)
        self.query.textChanged.connect(self.filter)
        self.editor.keySequenceChanged.connect(self.assign)
        self.clear.clicked.connect(lambda: self.assign(QKeySequence()))
        self.restore.clicked.connect(self.restore_one)
        reset.clicked.connect(self.reset)
        self.refresh()
        self.filter()

    def filter(self):
        tokens = self.query.text().casefold().split()
        first = None
        for row in range(self.rows.topLevelItemCount()):
            item = self.rows.topLevelItem(row)
            key = item.data(0, Qt.UserRole)
            search = _search(key, self.keymap.actions[key]) + " " + item.text(1).casefold()
            visible = all(token in search for token in tokens)
            item.setHidden(not visible)
            if visible and first is None:
                first = item
        self.rows.setCurrentItem(first)
        self.select()

    def select(self):
        item = self.rows.currentItem()
        for control in (self.editor, self.clear, self.restore):
            control.setEnabled(item is not None)
        text = ""
        if item is not None:
            key = item.data(0, Qt.UserRole)
            text = self.overrides.get(key, next(iter(self.keymap.defaults[key]), ""))
        self.editor.blockSignals(True)
        self.editor.setKeySequence(QKeySequence.fromString(text, _PORTABLE))
        self.editor.blockSignals(False)

    def assign(self, sequence):
        item = self.rows.currentItem()
        if item is not None:
            key = item.data(0, Qt.UserRole)
            self.overrides[key] = sequence.toString(_PORTABLE)
            self.refresh()

    def restore_one(self):
        item = self.rows.currentItem()
        if item is not None:
            self.overrides.pop(item.data(0, Qt.UserRole), None)
            self.refresh()

    def reset(self):
        self.overrides.clear()
        self.refresh()

    def refresh(self):
        for row in range(self.rows.topLevelItemCount()):
            item = self.rows.topLevelItem(row)
            key = item.data(0, Qt.UserRole)
            item.setText(1, self.overrides.get(key, " / ".join(self.keymap.defaults[key])) or "—")
        try:
            self.keymap.validate(self.overrides)
        except ValueError as exc:
            self.notice.setText(str(exc))
        else:
            self.notice.clear()
        self.select()
