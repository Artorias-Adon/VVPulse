"""Temporary file choices for checking a handoff against the current project."""

from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QVBoxLayout,
)

from .handoff import inspect_files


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
        self.setWindowTitle("核对配套文件")
        self.setObjectName("projects")
        self.setStyleSheet(parent.styleSheet())
        self.resize(760, 526)
        layout = QVBoxLayout(self)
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
        actions.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        actions.addWidget(close)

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
        self.detail.clear()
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
        self.detail.clear()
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
        if self.job:
            self.job.cancel.set()
            self.job = None
        self.paths.clear()
        self.detail.clear()
        for _, _, field, _ in self.choices:
            field.clear()
        super().done(result)
