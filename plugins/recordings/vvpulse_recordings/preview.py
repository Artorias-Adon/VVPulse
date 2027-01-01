"""Synchronized graph and table over a single local recording cursor."""

from dataclasses import dataclass, replace
from html import escape
from weakref import ref

from shiboken6 import isValid
from vvpulse.core import Project

from PySide6.QtCore import (
    QAbstractTableModel, QElapsedTimer, QModelIndex, QPointF, QRect, QSignalBlocker,
    QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QListView,
    QCheckBox, QFileDialog, QLineEdit, QPushButton, QSizePolicy, QSlider, QStackedWidget, QStyledItemDelegate,
    QTableView, QVBoxLayout, QWidget, QPlainTextEdit,
)

from vvpulse.diagram import Diagram, SOURCE_TAGS, reading_text
from .recording import Cursor, Recording, Timeline


STYLE = """
QDialog#recordingPreview {background: white;}
QFrame#top {background: #142e49;}
QFrame#rail {border-left: 1px solid #d3e0eb;}
QFrame#controls {border-top: 1px solid #cfdeea;}
QLabel {color: #22455e; font-size: 13px; background: transparent;}
QLabel#title {color: #fff; font-size: 16px; font-weight: 600;}
QLabel#source {color: #8bead7; font-size: 13px;}
QLabel#heading {color: #163851; font-size: 15px; font-weight: 600;}
QLabel#muted {color: #536f88; font-size: 12px;}
QPushButton, QComboBox {
    background: white; border: 1px solid #c5d6e1; border-radius: 5px;
    color: #214761; font-size: 13px; min-height: 21px; padding: 5px 10px;
}
QPushButton:hover {background: #eef8fb; border-color: #69a9bb;}
QPushButton#tab {background: #1f425f; border-color: #365b76; color: #c1d6e6;}
QPushButton#tab:checked {background: #f3fbff; border-color: #f3fbff; color: #153d58;}
QPushButton#primary {background: #007f76; border-color: #00776e; color: white;}
QPushButton#primary:hover {background: #006d64;}
QPushButton#open {background: #1b405e; color: white; border-color: #153650;}
QPushButton#open:hover {background: #245678;}
QPushButton:disabled, QPushButton#primary:disabled {color: #8da6b8; background: #f5f8fa; border-color: #dce6ef;}
QComboBox QAbstractItemView {color: #163852; background: white;}
QListView, QTableView {color: #15364e; font-size: 13px; background: white;
    alternate-background-color: #f3f8fb; selection-background-color: #ddf5f3;
    selection-color: #00695f; border: 0;}
QHeaderView::section {color: #385977; background: #edf4f9; padding: 6px; border: none;}
"""


def _stamp(ns):
    for digits, unit in ((9, "s"), (6, "ms"), (3, "µs")):
        if ns >= 10 ** digits:
            whole, tail = divmod(ns, 10 ** digits)
            fraction = f".{tail:0{digits}d}".rstrip("0").rstrip(".")
            return f"{whole}{fraction} {unit}"
    return f"{ns} ns"


def _label(text, style=""):
    result = QLabel()
    result.setTextFormat(Qt.PlainText)
    result.setObjectName(style)
    result.setText(text)
    return result


@dataclass(frozen=True, slots=True, eq=False)
class _Published:
    """One publication by one RC2 panel. Never advance its fields separately."""
    session: object
    project: Project
    revision: int

    def matches(self, watch):
        # active covers the document and plugin grant epochs. A newly visible
        # runtime is not a delivered reset until the watch published this object.
        return (self.session is watch.session and self.session.active
                and self.session.project is self.project and self.session.active
                and watch.published is self and not watch.invalid)


class _ReviewBinding:
    """One read, its preview and their last verified immutable publication."""

    def __init__(self, watch):
        self.owner = ref(watch)
        self.snapshot = watch.published
        self.failure = ""

    @property
    def session(self):
        return self.snapshot.session

    @property
    def project(self):
        return self.snapshot.project

    @property
    def revision(self):
        return self.snapshot.revision

    def resolve(self):
        if self.failure:
            return None
        watch = self.owner()
        try:
            if watch is None or not isValid(watch) or watch.review is not self:
                raise ValueError
            old, published = self.snapshot, watch.published
            if (published.session is not old.session or published.revision < old.revision
                    or published.project != old.project or not published.matches(watch)
                    or watch.review is not self or self.snapshot is not old or self.failure):
                raise ValueError
            self.snapshot = published
            return published.project
        except Exception:
            self.failure = "无法核实当前工程快照或授权，回放已取消。请重新打开信号观察。"
            if watch is not None and isValid(watch) and watch.review is self:
                watch.notice.setText(self.failure)
            return None

    def active(self):
        return self.resolve() is not None


