"""Temporary file choices for checking a handoff against the current project."""

from concurrent.futures import CancelledError
from html import escape
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QStackedWidget, QTableView, QVBoxLayout, QWidget,
)

from .handoff import inspect_files


def _display(text):
    # Never use display text to look up a signal. Control characters can hide part of an ID.
    return text if text.isprintable() else repr(text)


class _Issues(QAbstractTableModel):
    headers = ("来源", "信号 ID", "当前设备 ID", "差异原因")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = self.visible = ()
        self.nodes = {}

    def load(self, findings, project):
        self.nodes = {s.id: s.node for s in project.signals} if findings else {}
        self.rows = tuple((item.subject, issue) for item in findings for issue in item.issues)
        self.filter("")

    def filter(self, text):
        self.beginResetModel()
        query = text.casefold()
        self.visible = (tuple(row for row in self.rows if query in row[1].key.casefold())
                        if query else self.rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        source, issue = self.visible[index.row()]
        if index.column() == 3 and issue.changes:
            text = "，".join(f"{kind}  {_display(a) or '未填写'} → {_display(b) or '未填写'}"
                             for kind, a, b in issue.changes)
        else:
            value = (source, issue.key, self.nodes.get(issue.key, "无此信号"), issue.reason)[index.column()]
            text = _display(value)
        return escape(text) if role == Qt.ToolTipRole else text


class _Check(QObject):
    finished = Signal(object)

    def __init__(self, project, paths):
        super().__init__()
        self.project = project
        self.paths = paths
        self.cancel = Event()

    def run(self):
        try:
            result = inspect_files(self.project, **self.paths, cancel=self.cancel)
        except CancelledError:
            return
        except Exception:
            result = None
        if not self.cancel.is_set():
            self.finished.emit(result)


class HandoffDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.files = parent.files
        self.document = self.files.document
        self.job = None
        self.paths = {}
        self.target = None
        self.setWindowTitle("核对配套文件")
        self.setObjectName("projects")
        self.setStyleSheet(parent.styleSheet())
        self.resize(760, 526)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.pages = QStackedWidget()
        outer.addWidget(self.pages)
        summary = QWidget()
        self.pages.addWidget(summary)
        layout = QVBoxLayout(summary)
        layout.setContentsMargins(18, 14, 18, 14)
        title = QLabel("核对配套文件")
        title.setObjectName("title")
        layout.addWidget(title)
        note = QLabel("以工作台当前工程为准。任选本地文件，不会运行插件或保存选择。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.choices = []
        form = QGridLayout()
        layout.addLayout(form)
        for row, (key, name, suffix) in enumerate((
            ("graph", "设备图", "*.vvp.json"),
            ("recording", "回放 CSV", "*.csv"),
            ("experiment", "闭环实验", "*.loop.json"),
        )):
            pick = QPushButton(name + "…")
            pick.setAutoDefault(False)
            field = QLineEdit()
            field.setAccessibleName(name)
            field.setReadOnly(True)
            field.setPlaceholderText("未提供")
            clear = QPushButton("清除")
            clear.setAccessibleName("清除" + name)
            clear.setAutoDefault(False)
            clear.setEnabled(False)
            for col, control in enumerate((pick, field, clear)):
                form.addWidget(control, row, col)
            self.choices.append((key, pick, field, clear))
            pick.clicked.connect(lambda _, i=row, f=f"{name} ({suffix})": self._choose(i, f))
            clear.clicked.connect(lambda _, i=row: self._set(i, None))
        self.status = QLabel("请选择要核对的文件")
        self.status.setObjectName("heading")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("文件核对结果")
        self.detail.setPlaceholderText("检查信号 ID、单位、映射与采样时刻。实验能否复算仍需在仿真中验证。")
        layout.addWidget(self.detail, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.start = QPushButton("开始核对")
        self.start.setObjectName("primary")
        self.start.setEnabled(False)
        self.start.clicked.connect(self._start)
        actions.addWidget(self.start)
        self.show_issues = QPushButton("信号差异")
        self.show_issues.setEnabled(False)
        self.show_issues.clicked.connect(self._open_issues)
        actions.addWidget(self.show_issues)
        actions.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        self._issue_page()
        self.guard = QTimer(self)
        self.guard.timeout.connect(self._check_access)
        self.guard.start(1000)

    def _check_access(self):
        if not self._current():
            self.reject()

    def _issue_page(self):
        page = QWidget()
        self.pages.addWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 14)
        heading = QLabel("信号差异")
        heading.setObjectName("title")
        layout.addWidget(heading)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("按信号 ID 搜索")
        self.search.setAccessibleName("搜索差异信号")
        layout.addWidget(self.search)
        self.issues = _Issues(self)
        self.table = QTableView()
        self.table.setAccessibleName("配套文件信号差异")
        self.table.setModel(self.issues)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        for col, width in enumerate((100, 115, 115, 200)):
            self.table.setColumnWidth(col, width)
        t = self.files.window.theme
        self.table.setStyleSheet(f"""
            QTableView {{ color: {t.text}; background: {t.paper}; alternate-background-color: {t.canvas};
                selection-color: {t.ink}; selection-background-color: {t.selected}; border: 1px solid {t.line}; }}
            QHeaderView::section {{ color: {t.ink}; background: {t.inset}; padding: 6px; border: none; }}
        """)
        layout.addWidget(self.table, 1)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        back = QPushButton("返回核对结果")
        back.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        actions.addWidget(back)
        actions.addStretch()
        self.locate = QPushButton("在工作台定位")
        self.locate.setObjectName("primary")
        self.locate.setEnabled(False)
        self.locate.clicked.connect(self._locate)
        actions.addWidget(self.locate)
        self.table.selectionModel().selectionChanged.connect(self._selection)
        self.table.doubleClicked.connect(self._locate)
        self.search.textChanged.connect(self._filter)

    def _open_issues(self):
        if not self._current():
            self.reject()
            return
        self.pages.setCurrentIndex(1)
        self._selection()
        self.search.setFocus()

    def _filter(self, text):
        self.issues.filter(text)
        self._selection()

    def _selection(self):
        rows = self.table.selectionModel().selectedRows()
        key = self.issues.visible[rows[0].row()][1].key if rows else None
        allowed = key in self.issues.nodes
        self.locate.setEnabled(allowed)
        hint = "箭头表示当前工程 → 配套文件。选择一行可定位。"
        if not self.issues.visible:
            hint = "未找到匹配的信号 ID。"
        elif key is not None:
            hint = ("当前工程 → 配套文件。定位将关闭工程管理。" if allowed else
                    "当前工程无此信号，无法定位。")
        self.hint.setText(f"{len(self.issues.visible)} / {len(self.issues.rows)} 项    {hint}")
        return key if allowed else None

    def _locate(self):
        if not self._current():
            self.reject()
            return
        key = self._selection()
        if key is not None:
            self.target = key
            self.accept()

    def _clear_results(self):
        self.detail.clear()
        self.issues.load((), None)
        self.search.clear()
        self.show_issues.setText("信号差异")
        self.show_issues.setEnabled(False)
        self.locate.setEnabled(False)

    def _current(self):
        return self.files.document is self.document and self.files.allowed("import")

    def _choose(self, index, pattern):
        if not self._current():
            self.reject()
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择本地文件", "", pattern, options=QFileDialog.DontResolveSymlinks)
        if not self._current():
            self.reject()
        elif path:
            self._set(index, Path(path))

    def _set(self, index, path):
        key, _, field, clear = self.choices[index]
        if path is None:
            self.paths.pop(key, None)
        else:
            self.paths[key] = path
        field.setText(path.name if path else "")
        clear.setEnabled(bool(path))
        self._clear_results()
        self.status.setText("文件已选择，等待核对" if self.paths else "请选择要核对的文件")
        self.start.setEnabled(bool(self.paths))

    def _start(self):
        if self.job or not self.paths:
            return
        if not self._current():
            self.reject()
            return
        self.job = _Check(self.document.project, self.paths.copy())
        self.job.finished.connect(self._receive, Qt.QueuedConnection)
        self.start.setEnabled(False)
        for _, pick, _, clear in self.choices:
            pick.setEnabled(False)
            clear.setEnabled(False)
        self._clear_results()
        self.status.setText("正在读取所选文件…")
        QThreadPool.globalInstance().start(self.job.run)

    @Slot(object)
    def _receive(self, findings):
        if not self.job:
            return
        self.job = None
        if not self._current():
            self.reject()
            return
        self.start.setEnabled(True)
        self.start.setText("重新核对")
        for key, pick, _, clear in self.choices:
            pick.setEnabled(True)
            clear.setEnabled(key in self.paths)
        if not findings:
            self.status.setText("无法完成检查，请重新选择文件")
            return
        warnings = {"需处理", "不匹配", "未通过", "请核对"}
        if any(x.issues for x in findings):
            self.issues.load(findings, self.document.project)
            self.show_issues.setText(f"信号差异（{self.issues.rowCount()}）")
            self.show_issues.setEnabled(True)
        count = sum(item.status in warnings for item in findings)
        self.status.setText(f"已核对 {len(self.paths)} 份文件，{count} 项需处理或确认" if count else
                            "已检查所选文件，请查看各项核对范围")
        theme = self.files.window.theme
        cursor = self.detail.textCursor()
        normal = QTextCharFormat()
        for index, row in enumerate(sorted(findings, key=lambda x: x.status not in warnings)):
            if index:
                cursor.insertText("\n", normal)
            title = QTextCharFormat()
            title.setFontWeight(QFont.DemiBold)
            title.setForeground(QColor(theme.warning if row.status in warnings else theme.ink))
            cursor.insertText(f"{row.subject}  ·  {row.status}", title)
            cursor.insertText(f"\n{row.detail}", normal)
        self.detail.moveCursor(QTextCursor.Start)

    def done(self, result):
        self.guard.stop()
        if self.job:
            self.job.cancel.set()
            self.job = None
        self.paths.clear()
        self._clear_results()
        for _, _, field, _ in self.choices:
            field.clear()
        super().done(result)
