"""Project management UI. Labels from a file are always plain text."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QSizePolicy, QTabWidget, QVBoxLayout, QWidget,
)

from .core import ProjectError
from .project_files import Requirement

_STATUS = {"ok": "匹配", "unknown": "版本未知", "mismatch": "版本不符", "missing": "无可用入口"}


def _text(title="", style="note"):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setObjectName(style)
    label.setText(title)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def _button(row, title, callback, *, enabled=True, primary=False):
    button = QPushButton(title)
    button.setAutoDefault(False)
    button.setEnabled(enabled)
    if primary:
        button.setObjectName("primary")
    button.clicked.connect(lambda: callback())
    row.addWidget(button)
    return button


def _row(layout):
    row = QHBoxLayout()
    layout.addLayout(row)
    return row


def _add(items, title, value):
    item = QListWidgetItem(title)
    item.setData(Qt.UserRole, value)
    items.addItem(item)


class ProjectDialog(QDialog):
    def __init__(self, files, *, recovery=False):
        super().__init__(files.window)
        self.files = files
        self.setObjectName("plugins")
        self.setWindowTitle("工程管理")
        self.resize(680, 446)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.addWidget(_text("工程管理", "title"))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._overview()
        self._requirements()
        self._recent()
        self._history(backup=True)
        self._history(backup=False)
        self.tabs.setCurrentIndex(4 if recovery else 0)
        row = _row(layout)
        row.addWidget(_text("打开工程只读取本地结构，不会自动运行或安装插件。"), 1)
        _button(row, "关闭", self.reject)

    def _page(self, title, *, enabled=True):
        page = QWidget()
        self.tabs.addTab(page, title)
        self.tabs.setTabEnabled(self.tabs.count() - 1, enabled)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(9)
        return layout

    def _finish(self, success):
        if success:
            self.accept()

    def _overview(self):
        files = self.files
        doc = files.document
        page = self._page("当前工程")
        if not doc:
            page.addWidget(_text("当前没有打开的工程", "heading"))
            page.addWidget(_text("选择本地工程，或在「最近工程」「恢复草稿」中继续。"))
            page.addStretch()
            row = _row(page)
            _button(row, "打开工程…", lambda: self._finish(files.open()), primary=True)
            _button(row, "新建工程…", lambda: self._finish(files.new()), enabled=files.allowed("edit"))
            row.addStretch()
            return
        counts = doc.manifest()
        page.addWidget(_text(("可携工程" if doc.portable else "设备图工程")
                             + ("  ·  有未保存的修改" if files.dirty else ""), "heading"))
        name = QLineEdit(str(files.path) if files.path else doc.project.name)
        name.setReadOnly(True)
        name.setAccessibleName("当前工程路径或名称")
        name.setCursorPosition(0)
        page.addWidget(name)
        page.addWidget(_text(f"{counts['nodes']} 节点   ·   {counts['links']} 连线   ·   "
                             f"{counts['signals']} 信号   ·   {len(doc.requirements)} 项插件需求"))
        if files.limited:
            page.addWidget(_text("兼容查看  ·  请核对插件需求。保存会要求新建副本。", "warning"))
        else:
            page.addWidget(_text("保存工程结构，不写入实时读数、回放数据或当前快照。"))
        row = _row(page)
        _button(row, "编辑工程…", lambda: self._finish(files.edit()), enabled=files.can_edit)
        _button(row, "保存", lambda: self._finish(files.save()), enabled=files.can_write, primary=True)
        _button(row, "另存为…", lambda: self._finish(files.save_as()), enabled=files.can_write)
        row.addStretch()
        page.addStretch()
        can_export = files.allowed("export")
        self.carry = QCheckBox("导出可携工程时包含插件配置（可能含私密内容）")
        self.carry.setVisible(bool(counts["configured"]))
        self.carry.setEnabled(can_export)
        page.addWidget(self.carry)
        row = _row(page)
        for key, title in (("manifest", "导出清单…"), ("portable", "导出可携工程…"), ("graph", "导出设备图…")):
            _button(row, title, lambda k=key: self._finish(files.export(
                k, include_extensions=self.carry.isChecked())), enabled=can_export)
        row.addStretch()

    def _requirements(self):
        files = self.files
        page = self._page("插件需求", enabled=bool(files.document))
        if not files.document:
            return
        page.addWidget(_text("仅比对入口元数据。空版本接受任意版本。含配置的需求不能移除。"))
        self.plugins = QListWidget()
        self.plugins.setAccessibleName("工程声明的插件和版本")
        self.plugins.currentItemChanged.connect(self._select_plugin)
        page.addWidget(self.plugins, 1)
        row = _row(page)
        self.identifier = QComboBox()
        self.identifier.setEditable(True)
        self.identifier.setInsertPolicy(QComboBox.NoInsert)
        self.identifier.setAccessibleName("插件 ID")
        self.identifier.lineEdit().setPlaceholderText("插件 ID")
        self.identifier.lineEdit().setMaxLength(96)
        self.identifier.addItems(sorted(files.catalog))
        self.identifier.setCurrentIndex(-1)
        row.addWidget(self.identifier, 1)
        self.version = QLineEdit()
        self.version.setMaxLength(64)
        self.version.setPlaceholderText("精确版本（可空）")
        self.version.setAccessibleName("需求版本")
        row.addWidget(self.version, 1)
        for control in (self.identifier, self.version):
            control.setEnabled(files.can_edit)
        _button(row, "添加或更新", self._apply, enabled=files.can_edit)
        self.remove = _button(row, "移除选中项", lambda: self._apply(remove=True), enabled=False)
        self._fill_plugins()

    def _fill_plugins(self):
        self.plugins.clear()
        configured = self.files.document.extensions
        for row in self.files.checks:
            local = row.installed or "—"
            config = "   ·   含配置" if row.id in configured else ""
            _add(self.plugins, f"{row.id}   ·   要求 {row.version or '任意'}   ·   "
                 f"本机 {local}   ·   {_STATUS[row.status]}{config}", row)
        self.plugins.setCurrentRow(-1)
        self._select_plugin(None)

    def _select_plugin(self, item):
        value = item.data(Qt.UserRole) if item else None
        self.identifier.setEditText(value.id if value else "")
        self.version.setText(value.version or "" if value else "")
        self.remove.setEnabled(bool(value and self.files.can_edit
                                    and value.id not in self.files.document.extensions))

    def _apply(self, remove=False):
        current = self.plugins.currentItem()
        if remove and not current:
            return
        try:
            entry = (current.data(Qt.UserRole) if remove else
                     Requirement(self.identifier.currentText().strip(), self.version.text().strip() or None))
            rows = {r.id: r for r in self.files.document.requirements}
            if remove:
                rows.pop(entry.id, None)
            else:
                rows[entry.id] = entry
            if self.files.set_requirements(tuple(rows.values())):
                # Rebuild overview so the save and compatibility state never goes stale.
                old = self.tabs.widget(0)
                self.tabs.removeTab(0)
                old.deleteLater()
                self._overview()
                self.tabs.tabBar().moveTab(self.tabs.count() - 1, 0)
                self._fill_plugins()
        except ProjectError as exc:
            self.files.window._warning("无效的插件需求", exc)

    def _recent(self):
        page = self._page("最近工程", enabled=self.files.allowed("recent"))
        items = QListWidget()
        items.setAccessibleName("最近工程")
        for path in self.files.recent():
            _add(items, path, path)
        page.addWidget(items, 1)
        row = _row(page)

        def load():
            if items.currentItem():
                self._finish(self.files.open(items.currentItem().data(Qt.UserRole)))

        def clear():
            self.files.clear_recent()
            items.clear()
            erase.setEnabled(False)

        choose = _button(row, "打开选中工程", load, enabled=False, primary=True)
        erase = _button(row, "清空最近记录", clear, enabled=bool(items.count()))
        row.addStretch()
        items.currentRowChanged.connect(lambda index: choose.setEnabled(index >= 0))
        items.itemDoubleClicked.connect(lambda: load())

    def _history(self, *, backup):
        files = self.files
        enabled = files.allowed("restore") and (not backup or bool(files.path))
        page = self._page("历史版本" if backup else "恢复草稿", enabled=enabled)
        if not enabled:
            return
        items = QListWidget()
        items.setAccessibleName("历史版本" if backup else "恢复草稿")
        page.addWidget(_text("保留当前路径最近 8 次替换前的版本。恢复会生成独立副本。"
                             if backup else "仅列出已退出窗口留下的本地草稿。选择记录可预览工程信息。"))
        page.addWidget(items, 1)
        preview = QLineEdit()
        preview.setReadOnly(True)
        preview.setAccessibleName("版本预览")
        page.addWidget(preview)
        row = _row(page)

        def apply(discard=False):
            selected = items.currentItem()
            if selected:
                self._finish(files.restore_item(selected.data(Qt.UserRole), backup=backup, discard=discard))

        restore = _button(row, "恢复为副本", apply, enabled=False, primary=True)
        erase = None if backup else _button(row, "删除草稿", lambda: apply(True), enabled=False)
        row.addStretch()

        def show(item):
            try:
                version = item.data(Qt.UserRole)
                doc = files.history.version(files.path, version) if backup else files.history.draft(version)
                preview.setText(f"{doc.project.name}  ·  {len(doc.project.nodes)} 节点  ·  "
                                f"{len(doc.project.signals)} 信号  ·  {len(doc.requirements)} 项插件需求")
                valid = True
            except (OSError, ValueError) as exc:
                preview.setText(str(exc))
                valid = False
            preview.setCursorPosition(0)
            restore.setEnabled(valid)
            if erase:
                erase.setEnabled(valid)

        try:
            rows = files.history.versions(files.path) if backup else files.history.drafts()
            for item in rows:
                _add(items, item.label, item)
            if not rows:
                preview.setText("没有可恢复的记录")
        except (OSError, ValueError) as exc:
            preview.setText(str(exc))
        items.currentItemChanged.connect(lambda item: show(item) if item else None)
