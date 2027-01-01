"""An explicitly authorized, finite session. No background service or implicit reads."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableView, QVBoxLayout,
)

from .capture import Frame, Session, fetch, snapshot_age
from .client import validate_instance


@dataclass(frozen=True, slots=True)
class SnapshotView:
    rows: tuple[tuple[str, ...], ...]
    summary: str


_TIME_LABEL = {"sampled": "已采样", "future": "晚于接收", "unsampled": "未采样"}


def snapshot_view(frame: Frame | None, *, same_clock: bool) -> SnapshotView:
    """Freeze ages at receipt. Do not compare clocks without explicit confirmation."""
    if type(same_clock) is not bool:
        raise ValueError("同基确认必须为布尔值。")
    if frame is None:
        return SnapshotView((), "等待读取缓存快照。")
    samples = {s.signal: s for s in frame.samples}
    nodes = {n.id: n.name for n in frame.project.nodes}
    query = frame.received_ns
    summary = f"本帧接收时间 {query} ns（Unix）"
    ages = {}
    if same_clock:
        times = {p.id: samples[p.id].timestamp_ns if p.id in samples else None
                 for p in frame.project.signals}
        result = snapshot_age(query, times)
        ages = result["signals"]
        span = result["summary"]
        low, high = span["min_age_ns"], span["max_age_ns"]
        summary += ("  ·  没有可比较的样本" if low is None
                    else f"  ·  接收时年龄 {low} 至 {high} ns")
    else:
        summary += "  ·  时基未核对，年龄不计算"
    rows = []
    for point in frame.project.signals:
        sample = samples.get(point.id)
        value, quality, seconds, stamp, state, age = "—", "无有效读数", "—", "—", "未采样", "—"
        if sample is not None:
            sec, ns = divmod(sample.timestamp_ns, 10**9)
            seconds, stamp = f"{sec}.{ns:09d}", str(sample.timestamp_ns)
            value = f"{sample.value} {point.unit}" if point.unit.strip() else f"{sample.value}（未标单位）"
            quality, state = sample.quality, "未核对"
        if same_clock:
            entry = ages[point.id]
            state = _TIME_LABEL[entry["status"]]
            if entry["age_ns"] is not None:
                age = str(entry["age_ns"])
        rows.append((f"{point.node} · {nodes[point.node]}", f"{point.id} · {point.name}",
                     value, quality, seconds, state, age, stamp))
    return SnapshotView(tuple(rows), summary)


class Table(QAbstractTableModel):
    columns = ("设备", "点位", "缓存值", "源质量", "源时间 / Unix 秒",
               "时间状态", "接收时年龄 / ns", "源时间 / Unix ns")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def show_frame(self, frame, *, same_clock=False):
        view = snapshot_view(frame, same_clock=same_clock)
        self.beginResetModel()
        self.rows = view.rows
        self.endResetModel()
        return view.summary

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.columns[section]

    def data(self, index, role=Qt.DisplayRole):
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole) and index.isValid():
            return self.rows[index.row()][index.column()]


class Preview(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("VVPhmi · 本机只读缓存")
        # Size the initial client area in logical pixels on the owner's
        # screen. Reserve space for the native caption and resize borders.
        screen = parent.screen() if parent is not None else self.screen()
        if screen is not None:
            space = screen.availableGeometry()
            self.resize(min(1110, max(1, space.width() - 24)),
                        min(550, max(1, space.height() - 48)))
        else:
            self.resize(1110, 550)
        self.session = Session()
        self._grant = 0
        self._pending_scope = self._verified_scope = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.cancel = Event()
        self.remaining = 0
        self.export_folder = None
        self.closed = False
        self.poll = QTimer(self)
        self.poll.setInterval(40)
        self.poll.timeout.connect(self.collect)
        self.next = QTimer(self)
        self.next.setSingleShot(True)
        self.next.timeout.connect(self.submit)
        layout = QVBoxLayout(self)
        help_text = QLabel("在 VVPhmi「设置 → AI Agent」选择只读。仅限本机同一系统账户，不启停采集。")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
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
        self.consent = QCheckBox("允许读取此实例的工程、点位、采集状态和标量缓存")
        self.instance.textChanged.connect(lambda: self.consent.setChecked(False))
        self.instance.textChanged.connect(self.controls)
        self.consent.toggled.connect(self.consent_changed)
        layout.addWidget(self.consent)
        self.status = QLabel("尚未读取。快照保留源时间和质量，可能包含旧值。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.same_clock = QCheckBox("已核对源时间和本机接收时间使用同一 Unix 时基")
        self.same_clock.setToolTip("请核对本帧所有有值点位。授权中断、工程变化或新增有值点位后需重新核对。")
        self.same_clock.setObjectName("sameClock")
        self.same_clock.toggled.connect(self.refresh_view)
        self.instance.textChanged.connect(lambda: self.same_clock.setChecked(False))
        layout.addWidget(self.same_clock)
        self.age_summary = QLabel()
        self.age_summary.setObjectName("ageSummary")
        self.age_summary.setTextFormat(Qt.PlainText)
        self.age_summary.setWordWrap(True)
        layout.addWidget(self.age_summary)
        table = self.table = QTableView()
        table.setObjectName("snapshotTable")
        table.setAccessibleName("当前缓存快照，年龄固定在接收时，不代表源质量")
        self.model = Table(self)
        table.setModel(self.model)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setWordWrap(False)
        table.setTextElideMode(Qt.ElideNone)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.moveSection(4, 7)
        for col, width in enumerate((114, 116, 125, 92, 172, 91, 169, 176)):
            table.setColumnWidth(col, width)
        table.setAlternatingRowColors(True)
        layout.addWidget(table, 1)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByKeyboard)
        layout.addWidget(self.detail)
        table.selectionModel().currentRowChanged.connect(self.show_detail)
        self.refresh_view()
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
        # Let Qt propagate palette changes to labels, the table and disabled controls.
        emphasis = self.font()
        emphasis.setBold(True)
        self.once.setFont(emphasis)
        self.open_frame.setFont(emphasis)
        self.age_summary.setMargin(3)
        self.controls()

    def _scope(self):
        frame = self.session.frame
        return (self._grant, self.instance.text(), self.session, frame.revision if frame else None)

    def _can_confirm(self):
        return (not self.closed and self.consent.isChecked()
                and self._verified_scope == self._scope()
                and bool(self.session.frame.samples))

    def _invalidate_clock(self):
        self._grant += 1
        self._verified_scope = None
        self.same_clock.setChecked(False)

    def refresh_view(self):
        if self.same_clock.isChecked() and not self._can_confirm():
            self.same_clock.setChecked(False)
            return
        row = max(0, self.table.currentIndex().row())
        self.age_summary.setText(self.model.show_frame(
            self.session.frame, same_clock=self.same_clock.isChecked()))
        if self.model.rows:
            # Bound work by the current frame (at most 2048 rows), never history.
            metrics = self.table.fontMetrics()
            for col, minimum in enumerate((114, 116, 125)):
                extent = max(metrics.horizontalAdvance(row[col]) for row in self.model.rows)
                self.table.setColumnWidth(col, max(minimum, extent + 18))
            self.table.selectRow(min(row, len(self.model.rows) - 1))
        else:
            self.show_detail()

    def show_detail(self):
        index = self.table.currentIndex()
        if not index.isValid():
            self.detail.setText("年龄只比较本帧时标，不判断新鲜度或采样连续性。")
            return
        row = self.model.rows[index.row()]
        point = self.session.frame.project.signals[index.row()]
        age = "—" if row[6] == "—" else f"{row[6]} ns"
        stamp = "—" if row[7] == "—" else f"{row[7]} ns"
        self.detail.setText(f"{point.node} / {point.id}  ·  源时间 {stamp}  ·  {row[5]}"
                            f"  ·  接收时年龄 {age}  ·  源质量 {row[3]}")

    def consent_changed(self, checked):
        self._invalidate_clock()
        if not checked and self.export_folder is None and (self.future or self.next.isActive()):
            self.interrupt()
        self.controls()

    def controls(self):
        busy = self.closed or self.future is not None or self.next.isActive()
        allowed = self.consent.isChecked() and bool(self.instance.text()) and not busy
        self.instance.setEnabled(not busy and self.session.frame is None)
        self.consent.setEnabled(not self.closed and self.export_folder is None)
        self.same_clock.setEnabled(self._can_confirm())
        self.once.setEnabled(allowed)
        self.burst.setEnabled(allowed)
        self.stop.setEnabled(busy and not self.cancel.is_set())
        self.stop.setText("取消导出" if self.export_folder else "停止读取")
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
        if self.closed or self.future is not None or self.cancel.is_set() or not self.remaining or not self.consent.isChecked():
            return
        self.remaining -= 1
        self.status.setText("正在核对只读权限并读取缓存…")
        self._pending_scope = self._scope()
        _, instance, _, expected = self._pending_scope
        self.future = self.pool.submit(fetch, instance, self.cancel, expected)
        self.poll.start()
        self.controls()

    def collect(self):
        if self.closed or self.future is None or not self.future.done():
            return
        self.poll.stop()
        future, self.future = self.future, None
        if self.export_folder is not None:
            self.finish_export(future)
            return
        pending, self._pending_scope = self._pending_scope, None
        try:
            if (self.cancel.is_set() or not self.consent.isChecked()
                    or pending != self._scope()):
                raise CancelledError()
            frame = future.result()
            previous = self.session.frame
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
            # v1 has no per-signal clock domain. Never extend confirmation to a
            # newly populated signal, even within one uninterrupted grant.
            if previous is None or not {s.signal for s in frame.samples}.issubset(
                    s.signal for s in previous.samples):
                self.same_clock.setChecked(False)
            self._verified_scope = self._scope()
            self.refresh_view()
            state = "采集中" if frame.running else "采集已停止，可能为旧值"
            self.status.setText(
                f"{frame.project.name}  ·  {state}  ·  在线 {frame.online}/{len(frame.project.nodes)}"
                f"  ·  有值 {len(frame.samples)}/{len(frame.project.signals)}  ·  已记录 {len(self.session.history)} 条"
            )
            if self.remaining:
                self.next.start(1000)
            self.controls()
            return
        self._invalidate_clock()
        if not self.next.isActive():
            self.remaining = 0
        self.controls()

    def interrupt(self):
        self.cancel.set()
        self.next.stop()
        self.remaining = 0
        self.status.setText("正在停止…" if self.future else "已停止读取。")
        self.controls()

    def clear(self):
        if not self.reset.isEnabled():
            return
        if self.session.history and QMessageBox.question(
            self, "清空会话", "清空当前快照及未导出的记录？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self.session = Session()
        self.same_clock.setChecked(False)
        self.refresh_view()
        self.consent.setChecked(False)
        self.status.setText("会话已清空。")
        self.controls()

    def export(self):
        if not self.save.isEnabled():
            return
        parent = QFileDialog.getExistingDirectory(self, "选择存放新记录文件夹的位置")
        if not parent:
            return
        folder = Path(parent) / datetime.now().strftime("VVPhmi-%Y%m%d-%H%M%S")
        if QMessageBox.question(
            self, "确认导出", f"新建 {folder.name}，保存使用编号和相对时间的工程及全部记录。"
            "读数可能敏感，请妥善保管。", QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        if self.closed or not self.save.isEnabled():
            return
        self.begin_export(folder)

    def begin_export(self, folder):
        # While the worker owns this session, all modifying actions are disabled.
        if not self.save.isEnabled():
            return
        self.cancel = Event()
        self.export_folder = folder
        self.status.setText("正在导出离线记录…")
        self.future = self.pool.submit(self.session.export_cancellable, folder, self.cancel)
        self.poll.start()
        self.controls()

    def finish_export(self, future):
        folder, self.export_folder = self.export_folder, None
        try:
            future.result()
        except CancelledError:
            self.status.setText("已取消导出。")
        except Exception:
            self.status.setText("导出失败，请检查目录权限，已有文件夹不会被覆盖。")
        else:
            self.status.setText(f"已导出到 {folder.name}，可用 Recordings 打开。")
        self.controls()

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self._invalidate_clock()
        self._pending_scope = None
        self.remaining = 0
        self.cancel.set()
        self.next.stop()
        self.poll.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.future = None
        self.export_folder = None
        self.controls()

    def done(self, result):
        self.shutdown()
        if result != QDialog.Accepted:
            self.session = Session()
            self.same_clock.setChecked(False)
            self.refresh_view()
            self.consent.setChecked(False)
            self.instance.clear()
            self.status.clear()
        super().done(result)