class SignalWatch(QWidget):
    """Workspace watch and explicit read-only replay using the managed grant."""

    def __init__(self, parent, session):
        super().__init__(parent)
        self.setObjectName("surface")
        self.session = session
        self.invalid = False
        self.published = _Published(session, session.project, 0)
        self.signals = self.project.signals
        self.review = self.window_ref = None
        self.selector = QComboBox()
        self.selector.setAccessibleName("观察信号")
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setMinimumContentsLength(12)
        nodes = {node.id: node.name for node in self.project.nodes}
        self.selector.addItems([f"{nodes[s.node]} · {s.name}  ({s.id})" for s in self.signals])
        self.value = _label("", "hero")
        self.details = _label("", "note")
        layout = QVBoxLayout(self)
        for widget in (self.selector, self.value, self.details):
            layout.addWidget(widget)
        self.replay = _button("只读回放 CSV…", self.open_review)
        layout.addWidget(self.replay)
        self.notice = _label("", "note")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        layout.addStretch()
        self.value.setWordWrap(True)
        self.details.setWordWrap(True)
        self.selector.setEnabled(bool(self.signals))
        self.selector.currentIndexChanged.connect(self.refresh)
        self.refresh()
        session.subscribe(self.receive)
        subscribe = getattr(session, "on_invalidated", None)
        if callable(subscribe):
            subscribe(lambda: self._invalidate(self.published))

    @property
    def project(self):
        return self.published.project

    @property
    def snapshot_revision(self):
        return self.published.revision

    def receive(self, samples, *, reset):
        snapshot = before = self.published
        if self.invalid:
            return
        try:
            if reset:
                current = self.session.project
                if (not isinstance(current, Project) or current != before.project
                        or before.session is not self.session or not self.session.active
                        or self.session.project is not current):
                    raise ValueError
                if self.published is not before or self.invalid:
                    return  # A nested reset superseded this dispatch.
                snapshot = _Published(self.session, current, before.revision + 1)
                self.published = snapshot
                self._check_window()
            if snapshot.matches(self):
                self.update_samples(samples, reset=reset)
        except Exception:
            self._invalidate(snapshot)

    def _invalidate(self, snapshot):
        if not isValid(self) or self.published is not snapshot or self.invalid:
            return
        self.invalid = True
        self._check_window()
        if not isValid(self):
            return
        self.replay.setEnabled(False)
        self.value.clear()
        self.details.clear()
        self.notice.setText("无法核实工程快照，请重新打开信号观察。")

    def _check_window(self):
        window = self.window_ref() if self.window_ref else None
        if window is not None and isValid(window):
            window.review_active()

    def hideEvent(self, event):
        # A temporary hide alone is not a revoke. Check the public grant.
        self._check_window()
        super().hideEvent(event)

    def open_review(self):
        from .jobs import run_job
        from .recording import load_source
        if not isValid(self) or self.review is not None:
            return
        binding = self.review = _ReviewBinding(self)
        self.notice.clear()
        dialog = None
        try:
            if not binding.active():
                return
            path = _select(None, binding.session, "选择当前工程的录制 A", "CSV (*.csv)")
            project = binding.resolve()
            if not path or project is None:
                return
            source = run_job(None, "读取 A", lambda check: load_source(project, path, check),
                             active=binding.active)
            current = binding.resolve()
            if source is None or current is None:
                return
            # Verify the worker produced exactly our input binding before
            # rebasing only the immutable project wrapper, never the samples.
            if source.recording.project is not project:
                raise ValueError("记录与读取任务的工程不符，请重新选择。")
            source = replace(source, recording=replace(source.recording, project=current))
            dialog = Preview(None, source.recording, source=source,
                             session=binding.session, binding=binding)
            self.window_ref = ref(dialog)
            self.destroyed.connect(dialog.reject)
            if dialog.review_active():
                dialog.exec()
        except Exception as exc:
            # Qt button callbacks must not forward a failed host lookup or
            # partially constructed preview to sys.excepthook.
            if isValid(self) and not binding.failure:
                reason = str(exc) if isinstance(exc, ValueError) else "请检查本地文件、工程及授权后重试。"
                self.notice.setText(f"无法打开录制 A · {reason}")
        finally:
            if dialog is not None and isValid(dialog):
                dialog.finish_review()
                dialog.deleteLater()
            self.review = self.window_ref = None

    def refresh(self):
        snapshot = self.published
        try:
            if snapshot.matches(self):
                values = self.session.snapshot()
                if snapshot.matches(self):
                    self.update_samples(values, reset=True)
        except Exception:
            self._invalidate(snapshot)

    def update_samples(self, samples, *, reset):
        snapshot = self.published
        index = self.selector.currentIndex()
        if index < 0:
            value, details = "暂无信号", ""
        else:
            signal = self.signals[index]
            if not reset and signal.id not in samples:
                return
            sample = samples.get(signal.id)
            value, details = "未采样", ""
            if sample is not None:
                value = reading_text(sample.value, signal.unit)
                details = (f"{_stamp(sample.timestamp_ns)}  ·  "
                           f"{SOURCE_TAGS.get(sample.quality, sample.quality)}")
        self.value.setText(value)
        if snapshot.matches(self):
            self.details.setText(details)
        if not self.session.active:
            self.value.clear()
            self.details.clear()


