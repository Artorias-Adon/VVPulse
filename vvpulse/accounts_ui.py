"""Explicit local sign-in and account management, loaded only when requested."""

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTabWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .accounts import AccountError
from .brand import logo
from .commands import dialog_style
from .permissions import ACCESS, ROLE_TITLES

_ACTIONS = {
    "login": "登录", "enable": "启用共用模式", "disable": "返回个人模式", "logout": "退出登录",
    "create": "创建用户", "change": "调整用户", "password": "修改口令", "reset": "重置口令",
}


def _label(text, style="hint"):
    label = QLabel()
    label.setObjectName(style)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


def _secret():
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.Password)
    edit.setMaxLength(256)  # UTF-16 code units. The store bounds Unicode characters.
    edit.setInputMethodHints(Qt.ImhHiddenText | Qt.ImhNoPredictiveText | Qt.ImhSensitiveData)
    return edit


def _button(label, callback, primary=False):
    button = QPushButton(label)
    button.setAutoDefault(False)
    if primary:
        button.setObjectName("primary")
    button.clicked.connect(callback)
    return button


def _buttons(dialog, accept, cancel="取消"):
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.button(QDialogButtonBox.Ok).setObjectName("primary")
    box.button(QDialogButtonBox.Ok).setText(accept)
    box.button(QDialogButtonBox.Cancel).setText(cancel)
    box.accepted.connect(dialog.accept)
    box.rejected.connect(dialog.reject)
    return box


class LoginDialog(QDialog):
    def __init__(self, store, access):
        super().__init__()
        self.store = store
        self.access = access
        self.session = None
        self.setWindowTitle("登录 VVPulse Studio")
        self.setStyleSheet(dialog_style())
        self.setMinimumWidth(390)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 28, 26, 22)
        layout.setSpacing(16)
        brand = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(logo(44))
        brand.addWidget(mark)
        brand.addWidget(_label("VVPulse Studio", "hero"), 1)
        layout.addLayout(brand)
        layout.addWidget(_label("此电脑已启用共用模式。请使用本机账户登录。"))
        self.name = QLineEdit()
        self.name.setMaxLength(96)
        self.password = _secret()
        form = QFormLayout()
        form.addRow("用户名", self.name)
        form.addRow("口令", self.password)
        layout.addLayout(form)
        self.error = _label("", "status")
        layout.addWidget(self.error)
        layout.addWidget(_buttons(self, "登录", "退出"))
        self.name.setFocus()

    def accept(self):
        try:
            self.session = self.store.authenticate(self.name.text(), self.password.text(), self.access)
        except AccountError as exc:
            self.error.setText(str(exc))
            self.password.setFocus()
            return
        finally:
            self.password.clear()
        super().accept()

    def reject(self):
        self.password.clear()
        super().reject()


class UserDialog(QDialog):
    def __init__(self, parent, action, target=None):
        super().__init__(parent)
        self.action = action
        self.target = target
        self.center = parent
        title = _ACTIONS[action]
        self.setWindowTitle(title)
        self.setMinimumWidth(410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 18)
        layout.setSpacing(14)
        if action == "enable":
            layout.addWidget(_label("创建首个本地管理员", "heading"))
            layout.addWidget(_label("保存后关闭工作台。从下次启动起必须先登录。"
                                    "请妥善保管口令，应用没有默认账号和在线找回服务。"))
        elif action == "disable":
            layout.addWidget(_label("确认返回个人模式", "heading"))
            layout.addWidget(_label("此操作会移除本机共用账户和口令并结束会话。"
                                    "个人模式原有的设置与历史将重新可见。"
                                    "隔离目录会保留，新账户不会继承旧目录。请输入管理员口令确认。", "status"))
        elif target:
            layout.addWidget(_label(target.name, "heading"))
        form = QFormLayout()
        layout.addLayout(form)
        if action in ("enable", "create"):
            self.name = QLineEdit()
            self.name.setMaxLength(96)
            form.addRow("用户名", self.name)
        if action in ("create", "change"):
            self.role = QComboBox()
            for role in ("observer", "analyst", "engineer", "admin"):
                self.role.addItem(ROLE_TITLES[role], role)
            form.addRow("角色", self.role)
        if action == "change":
            self.role.setCurrentIndex(self.role.findData(target.role))
            self.enabled = QCheckBox("启用此用户")
            self.enabled.setChecked(target.enabled)
            form.addRow(self.enabled)
        if action in ("disable", "password"):
            self.previous = _secret()
            form.addRow("当前口令", self.previous)
        if action in ("enable", "create", "reset", "password"):
            self.password = _secret()
            self.confirm = _secret()
            form.addRow("新口令", self.password)
            form.addRow("再次输入", self.confirm)
            layout.addWidget(_label("口令需为 10 至 128 个可见字符。修改后，相关用户需重新登录。"))
        if action in ("change", "create"):
            layout.addWidget(_label("工程师可编辑和保存工程，分析员可使用离线分析工具。观察员仅可查看工程。"
                                    "安装插件和管理用户需要管理员权限。"))
        self.error = _label("", "status")
        layout.addWidget(self.error)
        layout.addWidget(_buttons(self, title))

    def _commit(self):
        store, access = self.center.store, self.center.access
        if hasattr(self, "password") and self.password.text() != self.confirm.text():
            raise AccountError("两次口令不一致。")
        if self.action == "enable":
            store.enable(access, self.name.text(), self.password.text())
        elif self.action == "create":
            store.create(access, self.name.text(), self.password.text(), self.role.currentData())
        elif self.action == "change":
            store.change(access, self.target.uid, self.role.currentData(), self.enabled.isChecked())
        elif self.action == "password":
            store.change_password(access, self.previous.text(), self.password.text())
        elif self.action == "reset":
            store.reset_password(access, self.target.uid, self.password.text())
        elif self.action == "disable":
            store.disable(access, self.previous.text())

    def _clear(self):
        for key in ("previous", "password", "confirm"):
            if hasattr(self, key):
                getattr(self, key).clear()

    def accept(self):
        try:
            self._commit()
        except AccountError as exc:
            self.error.setText(str(exc))
            return
        finally:
            self._clear()
        super().accept()

    def reject(self):
        self._clear()
        super().reject()


