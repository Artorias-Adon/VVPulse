"""An explicitly authorized, finite session. No background service or implicit reads."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableView, QVBoxLayout,
)

from .capture import Session, fetch
from .client import validate_instance


class Table(QAbstractTableModel):
    columns = ("设备", "点位", "缓存值", "质量", "源时间 / Unix 秒")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def show_frame(self, frame):
        self.beginResetModel()
        self.rows = []
        if frame:
            samples = {s.signal: s for s in frame.samples}
            names = {n.id: n.name for n in frame.project.nodes}
            for point in frame.project.signals:
                sample = samples.get(point.id)
                values = ("—", "无有效读数", "—")
                if sample:
                    seconds, ns = divmod(sample.timestamp_ns, 10**9)
                    values = (f"{sample.value} {point.unit}".rstrip(), sample.quality, f"{seconds}.{ns:09d}")
                self.rows.append((f"{point.node} · {names[point.node]}", f"{point.id} · {point.name}", *values))
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.columns[section]

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and index.isValid():
            return self.rows[index.row()][index.column()]


class Preview(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("VVPhmi · 本机只读缓存")
        self.resize(990, 540)
        self.session = Session()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.cancel = Event()
        self.remaining = 0
        self.poll = QTimer(self)
        self.poll.setInterval(40)
        self.poll.timeout.connect(self.collect)
        self.next = QTimer(self)
        self.next.setSingleShot(True)
        self.next.timeout.connect(self.submit)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("在 VVPhmi「设置 → AI Agent」选择只读。仅限本机同一系统账户，不启停采集。"))
        line = QHBoxLayout()
        self.instance = QLineEdit()
        self.instance.setPlaceholderText("填写实例名")
        self.instance.setMaxLength(48)
        line.addWidget(self.instance)
        self.once = QPushButton("读取一次")
        self.burst = QPushButton("读取 10 次 · 间隔 1 秒")
        self.stop = QPushButton("停止读取")
        self.once.clicked.connect(lambda: self.start(1))
        self.burst.clicked.connect(lambda: self.start(10))
        self.stop.clicked.connect(self.interrupt)
        for button in (self.once, self.burst, self.stop):
            line.addWidget(button)
        layout.addLayout(line)
        self.consent = QCheckBox("允许本次会话读取所填实例的工程和点位信息、采集状态、标量缓存。")
        self.instance.textChanged.connect(lambda: self.consent.setChecked(False))
        self.instance.textChanged.connect(self.controls)
        self.consent.toggled.connect(self.controls)
        layout.addWidget(self.consent)
        self.status = QLabel("尚未读取。快照保留源时间和质量，可能包含旧值。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        table = QTableView()
        self.model = Table(self)
        table.setModel(self.model)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.setAlternatingRowColors(True)
        layout.addWidget(table)
        actions = QHBoxLayout()
        self.reset = QPushButton("清空会话")
        self.save = QPushButton("导出工程和记录…")
        self.open_frame = QPushButton("打开离线快照")
        close = QPushButton("关闭")
        self.reset.clicked.connect(self.clear)
        self.save.clicked.connect(self.export)
        self.open_frame.clicked.connect(self.accept)
        close.clicked.connect(self.reject)
        actions.addWidget(self.reset)
        actions.addWidget(self.save)
        actions.addStretch()
        actions.addWidget(close)
        actions.addWidget(self.open_frame)
        layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.controls()

    def controls(self):
        busy = self.future is not None or self.next.isActive()
        allowed = self.consent.isChecked() and bool(self.instance.text()) and not busy
        self.instance.setEnabled(not busy and self.session.frame is None)
        self.consent.setEnabled(not busy)
        self.once.setEnabled(allowed)
        self.burst.setEnabled(allowed)
        self.stop.setEnabled(busy and not self.cancel.is_set())
        self.reset.setEnabled(not busy and self.session.frame is not None)
        self.save.setEnabled(not busy and bool(self.session.history))
        self.open_frame.setEnabled(not busy and self.session.frame is not None)

    def start(self, count):
        if not self.once.isEnabled() or count not in (1, 10):
            return
        try:
            validate_instance(self.instance.text())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.cancel = Event()
        self.remaining = count
        self.submit()

    def submit(self):
        if self.cancel.is_set() or not self.remaining or not self.consent.isChecked():
            return
        self.remaining -= 1
        self.status.setText("正在核对只读权限并读取缓存…")
        expected = self.session.frame.revision if self.session.frame else None
        self.future = self.pool.submit(fetch, self.instance.text(), self.cancel, expected)
        self.poll.start()
        self.controls()

    def collect(self):
        if self.future is None or not self.future.done():
            return
        self.poll.stop()
        future, self.future = self.future, None
        try:
            frame = future.result()
            if self.cancel.is_set():
                raise CancelledError()
            self.session.append(frame)
        except CancelledError:
            self.status.setText("已停止读取。")
        except ValueError as exc:
            self.status.setText(f"已停止，本轮未更新。{exc}")
        except TimeoutError:
            self.status.setText("读取超时，已停止。保留上一次快照。")
        except Exception:
            self.status.setText("连接中断或无法核对本机账户。已停止，本轮未更新。")
        else:
            self.model.show_frame(frame)
            state = "采集中" if frame.running else "采集已停止，可能为旧值"
            at = datetime.fromtimestamp(frame.received_ns / 1e9).strftime("%H:%M:%S")
            self.status.setText(
                f"{frame.project.name}  ·  {at}  ·  {state}  ·  在线 {frame.online}/{len(frame.project.nodes)}"
                f"  ·  有值 {len(frame.samples)}/{len(frame.project.signals)}  ·  已记录 {len(self.session.history)} 条"
            )
            if self.remaining:
                self.next.start(1000)
        self.controls()

    def interrupt(self):
        self.cancel.set()
        self.next.stop()
        self.remaining = 0
        self.status.setText("正在停止…" if self.future else "已停止读取。")
        self.controls()

    def clear(self):
        if self.session.history and QMessageBox.question(
            self, "清空会话", "清空当前快照及未导出的记录？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self.session = Session()
        self.model.show_frame(None)
        self.consent.setChecked(False)
        self.status.setText("会话已清空。")
        self.controls()

    def export(self):
        parent = QFileDialog.getExistingDirectory(self, "选择存放新记录文件夹的位置")
        if not parent:
            return
        folder = Path(parent) / datetime.now().strftime("VVPhmi-%Y%m%d-%H%M%S")
        if QMessageBox.question(
            self, "确认导出", f"新建 {folder.name}，保存使用编号和相对时间的工程及全部记录。"
            "读数可能敏感，请妥善保管。", QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            self.session.export(folder)
        except (OSError, ValueError):
            self.status.setText("导出失败，请检查目录权限，已有文件夹不会被覆盖。")
        else:
            self.status.setText(f"已导出到 {folder.name}，可用 Recordings 打开。")

    def shutdown(self):
        self.cancel.set()
        self.next.stop()
        self.poll.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def done(self, result):
        self.shutdown()
        super().done(result)