def _select(parent, session, title, filters):
    if session is None:
        return QFileDialog.getOpenFileName(parent, title, "", filters)[0]
    if not session.active:
        return ""
    # Keep the Qt dispatcher active so invalidation closes the picker as well.
    picker = QFileDialog(parent, title, "", filters)
    picker.setOption(QFileDialog.DontUseNativeDialog)
    picker.setFileMode(QFileDialog.ExistingFile)
    timer = QTimer(picker, interval=15)
    def check_picker():
        try:
            if session.active:
                return
        except Exception:
            pass
        picker.reject()
    timer.timeout.connect(check_picker)
    timer.start()
    try:
        if picker.exec() and session.active and picker.selectedFiles():
            return picker.selectedFiles()[0]
        return ""
    finally:
        if isValid(timer):
            timer.stop()
        if isValid(picker):
            picker.deleteLater()


def _button(title, action, style="", help_text=None):
    button = QPushButton(title)
    button.setAutoDefault(False)
    button.setCursor(Qt.PointingHandCursor)
    button.setObjectName(style)
    button.clicked.connect(lambda: action())
    if help_text:
        button.setToolTip(help_text)
    return button


def _row(widget=None, pad=0):
    line = QHBoxLayout(widget)
    line.setContentsMargins(pad, 0, pad, 0)
    line.setSpacing(7)
    return line


class Channels(QAbstractTableModel):
    headers = ("信号 ID", "信号名称", "值", "单位", "质量", "采样时刻 / ns", "数据序号 (0 起)", "CSV 结束行", "通道序号 (0 起)", "来源")

    def __init__(self, recording: Recording, source=None):
        super().__init__()
        self.source = source
        events = source.events if source else None
        self.recording = recording
        self.cursor = Cursor(recording, events)
        self.latest = self.cursor.values

    def rebind(self, project):
        self.recording = replace(self.recording, project=project)
        if self.source is not None:
            self.source = replace(self.source, recording=self.recording)
        self.cursor.recording = self.recording
        self.cursor.project = project

    def clear(self):
        self.beginResetModel()
        self.source = self.recording = None
        self.cursor.clear()
        self.endResetModel()

    def seek(self, index: int):
        previous = self.cursor.index
        changed = self.cursor.seek(index)
        if changed or previous != index:
            self.dataChanged.emit(self.index(0, 2), self.index(self.rowCount() - 1, self.columnCount() - 1))
        return changed

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or self.recording is None else len(self.recording.project.signals)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.headers[section] if orientation == Qt.Horizontal else str(section + 1)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= self.rowCount():
            return None
        signal = self.recording.project.signals[index.row()]
        sample = self.latest.get(signal.id)
        if role == Qt.UserRole:
            return signal, sample
        if role == Qt.ForegroundRole and index.column() == 4 and sample:
            if getattr(self, "dark", False):
                return QColor("#65e1cd" if sample.quality == "good" else "#ffbd65")
            if sample.quality in SOURCE_TAGS:
                return QColor("#336487")
            return QColor("#007b70" if sample.quality == "good" else "#a44b13")
        if role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        if sample is None:
            row = (signal.id, signal.name, "—", signal.unit, "尚无数据", "—")
        else:
            quality = sample.quality
            if role == Qt.DisplayRole:
                quality = SOURCE_TAGS.get(quality, quality)
            row = (signal.id, signal.name, str(sample.value), signal.unit, quality, str(sample.timestamp_ns))
        if index.column() >= 6:
            origin = self.source.origin(self.cursor.index, signal.id) if self.source else None
            if origin is None:
                return "未采样" if sample is None else "无原行"
            fields = (str(origin.data_index), str(origin.csv_line), str(origin.channel_index),
                      "采样" if origin.sample.timestamp_ns == self.recording.times[self.cursor.index] else "保持")
            return fields[index.column() - 6]
        value = row[index.column()]
        return escape(value) if role == Qt.ToolTipRole else value


class Reading(QStyledItemDelegate):
    """Show original quality and relative acquisition time, including held samples."""

    def sizeHint(self, option, index):
        return QSize(180, 73)

    def paint(self, painter, option, index):
        reading = index.data(Qt.UserRole)
        if reading is None:
            return
        signal, sample = reading
        width = option.rect.width() - 3
        painter.save()
        painter.translate(option.rect.topLeft())

        def text(line, x, y, w, size, color, bold=False, align=Qt.AlignLeft):
            font = QFont(option.font)
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRect(x, y, w, 26), align | Qt.AlignVCenter,
                             QFontMetrics(font).elidedText(line, Qt.ElideRight, w))

        value, quality, stamp = "—", "未采样", ""
        ink = "#637e95"
        if sample:
            value = str(sample.value) if isinstance(sample.value, bool) else f"{sample.value:.8g}"
            quality = SOURCE_TAGS.get(sample.quality, sample.quality)
            ink = "#336487" if sample.quality in SOURCE_TAGS else (
                "#00796d" if quality == "good" else "#a44b13")
            timeline = self.parent().timeline
            elapsed = sample.timestamp_ns - timeline.times[0]
            held = timeline.times[self.parent().cursor.index] > sample.timestamp_ns
            stamp = ("保持 " if held else "") + "+" + _stamp(elapsed)
        text(signal.name, 1, 6, width - 78, 13, "#254861", True)
        text(quality, width - 76, 6, 76, 12, ink, align=Qt.AlignRight)
        text(reading_text(value, signal.unit), 1, 33, width - 120, 15, "#163951", True)
        text(stamp, width - 119, 33, 119, 12, "#55738c", align=Qt.AlignRight)
        painter.setPen(QColor("#deebf2"))
        painter.drawLine(0, 72, width, 72)
        painter.restore()