def _table(headers):
    table = QTreeWidget()
    table.setHeaderLabels(headers)
    table.setRootIsDecorated(False)
    table.setUniformRowHeights(True)
    table.setAlternatingRowColors(True)
    table.header().setStretchLastSection(False)
    table.header().setSectionResizeMode(QHeaderView.ResizeToContents)
    table.header().setSectionResizeMode(0, QHeaderView.Stretch)
    return table


class AccountsDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host, self.access = host, host.access
        session = self.access.session
        self.store = session.store if session else None
        self.restart = False
        self.sign_out = False
        self.setWindowTitle("用户与角色")
        self.setStyleSheet(dialog_style(host))
        self.setMinimumWidth(530)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 18)
        layout.setSpacing(14)
        if self.access.role == "personal":
            layout.addWidget(_label("个人使用", "heading"))
            layout.addWidget(_label("当前无需登录。多人使用同一系统账户时，可为每人设置本地用户名和角色。"
                                    "共用模式提供应用内权限和独立设置，无法替代系统账户或磁盘权限。"))
            if self.store is None:
                layout.addWidget(_label("内存会话无法更改本机账户。请从工作台启动入口打开应用。"))
            elif self.access.permits("accounts"):
                layout.addWidget(_button("启用共用模式…", lambda: self.edit("enable"), True))
            else:
                layout.addWidget(_label("需要以工程模式启动，才能启用共用模式。"))
        else:
            layout.addWidget(_label(f"{session.name}  ·  {self.access.role_title}  ·  "
                                    f"{ACCESS[self.access.mode]}", "heading"))
            layout.addWidget(_label("停用、调整角色或更改口令后，相关用户需要重新登录。"
                                    "退出会关闭工作台，重新打开即可切换用户。"))
            if self.access.permits("accounts"):
                self._management(layout)
            personal = QHBoxLayout()
            personal.addWidget(_button("修改我的口令…", lambda: self.edit("password")))
            personal.addWidget(_button("退出并切换用户", self.logout))
            layout.addLayout(personal)
        layout.addWidget(_button("关闭", self.reject))

    def _management(self, layout):
        self.resize(690, 510)
        tabs = QTabWidget()
        page = QWidget()
        pane = QVBoxLayout(page)
        self.users = _table(["本机用户", "角色", "状态"])
        self.events = _table(["时间", "匿名编号", "操作", "结果"])
        pane.addWidget(self.users)
        row = QHBoxLayout()
        row.addWidget(_button("创建用户…", lambda: self.edit("create"), True))
        row.addWidget(_button("角色与状态…", lambda: self.edit("change")))
        row.addWidget(_button("重置口令…", lambda: self.edit("reset")))
        pane.addLayout(row)
        tabs.addTab(page, "本机用户")
        tabs.addTab(self.events, "账户记录")
        layout.addWidget(tabs)
        layout.addWidget(_button("返回个人模式…", lambda: self.edit("disable")))
        self.refresh()

    def refresh(self):
        users, events = self.store.overview(self.access)
        self.users.clear()
        self.events.clear()
        for user in users:
            item = QTreeWidgetItem([user.name, ROLE_TITLES[user.role], "启用" if user.enabled else "停用"])
            item.setData(0, Qt.UserRole, user)
            self.users.addTopLevelItem(item)
        self.users.setCurrentItem(self.users.topLevelItem(0))
        for event in reversed(events):
            try:
                stamp = datetime.fromtimestamp(event["time"]).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError, OverflowError):
                stamp = "—"
            self.events.addTopLevelItem(QTreeWidgetItem([
                stamp, event["id"][:10] or "—", _ACTIONS[event["action"]],
                "成功" if event["result"] == "ok" else "拒绝",
            ]))

    def edit(self, action):
        target = None
        if action in ("reset", "change"):
            item = self.users.currentItem()
            if not item:
                return
            target = item.data(0, Qt.UserRole)
        affects_self = action in ("enable", "disable", "password") or (
            action == "change" and target.uid == self.access.session.uid)
        if affects_self and self.host.files.dirty:
            QMessageBox.information(self, "请先处理当前工程", "此操作将结束会话。请先保存或关闭当前工程。")
            return
        dialog = UserDialog(self, action, target)
        accepted = dialog.exec()
        dialog.deleteLater()
        if not accepted:
            return
        if not self.access.active:
            self.restart = True
            self.accept()
        elif hasattr(self, "users"):
            try:
                self.refresh()
            except AccountError as exc:
                QMessageBox.warning(self, "用户与角色", str(exc))
                self.reject()

    def logout(self):
        self.sign_out = True
        self.accept()


def show_accounts(host):
    try:
        dialog = AccountsDialog(host)
    except AccountError as exc:
        QMessageBox.warning(host, "用户与角色", str(exc))
        return
    dialog.exec()
    dialog.deleteLater()
    if dialog.restart:
        if hasattr(host, "startup"):
            host.startup.monitor.stop()
            host.startup.hide_session()
        host.close()
    elif dialog.sign_out and host.close():
        try:
            dialog.store.logout(host.access)
        except AccountError:
            pass  # Never keep the window open merely because the audit file is unavailable.
