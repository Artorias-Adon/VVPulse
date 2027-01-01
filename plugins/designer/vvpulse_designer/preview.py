"""Visual authoring on a private project copy. No I/O except explicit local file actions."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractEventDispatcher, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSizePolicy,
    QTabWidget, QVBoxLayout, QWidget,
)

from vvpulse.core import Link, Node, Project, ProjectError, Signal

from .canvas import Canvas
from .model import Design, destination


STYLE = """
QDialog#editor, QDialog#form, QWidget#panel {background: white;}
QFrame#header {background: #142e49;}
QFrame#rail {border-left: 1px solid #d3e0eb; background: white;}
QLabel {font-size: 13px; color: #294762; background: transparent;}
QLabel#title {font-size: 17px; color: #ffffff; font-weight: 600;}
QLabel#sub {font-size: 13px; color: #aac8df;}
QLabel#heading {font-size: 15px; font-weight: 600;}
QLabel#status {color: #496781;}
QLabel#error {color: #a13c15;}
QPushButton {
    background: #ffffff; color: #244662; border: 1px solid #cad9e4;
    border-radius: 5px; padding: 5px 10px; min-height: 19px; font-size: 13px;
}
QPushButton:focus, QPushButton:hover {background: #eff7fb; border-color: #648faa;}
QPushButton#dark {color: white; background: #22425f; border-color: #476582;}
QPushButton#dark:hover {background: #315677;}
QPushButton#action {background: #007f76; color: white; border-color: #007f76;}
QPushButton#action:hover {background: #006c62;}
QPushButton#delete:enabled {color: #a54835;}
QWidget#drawingTools QPushButton { padding: 5px 6px; }
QPushButton:disabled {color: #91a6b6; background: #eff4f7; border-color: #e6edf3;}
QComboBox, QLineEdit, QListWidget {
    font-size: 14px; background: white; color: #183650; border: 1px solid #ccd9e4;
    padding: 6px; border-radius: 5px; selection-background-color: #d7f3ee;
    selection-color: #00675f;
}
QComboBox QAbstractItemView {background: white; color: #183650;}
QListWidget::item {padding: 7px 3px; border-bottom: 1px solid #e6eef4;}
QTabWidget::pane {border: none;}
QTabBar::tab {font-size: 14px; color: #446782; padding: 8px 16px; background: white;}
QTabBar::tab:selected {color: #00796f; font-weight: 600; border-bottom: 2px solid #008d81;}
"""


def _text(value, style=""):
    result = QLabel()
    result.setTextFormat(Qt.PlainText)
    result.setObjectName(style)
    result.setText(value)
    return result


def _button(text, callback, style="", key=None):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setObjectName(style)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(lambda: callback())
    if key:
        shortcut = QKeySequence(key)
        button.setShortcut(shortcut)
        button.setToolTip(shortcut.toString(QKeySequence.NativeText))
    return button


def _row(widget=None, margin=0):
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(margin, 0, margin, 0)
    layout.setSpacing(7)
    return layout


def _message(parent, title, body, options=None):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.PlainText)
    box.setText(body)
    if not options:
        box.setIcon(QMessageBox.Warning)
        box.exec()
        return
    buttons = [box.addButton(text, QMessageBox.ActionRole) for text in options]
    cancel = box.addButton("取消", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    for button, value in zip(buttons, options):
        if box.clickedButton() == button:
            return value
    return None


def _populate(combo, nodes, key):
    combo.blockSignals(True)
    combo.clear()
    for node in nodes:
        combo.addItem(f"{node.name}   ·   {node.id}", node.id)
        if node.id == key:
            combo.setCurrentIndex(combo.count() - 1)
    combo.blockSignals(False)


class _Form(QDialog):
    def __init__(self, parent, title, fields, commit):
        super().__init__(parent)
        self.setObjectName("form")
        self.setWindowTitle(title)
        self.setMinimumWidth(375)
        self.commit = commit
        self.fields = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)
        layout.addWidget(_text(title, "heading"))
        form = QFormLayout()
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for key, name, value in fields:
            if key == "kind":
                field = QComboBox()
                field.setEditable(True)
                field.addItems(["device", "交流", "直流", "变换器", "电网", "采集"])
                field.setEditText(value)
                field.setToolTip("可选常用设备类型，也可填写自定义类型")
            elif isinstance(value, tuple):
                field = QComboBox()
                field.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                _populate(field, *value)
            else:
                field = QLineEdit(value)
                field.setClearButtonEnabled(True)
            field.setObjectName(key)
            field.setAccessibleName(name)
            self.fields[key] = field
            form.addRow(_text(name), field)
        layout.addLayout(form)
        self.error = _text("", "error")
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        actions = _row()
        actions.addStretch()
        actions.addWidget(_button("取消", self.reject))
        ok = _button("确定", self.accept, "action")
        ok.setDefault(True)
        actions.addWidget(ok)
        layout.addLayout(actions)
        first = next(iter(self.fields.values()))
        first.setFocus()
        if isinstance(first, QLineEdit):
            first.selectAll()

    def accept(self):
        values = {key: field.currentText() if key == "kind" else
                  field.currentData() if isinstance(field, QComboBox) else field.text()
                  for key, field in self.fields.items()}
        try:
            self.commit(**values)
        except ProjectError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        super().accept()


_STANDALONE = object()
_NO_SESSION = "当前宿主不支持会话失效通知，设计检查不可用。"


class Editor(QDialog):
    def __init__(self, parent=None, project=None, *, embedded=False, session=_STANDALONE):
        super().__init__(parent)
        # Both host callbacks pass an explicit grant (None for legacy Studio).
        # Only a directly constructed local editor has no host to invalidate it.
        self._checks_supported = session is not None
        if session is _STANDALONE:
            session = None
        self.disposed = False
        self.destroyed.connect(lambda: setattr(self, "disposed", True))
        self._session = session
        self._generation = session.generation if session is not None else None
        self._invalid = False
        self._unsubscribe = None
        self.embedded = embedded
        self.applied = False
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        self.setObjectName("editor")
        self.setWindowTitle("VVPulse · 工程设计器")
        self.setStyleSheet(STYLE)
        self.setMinimumSize(750, 460)
        self.resize(min(1160, max(750, self.screen().availableGeometry().width() - 60)),
                    min(720, max(460, self.screen().availableGeometry().height() - 85)))
        self.current_copy = project
        self.key = None
        self.design = Design(project)
        self.check_origin = self.design.project
        self.checks = None
        self.copy_title = "实验副本" if embedded else "工作台副本"
        self.origin = self.copy_title if project else "空白工程"
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._header())
        body = _row()
        body.setSpacing(0)
        left = QVBoxLayout()
        left.setSpacing(0)
        self.canvas = Canvas()
        self.canvas.selected.connect(self.select)
        self.canvas.moved.connect(self._move)
        self.canvas.add_at.connect(self.add_node)
        self.canvas.edit_device.connect(self.edit_node)
        self.canvas.edit_wire.connect(self.edit_link)
        left.addWidget(self._tools())
        left.addWidget(self.canvas, 1)
        hint = _text("拖动设备调整位置   ·   双击空白处添加设备   ·   双击设备或连线编辑", "status")
        hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        hint.setToolTip(hint.text())
        hint.setContentsMargins(13, 9, 5, 9)
        left.addWidget(hint)
        body.addLayout(left, 1)
        body.addWidget(self._rail())
        outer.addLayout(body, 1)
        outer.addWidget(self._footer())
        self.refresh(fit=True)
        if session is not None:
            self._unsubscribe = session.on_invalidated(self._invalidate)
            self.destroyed.connect(self._unsubscribe)

    def session_valid(self):
        """UI thread only. Never resume an editor after a generation change."""
        if not self._invalid and self._session is not None:
            if not self._session.active or self._session.generation is not self._generation:
                self._invalidate()
        return not self._invalid

    def _invalidate(self):
        if self._invalid:
            return
        self._invalid = True
        self.applied = False
        self.setEnabled(False)
        self._discard_checks()
        # No discard/save prompts after revocation, including nested dialogs.
        for child in self.findChildren(QDialog):
            if child.isVisible():
                child.reject()
        self.key = self.current_copy = self.check_origin = None
        self.design = Design()
        self.origin = "会话已结束"
        self.status.setToolTip("")
        self.refresh()
        self.done(QDialog.Rejected)

    def _header(self):
        frame = QFrame()
        frame.setObjectName("header")
        frame.setFixedHeight(59)
        row = _row(frame, 15)
        self.title = _text("", "title")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.title, 1)
        row.addWidget(_button("重命名", self.rename, "dark", "F2"))
        row.addSpacing(10)
        row.addWidget(_button("新建", self.new, "dark", QKeySequence.New))
        row.addWidget(_button("打开副本", self.load, "dark", QKeySequence.Open))
        if self.current_copy:
            row.addWidget(_button(self.copy_title, self.from_current, "dark"))
        return frame

    def _tools(self):
        tools = QWidget()
        tools.setObjectName("drawingTools")
        tools.setFixedHeight(53)
        row = _row(tools, 8)
        row.setSpacing(5)
        row.addWidget(_button("＋ 设备", self.add_node, "action", "Ctrl+E"))
        self.connect_button = _button("连线", self.edit_link, key="Ctrl+L")
        row.addWidget(self.connect_button)
        self.layout_button = _button("自动布局", self.arrange)
        self.layout_button.setToolTip("按连接方向重新排列设备。可用撤销还原所有位置。")
        row.addWidget(self.layout_button)
        row.addStretch()
        self.undo_button = _button("撤销", self.undo, key=QKeySequence.Undo)
        self.redo_button = _button("重做", self.redo, key=QKeySequence.Redo)
        row.addWidget(self.undo_button)
        row.addWidget(self.redo_button)
        row.addStretch()
        row.addWidget(_button("−", lambda: self.canvas.zoom(1 / 1.2), key=QKeySequence.ZoomOut))
        percent = _text("100%", "status")
        percent.setFixedWidth(42)
        percent.setAlignment(Qt.AlignCenter)
        self.canvas.zoom_changed.connect(lambda value: percent.setText(f"{value}%"))
        row.addWidget(percent)
        row.addWidget(_button("＋", lambda: self.canvas.zoom(1.2), key=QKeySequence.ZoomIn))
        row.addWidget(_button("适应", self.canvas.fit, key="Ctrl+0"))
        return tools

    def _rail(self):
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(286)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(14, 16, 14, 12)
        layout.setSpacing(10)
        layout.addWidget(_text("当前设备", "heading"))
        self.devices = QComboBox()
        self.devices.setAccessibleName("当前设备")
        self.devices.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.devices.currentIndexChanged.connect(self._choose_device)
        layout.addWidget(self.devices)
        buttons = _row()
        self.edit_device = _button("编辑设备", lambda: self.edit_node(self.key))
        self.remove_device = _button("删除设备", self.remove_node, "delete")
        buttons.addWidget(self.edit_device)
        buttons.addWidget(self.remove_device)
        layout.addLayout(buttons)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.rows = []
        self.actions = []
        for tab, text in enumerate(("信号", "连线")):
            panel = QWidget()
            panel.setObjectName("panel")
            stack = QVBoxLayout(panel)
            stack.setContentsMargins(0, 7, 0, 0)
            items = QListWidget()
            items.setAccessibleName(f"设备{text}")
            items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            items.setTextElideMode(Qt.ElideRight)
            items.itemDoubleClicked.connect(lambda item, t=tab: self._edit_record(t))
            items.currentRowChanged.connect(self._update_actions)
            self.rows.append(items)
            stack.addWidget(items)
            buttons = _row()
            actions = [
                _button("＋ " + text, self.edit_signal if tab == 0 else self.edit_link),
                _button("编辑", lambda t=tab: self._edit_record(t)),
                _button("删除", lambda t=tab: self._remove_record(t), "delete"),
            ]
            for action in actions:
                buttons.addWidget(action)
            self.actions.append(actions)
            stack.addLayout(buttons)
            if tab == 0:
                self.primary = _button("设为主读数", self._set_primary)
                self.primary.setToolTip("将选中的信号排到这台设备的首位，显示在工作台卡片上")
                stack.addWidget(self.primary)
            self.tabs.addTab(panel, text)
        layout.addWidget(self.tabs, 1)
        return rail

    def _footer(self):
        footer = QWidget()
        footer.setFixedHeight(56)
        row = _row(footer, 14)
        self.status = _text("", "status")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.status, 1)
        self.check_button = _button("设计检查", self.show_checks, key="Ctrl+Shift+D")
        if not self._checks_supported:
            self.check_button.setEnabled(False)
            self.check_button.setToolTip(_NO_SESSION)
            self.check_button.setText("设计检查需新版宿主")
        row.addWidget(self.check_button)
        row.addWidget(_button("取消", self.reject))
        row.addWidget(_button("另存为…", self.save_as, key=QKeySequence.Save))
        self.apply_button = _button("应用到实验" if self.embedded else "在工作台打开",
                                    self.accept, "action", "Ctrl+Return")
        row.addWidget(self.apply_button)
        return footer

    def show_checks(self):
        if not self._checks_supported:
            self.status.setText(_NO_SESSION)
            return
        from .check_preview import CheckPreview

        if self.session_valid() and self.checks is None:
            self.checks = CheckPreview(self, self.check_origin)
            self.checks.finished.connect(self._checks_closed)
            self.checks.open()

    def _checks_closed(self):
        self.checks = None

    def _discard_checks(self):
        if self.checks is not None:
            self.checks.reject()

    def done(self, result):
        unsubscribe, self._unsubscribe = self._unsubscribe, None
        if unsubscribe is not None:
            self.destroyed.disconnect(unsubscribe)
            unsubscribe()
        self._discard_checks()
        super().done(QDialog.Rejected if self._invalid else result)

    def _state(self):
        if self.checks is not None and self.checks.project is not self.design.project:
            self._discard_checks()
        project = self.design.project
        self.title.setText(project.name + ("  *" if self.design.dirty else ""))
        self.title.setToolTip(escape(project.name))
        state = "未保存" if self.design.dirty else self.origin
        self.status.setText(
            f"{state}   ·   {len(project.nodes)} 台设备   ·   "
            f"{len(project.links)} 条连线   ·   {len(project.signals)} 个信号"
        )
        self.undo_button.setEnabled(bool(self.design.undo_stack))
        self.redo_button.setEnabled(bool(self.design.redo_stack))
        self.layout_button.setEnabled(bool(project.nodes))

    def refresh(self, key=None, *, fit=False):
        self._discard_checks()
        project = self.design.project
        self.canvas.populate(project)
        if fit:
            self.canvas.fit()
        match = key if key is not None else self.key
        _populate(self.devices, project.nodes, match)
        self.select(self.devices.currentData())
        self._state()

    def _choose_device(self, index):
        self.select(self.devices.itemData(index))
        self.canvas.select(self.key, reveal=True)

    def select(self, key):
        self.key = key
        self.canvas.select(key)
        self.devices.blockSignals(True)
        self.devices.setCurrentIndex(self.devices.findData(key) if key is not None else -1)
        self.devices.blockSignals(False)
        self.devices.setEnabled(key is not None)
        self.edit_device.setEnabled(key is not None)
        self.remove_device.setEnabled(key is not None)
        self.connect_button.setEnabled(key is not None)
        self._populate_rows()

    def _populate_rows(self):
        project = self.design.project
        names = {node.id: node.name for node in project.nodes}
        for tab, rows in enumerate((project.signals, project.links)):
            items = self.rows[tab]
            items.clear()
            for index, row in enumerate(rows):
                if tab == 0:
                    if row.node != self.key:
                        continue
                    prefix = "主读数  ·  " if not items.count() else ""
                    text = f"{prefix}{row.name}   {row.unit}\n{row.id}"
                else:
                    if self.key not in (row.source, row.target):
                        continue
                    text = f"{names[row.source]} → {names[row.target]}\n{row.label or '无标签'}"
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, index)
                item.setToolTip(escape(text))
                items.addItem(item)
            self.tabs.setTabText(tab, f"{'信号' if tab == 0 else '连线'}  {items.count()}")
            if items.count():
                items.setCurrentRow(0)
        self._update_actions()

    def _update_actions(self):
        for items, (add, edit, delete) in zip(self.rows, self.actions):
            add.setEnabled(self.key is not None)
            edit.setEnabled(items.currentItem() is not None)
            delete.setEnabled(items.currentItem() is not None)
        self.primary.setEnabled(self.rows[0].currentRow() > 0)

    def _set_primary(self):
        if self.rows[0].currentRow() > 0:
            self.design.set_primary(self.rows[0].currentItem().data(Qt.UserRole))
            self._populate_rows()
            self._state()

    def _move(self, key, x, y):
        self.design.move(key, x, y)
        self.canvas.reroute(self.design.project)
        self._state()

    def arrange(self):
        self.design.arrange()
        self.refresh(fit=True)

    def undo(self):
        self.design.undo()
        self.refresh()

    def redo(self):
        self.design.redo()
        self.refresh()

    def _form(self, title, fields, commit):
        if not self.session_valid():
            return False
        form = _Form(self, title, fields, commit)
        try:
            return form.exec() == QDialog.Accepted and self.session_valid()
        finally:
            form.deleteLater()

    def rename(self):
        if self._form("工程名称", [("name", "名称", self.design.project.name)], self.design.rename):
            self._state()

    def _suggest(self, existing, prefix):
        index = 1
        while f"{prefix}{index}" in existing:
            index += 1
        return f"{prefix}{index}"

    def add_node(self, x=None, y=None):
        nodes = self.design.project.nodes
        manual_position = x is not None
        if x is None:
            # Keep the button useful when no canvas position was supplied.
            center = self.canvas.mapToScene(self.canvas.viewport().rect().center())
            x, y = center.x(), center.y()
            if nodes:
                x, y = nodes[0].x, nodes[0].y
                i = 0
                while any(abs(n.x - x) < 204 and abs(n.y - y) < 109 for n in nodes):
                    i += 1
                    x = nodes[0].x + (i % 3) * 266
                    y = nodes[0].y + (i // 3) * 152
        self._node_form(None, x, y, manual_position)

    def edit_node(self, key):
        self.select(key)
        node = self.design.node(key)
        self._node_form(node, node.x, node.y)

    def _node_form(self, node, x, y, manual_position=False):
        key = node.id if node else self._suggest({n.id for n in self.design.project.nodes}, "node")
        fields = [
            ("name", "设备名称", node.name if node else ""),
            ("identifier", "设备 ID", key),
            ("kind", "类型", node.kind if node else "device"),
        ]

        def commit(name, identifier, kind):
            value = Node(identifier, name, x, y, kind)
            if node:
                self.design.edit_node(node.id, value)
            else:
                self.design.add_node(value)
            self.key = value.id

        if self._form("编辑设备" if node else "添加设备", fields, commit):
            if manual_position:
                # Preserve scene coordinates while the user lays out multiple devices.
                self.canvas.auto_fit = False
            self.refresh()
            self.canvas.select(self.key, reveal=True)

    def remove_node(self):
        body = (f"删除设备「{self.design.node(self.key).name}」及其 "
                f"{self.rows[0].count()} 个信号和 {self.rows[1].count()} 条连线？")
        if _message(self, "删除设备", body, ["删除"]) and self.session_valid():
            self.design.remove_node(self.key)
            self.refresh()

    def _edit_record(self, tab):
        index = self.rows[tab].currentItem().data(Qt.UserRole)
        (self.edit_signal if tab == 0 else self.edit_link)(index)

    def _remove_record(self, tab):
        index = self.rows[tab].currentItem().data(Qt.UserRole)
        (self.design.set_signal if tab == 0 else self.design.set_link)(index, None)
        self.refresh()

    def edit_signal(self, index=None):
        rows = self.design.project.signals
        signal = rows[index] if index is not None else None
        fields = [
            ("name", "信号名称", signal.name if signal else ""),
            ("identifier", "信号 ID", signal.id if signal else self._suggest({s.id for s in rows}, "signal")),
            ("unit", "单位（可选）", signal.unit if signal else ""),
        ]

        def commit(name, identifier, unit):
            self.design.set_signal(index, Signal(identifier, self.key, name, unit))

        if self._form("编辑信号" if signal else "添加信号", fields, commit):
            self._focus_record(0, index if signal else len(rows))

    def edit_link(self, index=None):
        project = self.design.project
        link = project.links[index] if index is not None else None
        source = link.source if link else self.key
        target = link.target if link else next((n.id for n in project.nodes if n.id != source), source)
        fields = [
            ("source", "起点", (project.nodes, source)),
            ("target", "终点", (project.nodes, target)),
            ("label", "标签（可选）", link.label if link else ""),
        ]

        def commit(source, target, label):
            self.design.set_link(index, Link(source, target, label))
            self.key = source

        if self._form("编辑连线" if link else "连接设备", fields, commit):
            self._focus_record(1, index if link else len(project.links))

    def _focus_record(self, tab, index):
        self.refresh()
        self.tabs.setCurrentIndex(tab)
        items = self.rows[tab]
        for row in range(items.count()):
            if items.item(row).data(Qt.UserRole) == index:
                items.setCurrentRow(row)
                break

    def save_as(self):
        if not self.session_valid():
            return False
        filename, _ = QFileDialog.getSaveFileName(
            self, "另存为独立工程", "project-copy.vvp.json",
            "VVPulse 工程 (*.vvp.json)", options=QFileDialog.DontConfirmOverwrite)
        if not filename or not self.session_valid():
            return False
        path = destination(filename)
        try:
            try:
                self.design.save_as(path)
            except FileExistsError:
                if not _message(self, "确认覆盖", f"目标文件已存在。确认替换？\n{path}", ["覆盖文件"]):
                    return False
                if not self.session_valid():
                    return False
                self.design.save_as(path, overwrite=True)
        except (OSError, ProjectError) as exc:
            _message(self, "无法保存工程", str(exc))
            return False
        self.origin = "已保存"
        self.status.setToolTip(escape(str(path)))
        self._state()
        return True

    def _continue(self, opening=False):
        replacement = ("打开后将替换当前工作台，原采样数据不会带入新工程。"
                       if opening and self.current_copy else "")
        if not self.design.dirty:
            if replacement:
                return _message(self, "替换当前工作台", replacement, ["打开离线工程"]) is not None
            return True
        secondary = "仅在工作台打开" if opening else "放弃修改"
        choice = _message(
            self, "工程尚未保存",
            "是否先将工程结构另存为本地文件？" + ("仅在工作台打开时，关闭后修改将丢失。" if opening else "")
            + replacement,
            ["另存为…", secondary])
        if choice == secondary:
            return True
        return choice is not None and self.save_as()

    def _replace(self, project, origin):
        if self.session_valid() and self._continue() and self.session_valid():
            self.key = None
            self.design = Design(project)
            self.check_origin = self.design.project
            self.origin = origin
            self.status.setToolTip("")
            self.refresh(fit=True)

    def new(self):
        self._replace(None, "空白工程")

    def from_current(self):
        self._replace(self.current_copy, self.copy_title)

    def load(self):
        if not self.session_valid():
            return
        path, _ = QFileDialog.getOpenFileName(self, "打开工程副本", "", "VVPulse 工程 (*.vvp.json *.json)")
        if not path or not self.session_valid():
            return
        try:
            project = Project.load(Path(path))
        except (OSError, ProjectError) as exc:
            _message(self, "工程读取失败", str(exc))
            return
        self._replace(project, "本地副本")

    def reject(self):
        if self.session_valid() and self._continue() and self.session_valid():
            super().reject()

    def accept(self):
        if not self.session_valid():
            # A nested modal callback can keep processing events after done()
            # and consume the wake-up for the enclosing Windows exec() loop.
            QAbstractEventDispatcher.instance().wakeUp()
            return
        if self.embedded:
            self.applied = True
            super().accept()
        elif self._continue(opening=True) and self.session_valid():
            super().accept()