class Tracks(QAbstractTableModel):
    def __init__(self, cursor):
        super().__init__()
        self.cursor = cursor
        self.rows = ()

    def select(self, node_id):
        self.beginResetModel()
        self.rows = self.cursor.signals_for(node_id)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 1

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= self.rowCount():
            return None
        signal = self.rows[index.row()]
        sample = self.cursor.latest(signal.id)
        if role == Qt.UserRole:
            return signal, sample
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            text = f"{signal.name} · {signal.id}\n"
            if sample:
                text += f"{reading_text(sample.value, signal.unit)}\n{sample.quality} · {sample.timestamp_ns} ns"
            else:
                text += "尚无数据"
            return escape(text) if role == Qt.ToolTipRole else text


class Scrubber(QSlider):
    """Expose a frame index to keyboard users and a proportional time axis for dragging."""

    scrubbed = Signal(object)

    def __init__(self, timeline):
        super().__init__(Qt.Horizontal)
        self.timeline = timeline
        self.setRange(0, len(timeline.times) - 1)
        self.setValue(self.maximum())
        self.setAccessibleName("回放时间轴")
        self.setFixedHeight(24)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("单击或拖动定位，左右键逐帧移动")

    def _scrub(self, x):
        width = max(1, self.width() - 16)
        offset = max(0, min(round(x) - 8, width))
        self.scrubbed.emit(self.timeline.span * offset // width)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setSliderDown(True)
            self._scrub(event.position().x())

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._scrub(event.position().x())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._scrub(event.position().x())
            self.setSliderDown(False)

    def paintEvent(self, event):
        ratio = self.timeline.position / self.timeline.span if self.timeline.span else 1
        x = 8 + (self.width() - 16) * ratio
        y = self.height() / 2
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            for end, color in ((self.width() - 8, "#d8e5ed"), (x, "#008d80")):
                p.setPen(QPen(QColor(color), 5, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(8, y), QPointF(end, y))
            p.setPen(QPen(QColor("#00796e"), 3))
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(x, y), 6, 6)


class Preview(QDialog):
    def __init__(self, parent, recording: Recording, *, source=None, session=None, binding=None):
        super().__init__(parent)
        self.setObjectName("recordingPreview")
        self.base_style = STYLE + '''
QPushButton, QComboBox { padding: 3px 6px; }
QLineEdit, QPlainTextEdit {background:white; color:#163851; border:1px solid #9cbbcb; padding:3px;}
QCheckBox {color:#163851;}
'''
        if source is not None and source.recording is not recording:
            raise ValueError("原始行与当前记录不匹配")
        self.source = source
        self.session = session
        self.binding = binding
        if binding is not None and (binding.session is not session or not binding.active()):
            raise ValueError("无法核实回放会话，请重新选择录制。")
        if session is not None:
            if binding is None or source is None or binding.project != recording.project:
                raise ValueError("无法核实录制与当前工程的绑定。")
            if binding.project is not recording.project:
                recording = replace(recording, project=binding.project)
                self.source = source = replace(source, recording=recording)
        self.guard = QTimer(self, interval=10, timerType=Qt.PreciseTimer)
        self.guard.timeout.connect(self.review_active)
        self.busy = self.closed_preview = False
        self._ending = False
        self.selected_frame = None
        self.finished.connect(self.finish_review)
        self.wave = self.stats = self.diff = None
        self.setWindowTitle("录制回放  ·  " + recording.project.name)
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        screen = parent.screen() if parent is not None else self.screen()
        if screen is not None:
            space = screen.availableGeometry()
            # Leave room for the Windows caption and non-client frame.
            self.resize(min(1100, max(1, space.width() - 24)),
                        min(650, max(1, space.height() - 48)))
        else:
            self.resize(1100, 650)
        self.model = Channels(recording, source)
        self.cursor = self.model.cursor
        self.timeline = Timeline(recording.times, source.index if source else None)
        self.timer = QTimer(self)
        self.timer.setInterval(34)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.finished.connect(self.pause)
        self.clock = QElapsedTimer()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header(recording))
        self.views = QStackedWidget()
        self.views.addWidget(self._graph())
        self.views.addWidget(self._table())
        for _ in range(3):
            page = QWidget()
            column = QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            self.views.addWidget(page)
        layout.addWidget(self.views, 1)
        layout.addWidget(self._controls())
        self.shortcuts = []
        for key, action in (("Space", self.toggle), ("Ctrl+0", self.diagram.fit)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(action)
            self.shortcuts.append(shortcut)
        self.set_dark(self.palette().window().color().lightness() < 128)
        self.select_node(recording.project.nodes[0].id)
        self.show_view(0)
        self.seek(self.slider.value())
        if session is not None and not self.closed_preview:
            self.open_button.hide()
            self.set_dark(session.theme.dark)
            if self.review_active():
                self.guard.start()

    def review_active(self):
        if self.closed_preview:
            return False
        if self.session is None:
            return True
        try:
            current = self.binding.resolve()
            if current is None or current != self.cursor.project:
                self.reject()
                return False
            if self.cursor.project is not current:
                self.model.rebind(current)
                self.source = self.model.source
        except Exception:
            self.reject()
            return False
        return True

    def _header(self, recording):
        frame = QFrame()
        frame.setObjectName("top")
        frame.setFixedHeight(46)
        row = _row(frame, 16)
        title = _label("录制回放", "title")
        title.setToolTip(escape(recording.project.name))
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(title, 1)
        qualities = self.source.qualities if self.source else (
            s.quality for channel in recording.samples.values() for s in channel)
        origins = {SOURCE_TAGS.get(q, "录制") for q in qualities}
        origin = next(iter(origins)) + "数据" if len(origins) == 1 else (
            "混合来源 · 含合成" if "合成" in origins else "混合来源 · 含仿真")
        self.origin = _label(origin, "source")
        row.addWidget(self.origin)
        self.theme_button = _button("深色", lambda: self.set_dark(not self.dark), "tab")
        row.addWidget(self.theme_button)
        self.tabs = []
        for i, label in enumerate(("设备连接图", "数据表", "波形", "采样统计", "双记录对照")):
            button = _button(label, lambda index=i: self.show_view(index), "tab")
            button.setCheckable(True)
            row.addWidget(button)
            self.tabs.append(button)
        return frame

    def set_dark(self, dark):
        from vvpulse.workspace_theme import DARK, LIGHT
        self.dark = dark
        self.theme_button.setText("浅色" if dark else "深色")
        self.diagram.set_theme(DARK if dark else LIGHT)
        self.setStyleSheet(self.base_style + ("""
QDialog#recordingPreview, QDialog {background:#19293b;}
QLabel, QLabel#heading, QLabel#muted, QCheckBox {color:#dcebf7;}
QPushButton, QComboBox, QLineEdit, QPlainTextEdit, QTableView, QComboBox QAbstractItemView {
    background:#213549; color:#edf5fc; alternate-background-color:#19293b;
    selection-background-color:#154847; selection-color:#edf5fc; border-color:#405973;
}
QPushButton:disabled {background:#2c4258; color:#a3bcd1;}
QHeaderView::section {background:#2c4258; color:#edf5fc;}
""" if dark else ""))
        self.model.dark = dark
        self.table.viewport().update()
        if self.wave:
            self.wave.plot.update()

    def _graph(self):
        page = QWidget()
        layout = _row(page)
        layout.setSpacing(0)
        self.diagram = Diagram(self.cursor)
        self.diagram.node_clicked.connect(self.select_node)
        layout.addWidget(self.diagram, 1)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(296)
        column = QVBoxLayout(rail)
        column.setContentsMargins(15, 12, 14, 8)
        column.setSpacing(9)
        header = _row()
        header.addWidget(_label("设备读数", "heading"))
        header.addStretch()
        header.addWidget(_button("适应画面", self.diagram.fit, help_text="Ctrl+0"))
        column.addLayout(header)
        self.devices = QComboBox()
        self.devices.setAccessibleName("选择设备")
        self.devices.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.devices.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.node_indices = {}
        for index, node in enumerate(self.cursor.project.nodes):
            self.node_indices[node.id] = index
            self.devices.addItem(node.name + "  ·  " + node.id, node.id)
        self.devices.currentIndexChanged.connect(lambda _: self.select_node(self.devices.currentData()))
        column.addWidget(self.devices)
        self.count = _label("", "muted")
        column.addWidget(self.count)
        self.readings = QListView()
        self.readings.setUniformItemSizes(True)
        self.readings.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.readings.setSelectionMode(QListView.NoSelection)
        self.readings.setAccessibleName("所选设备的读数和采样时刻")
        self.tracks = Tracks(self.cursor)
        self.readings.setModel(self.tracks)
        self.readings.setItemDelegate(Reading(self))
        column.addWidget(self.readings, 1)
        column.addWidget(_label("保持表示沿用该信号上一次采样。", "muted"))
        layout.addWidget(rail)
        return page

    def _table(self):
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(115)
        return self.table

    def _controls(self):
        panel = QFrame()
        panel.setObjectName("controls")
        controls = QVBoxLayout(panel)
        controls.setContentsMargins(10, 5, 10, 8)
        controls.setSpacing(3)
        info = _row()
        self.time = _label("", "heading")
        self.time.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        info.addWidget(self.time, 1)
        self.status = _label("", "muted")
        info.addWidget(self.status)
        controls.addLayout(info)
        locate = _row()
        self.target = QLineEdit(placeholderText="输入原始时刻 / ns")
        self.target.setAccessibleName("按整数纳秒定位")
        self.target.setFixedWidth(186)
        self.target.returnPressed.connect(self.locate)
        locate.addWidget(self.target)
        locate.addWidget(_button("定位", self.locate))
        self.hit = _label("", "muted")
        self.hit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        locate.addWidget(self.hit, 1)
        controls.addLayout(locate)
        self.slider = Scrubber(self.timeline)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.valueChanged.connect(self.seek)
        self.slider.scrubbed.connect(self.scrub)
        controls.addWidget(self.slider)
        row = _row()
        self.first = _button("首帧", lambda: self.seek(0))
        self.previous = _button("上一帧", lambda: self.step(-1))
        self.play_button = _button("播放", self.toggle, "primary", "空格键播放或暂停")
        self.play_button.setMinimumWidth(48)
        self.next = _button("下一帧", lambda: self.step(1))
        self.last = _button("末帧", lambda: self.seek(self.slider.maximum()))
        for button in (self.first, self.previous, self.play_button, self.next, self.last):
            row.addWidget(button)
        row.addSpacing(6)
        self.speed = QComboBox()
        self.speed.setAccessibleName("播放倍率")
        self.speed.addItem("自动 · 12 秒")
        self.speed.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.speed.setMinimumContentsLength(8)
        for n, d in ((1, 1000), (1, 100), (1, 10), (1, 2), (1, 1), (2, 1), (5, 1), (10, 1), (100, 1)):
            self.speed.addItem(f"{n/d:g}×", (n, d))
        self.speed.setToolTip("自动将整段记录按原时间比例播放约 12 秒，1× 按原速播放")
        self.speed.currentIndexChanged.connect(self._change_speed)
        self.rate = self.speed.currentData() or (self.timeline.span, 12_000_000_000)
        self.speed.setEnabled(self.timeline.span > 0)
        self.play_button.setEnabled(self.timeline.span > 0)
        row.addWidget(self.speed)
        row.addStretch()
        row.addWidget(_button("取消", self.reject))
        self.open_button = _button("打开当前帧", self.accept, "open")
        # A mouse press must freeze the last displayed frame. Do not let a
        # scheduled tick change the selected data while the button is held.
        self.open_button.pressed.connect(self.pause)
        row.addWidget(self.open_button)
        controls.addLayout(row)
        return panel

    def locate(self):
        if not self.review_active():
            return
        text = self.target.text().strip()
        digits = text.removeprefix("-")
        if not digits.isascii() or not digits.isdecimal() or len(digits) > 20:
            self.hit.setText("请输入不超过 20 位的整数纳秒")
            return
        index = self.timeline.index.seek(int(text))
        if index is None:
            self.hit.setText("早于首帧，未命中。当前位置不变")
            return
        self.seek(index)

    def finish_review(self):
        if self.closed_preview:
            return
        self.closed_preview = True
        self.guard.stop()
        self.pause()
        self.setEnabled(False)
        self.open_button.setEnabled(False)
        self.source = self.model.source = None
        # Retire shared model state in place, before any child dialog can
        # unwind a nested event loop. Never mutate a worker's frozen input.
        self.model.clear()
        self.tracks.select(None)
        self.diagram.refresh(set(self.diagram.primary_cards))
        self.timeline.times = ()
        self.timeline.index = None
        self.timeline.position = self.timeline.span = self.timeline.start = 0
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, 0)
        self.binding = None
        self.session = None
        if self.wave is not None:
            self.wave.retire()
        for report in (self.stats, self.diff):
            if report is not None:
                report.retire()
        if self.diff is not None:
            self.origin_button.setEnabled(False)
            self.cross_button.setEnabled(False)
            self.compare_button.setEnabled(False)
            self.provenance = ""
        self.rate = (0, 1)
        self.setWindowTitle("录制回放")
        for label in self.findChildren(QLabel):
            label.clear()
            label.setToolTip("")
        for field in self.findChildren(QLineEdit):
            with QSignalBlocker(field):
                field.setText("")
                field.setToolTip("")
        for text in self.findChildren(QPlainTextEdit):
            text.clear()
        for child in self.findChildren(QDialog):
            if child.isVisible():
                child.reject()

    def show_view(self, index):
        if self.busy or not self.review_active():
            return
        if self.wave is not None and index != 2:
            self.wave.pending.stop()
        page = self.views.widget(index)
        if index == 2 and self.wave is None:
            from .review_ui import Wave
            self.wave = Wave(self.cursor)
            page.layout().addWidget(self.wave)
        if index == 3 and self.stats is None:
            from .review_ui import Report
            self.stats = Report(("信号 ID", "名称", "点数", "首 / ns", "末 / ns",
                                 "最短 / ns", "中位 / ns", "最长 / ns", "原始质量与次数"))
            page.layout().addWidget(self.stats)
            self.load_stats()
        if index == 4 and self.diff is None:
            from .review_ui import Report
            self.diff = Report(("时刻 / ns", "信号 ID", "原因", "A 原值", "A 质量", "B 原值", "B 质量"))
            page.layout().setSpacing(2)
            page.layout().setContentsMargins(6, 2, 6, 0)
            bar = _row()
            self.limit = QLineEdit("0")
            self.limit.setAccessibleName("十进制绝对容差")
            bar.addWidget(_label("绝对容差"))
            bar.addWidget(self.limit, 1)
            self.resume_compare = QCheckBox("成功后续播")
            bar.addWidget(self.resume_compare)
            self.compare_button = _button("对照另一份 CSV…", self.choose_b)
            bar.addWidget(self.compare_button)
            self.cross_button = _button("跨工程…", lambda: self.choose_b(cross=True))
            bar.addWidget(self.cross_button)
            self.origin_button = _button("来源", self.show_provenance)
            self.origin_button.setEnabled(False)
            self.provenance = ""
            bar.addWidget(self.origin_button)
            page.layout().addLayout(bar)
            self.problem = _label("普通对照仅比较原键，CSV 无工程、时基和单位证明。跨工程请显式映射。")
            self.problem.setWordWrap(True)
            self.problem.setMaximumHeight(40)
            self.problem.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            page.layout().addWidget(self.problem)
            page.layout().addWidget(self.diff)
            if self.source is None:
                self.problem.setText("缺少 CSV 原始字段，请重新打开录制文件。")
                self.compare_button.setEnabled(False)
                self.cross_button.setEnabled(False)
        if not self.review_active():
            return
        self.views.setCurrentIndex(index)
        for i, button in enumerate(self.tabs):
            if not self.review_active():
                return
            button.setChecked(i == index)

    def load_stats(self):
        if self.busy or not self.review_active():
            return
        from .analysis import statistics
        from .jobs import run_job
        source = self.source
        self.busy = True
        try:
            rows = run_job(self, "统计完整记录", lambda check: statistics(source, check))
            if not self.review_active():
                return
            if rows is None:
                self.stats.summary.setText("已取消统计")
            else:
                self.stats.display("完整记录  ·  间隔单位 ns  ·  CSV 原始质量（试验）", rows)
                return
        except ValueError as exc:
            if self.review_active():
                self.stats.summary.setText(str(exc))
        finally:
            self.busy = False
        if self.review_active() and self.source is not None:
            self.stats.layout().addWidget(_button("重试", self.retry_stats))

    def retry_stats(self):
        if self.busy or not self.review_active():
            return
        self.stats.layout().takeAt(self.stats.layout().count() - 1).widget().deleteLater()
        self.load_stats()

    def show_provenance(self):
        if self.review_active() and self.provenance:
            from .review_ui import show_text
            show_text(self, "上次成功对照的来源", self.provenance)

    def choose_b(self, *, cross=False):
        from .analysis import tolerance
        from .jobs import run_job
        from .recording import load_source, load_project
        if self.busy or not self.review_active() or self.source is None:
            return
        self.busy = True
        running = self.timer.isActive()
        self.pause()
        source = self.source
        try:
            if not self.review_active():
                return
            limit = tolerance(self.limit.text())
            project = source.recording.project
            other_project = project
            if cross:
                document = _select(self, self.session, "选择 B 的工程", "VVPulse (*.vvp.json)")
                if not self.review_active() or not document:
                    return
                other_project = run_job(self, "读取 B 工程", lambda check: load_project(document))
                if not self.review_active() or other_project is None:
                    return
            path = _select(self, self.session, "选择 B 记录", "CSV (*.csv)")
            if not self.review_active() or not path:
                return

            from .analysis import compare_report
            if cross:
                from .review_ui import map_signals
                other = run_job(self, "读取 B", lambda check: load_source(other_project, path, check))
                if not self.review_active() or other is None:
                    return
                pairs = map_signals(self, source, other)
                if not self.review_active() or pairs is None:
                    return

                def calculate(check):
                    return compare_report(source, other, limit, check, pairs=pairs)
            else:
                def calculate(check):
                    other = load_source(project, path, check)
                    return compare_report(source, other, limit, check)

            # Avoid painting hundreds of Python model roles from the previous
            # report while the new reader competes for the interpreter.
            self.diff.grid.setUpdatesEnabled(False)
            try:
                result = run_job(self, "按原始字段对照 B", calculate)
            finally:
                if not self.closed_preview:
                    self.diff.grid.setUpdatesEnabled(True)
            if self.review_active() and result is not None:
                summary, rows, provenance, name = result
                self.diff.headers = self.diff.headers[:7] + (("B 信号 ID",) if cross else ())
                if not self.diff.display(f"容差 {limit}  ·  {summary}", rows) or not self.review_active():
                    return
                self.provenance = provenance + (f"\nB 工程文件 {document}" if cross else "")
                self.origin_button.setEnabled(True)
                if not self.review_active():
                    return
                self.problem.setText(("已映射，时基由用户确认" if cross else "仅原键 · 来源、时基与单位未验证")
                                     + "  ·  B  " + name)
                if not self.review_active():
                    return
                self.problem.setToolTip(escape(self.provenance))
                if not self.review_active():
                    return
                # Present the committed viewport before an immediate retry can
                # suspend its paints. No event pumping or full-table traversal.
                self.diff.grid.viewport().repaint()
                if not self.review_active():
                    return
                running = running and self.resume_compare.isChecked()
        except (ValueError, OSError, RuntimeError) as exc:
            if self.review_active():
                reason = "请选择未被写入占用的本地文件。" if isinstance(exc, OSError) else str(exc)
                self.problem.setText(f"B 未更新 · {reason}")
                if self.review_active():
                    self.problem.setToolTip(escape(self.problem.text()))
                    self.review_active()
        finally:
            self.busy = False
            if running and self.review_active():
                self.play()

    def select_node(self, node_id):
        if self.closed_preview:
            return
        self.node_id = node_id
        with QSignalBlocker(self.devices):
            self.devices.setCurrentIndex(self.node_indices[node_id])
        if not self.review_active():
            return
        self.diagram.select(node_id)
        if not self.review_active():
            return
        self.tracks.select(node_id)
        if not self.review_active():
            return
        count = len(self.tracks.rows)
        self.count.setText(f"{count} 个信号   ·   采样时间相对首帧" if count else "这台设备没有信号")

    def _render(self, index):
        if not self.review_active():
            return
        with QSignalBlocker(self.slider):
            self.slider.setValue(index)
        self.slider.update()
        if not self.review_active():
            return
        changed = self.model.seek(index)
        if not self.review_active():
            return
        if changed:
            self.diagram.refresh(changed)
            if not self.review_active():
                return
            # The previous sample can become a held value without itself changing.
            if self.tracks.rows:
                self.tracks.dataChanged.emit(self.tracks.index(0, 0),
                                             self.tracks.index(len(self.tracks.rows) - 1, 0))
        if not self.review_active():
            return
        t = self.timeline
        self.hit.setText(f"当前帧  {t.times[index]} ns")
        if not self.review_active():
            return
        if self.source is not None:
            indices = self.source.frame_rows(index)
            self.hit.setToolTip(f"帧序号 {index} · 原数据序号 {indices.start} 至 {indices.stop-1}（0 起）"
                                " · 各路采样与保持来源见数据表")
        if not self.review_active():
            return
        if self.wave is not None and self.views.currentIndex() == 2:
            self.wave.update_reading()
        if not self.review_active():
            return
        self.time.setText(f"+{_stamp(t.position)}   /   {_stamp(t.span)}")
        if not self.review_active():
            return
        self.time.setToolTip(f"相对首帧 {t.position} ns   ·   当前帧原始时刻 {t.times[index]} ns")
        if not self.review_active():
            return
        self.status.setText(f"第 {index + 1:,} / {len(t.times):,} 帧    ·    "
                            f"已采集 {len(self.model.latest)} / {self.model.rowCount()} 个信号")
        if not self.review_active():
            return
        more = index < self.slider.maximum()
        for button, enabled in ((self.first, index > 0 or t.position > 0),
                                (self.previous, index > 0), (self.next, more), (self.last, more)):
            button.setEnabled(enabled)
            if not self.review_active():
                return

    def seek(self, index):
        if not self.review_active():
            return
        self.pause()
        if not self.review_active():
            return
        if not 0 <= index <= self.slider.maximum():
            raise IndexError(index)
        self.timeline.seek(index)
        self._render(index)

    def scrub(self, position):
        if not self.review_active():
            return
        self.pause()
        if not self.review_active():
            return
        index = self.timeline.frame_at(position)
        if index is not None:
            self.timeline.position = min(position, self.timeline.span)
            self._render(index)

    def step(self, offset):
        self.seek(max(0, min(self.slider.maximum(), self.cursor.index + offset)))

    def toggle(self):
        if self.timer.isActive():
            self.pause()
        else:
            self.play()

    def play(self):
        if not self.review_active() or self.timer.isActive() or not self.timeline.span:
            return
        self.timeline.resume()
        self.clock.start()
        self.play_button.setText("暂停")
        if not self.review_active():
            return
        self.timer.start()
        self._render(self.timeline.frame_at(self.timeline.position))

    def pause(self):
        self.timer.stop()
        self.play_button.setText("播放")

    def tick(self):
        if self.review_active() and self.timer.isActive():
            self._render(self.timeline.advance(self.clock.nsecsElapsed(), self.rate))
            if self.review_active() and self.timeline.position == self.timeline.span:
                self.pause()

    def _change_speed(self):
        self.tick()
        self.rate = self.speed.currentData() or (self.timeline.span, 12_000_000_000)
        if self.timer.isActive():
            self.timeline.resume()
            self.clock.start()

    def done(self, result):
        if self._ending:
            return
        self._ending = True
        if result == QDialog.Accepted and not self.closed_preview and self.session is None:
            self.selected_frame = self.cursor.index
        # Retire both accept and reject before emitting any completion signal.
        # An invalidation inside those signals must not complete a second time.
        self.finish_review()
        if isValid(self):
            super().done(result)
        if self.selected_frame is not None:
            # Keep only the scalar press position until the caller takes it.
            self.cursor.index = self.selected_frame

    def accept(self):
        if not self.review_active() or self.session is not None:
            return
        self.pause()
        super().accept()

    def hideEvent(self, event):
        if self.session is not None and not event.spontaneous():
            self.finish_review()
        self.pause()
        super().hideEvent(event)
