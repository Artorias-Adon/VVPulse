"""Synchronized graph and table over a single local recording cursor."""

from html import escape

from PySide6.QtCore import (
    QAbstractTableModel, QElapsedTimer, QModelIndex, QPointF, QRect, QSignalBlocker,
    QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QListView,
    QPushButton, QSizePolicy, QSlider, QStackedWidget, QStyledItemDelegate,
    QTableView, QVBoxLayout, QWidget,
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


class SignalWatch(QWidget):
    """Observe one signal in the current workspace without loading another file."""

    def __init__(self, parent, session):
        super().__init__(parent)
        self.setObjectName("surface")
        self.session = session
        self.signals = session.project.signals
        self.selector = QComboBox()
        self.selector.setAccessibleName("观察信号")
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setMinimumContentsLength(12)
        nodes = {node.id: node.name for node in session.project.nodes}
        self.selector.addItems([f"{nodes[s.node]} · {s.name}  ({s.id})" for s in self.signals])
        self.value = _label("", "hero")
        self.details = _label("", "note")
        layout = QVBoxLayout(self)
        for widget in (self.selector, self.value, self.details):
            layout.addWidget(widget)
        layout.addStretch()
        self.value.setWordWrap(True)
        self.details.setWordWrap(True)
        self.selector.setEnabled(bool(self.signals))
        self.selector.currentIndexChanged.connect(self.refresh)
        self.refresh()
        session.subscribe(self.update_samples)

    def refresh(self):
        if self.session.active:
            self.update_samples(self.session.snapshot(), reset=True)

    def update_samples(self, samples, *, reset):
        index = self.selector.currentIndex()
        if index < 0:
            self.value.setText("暂无信号")
            self.details.clear()
            return
        signal = self.signals[index]
        if not reset and signal.id not in samples:
            return
        sample = samples.get(signal.id)
        if sample is None:
            self.value.setText("未采样")
            self.details.clear()
        else:
            self.value.setText(reading_text(sample.value, signal.unit))
            self.details.setText(f"{_stamp(sample.timestamp_ns)}  ·  "
                                 f"{SOURCE_TAGS.get(sample.quality, sample.quality)}")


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
    headers = ("信号 ID", "信号名称", "值", "单位", "质量", "采样时刻 / ns")

    def __init__(self, recording: Recording):
        super().__init__()
        self.recording = recording
        self.cursor = Cursor(recording)
        self.latest = self.cursor.values

    def seek(self, index: int):
        changed = self.cursor.seek(index)
        if changed:
            self.dataChanged.emit(self.index(0, 2), self.index(self.rowCount() - 1, 5))
        return changed

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.recording.project.signals)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.headers[section] if orientation == Qt.Horizontal else str(section + 1)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        signal = self.recording.project.signals[index.row()]
        sample = self.latest.get(signal.id)
        if role == Qt.UserRole:
            return signal, sample
        if role == Qt.ForegroundRole and index.column() == 4 and sample:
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
        value = row[index.column()]
        return escape(value) if role == Qt.ToolTipRole else value


class Reading(QStyledItemDelegate):
    """Show original quality and relative acquisition time, including held samples."""

    def sizeHint(self, option, index):
        return QSize(180, 73)

    def paint(self, painter, option, index):
        signal, sample = index.data(Qt.UserRole)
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
        if not index.isValid():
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
    def __init__(self, parent, recording: Recording):
        super().__init__(parent)
        self.setObjectName("recordingPreview")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("录制回放  ·  " + recording.project.name)
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        self.resize(1100, 650)
        self.model = Channels(recording)
        self.cursor = self.model.cursor
        self.timeline = Timeline(recording.times)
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
        layout.addWidget(self.views, 1)
        layout.addWidget(self._controls())
        self.shortcuts = []
        for key, action in (("Space", self.toggle), ("Ctrl+0", self.diagram.fit)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(action)
            self.shortcuts.append(shortcut)
        self.select_node(recording.project.nodes[0].id)
        self.show_view(0)
        self.seek(self.slider.value())

    def _header(self, recording):
        frame = QFrame()
        frame.setObjectName("top")
        frame.setFixedHeight(56)
        row = _row(frame, 16)
        title = _label("录制回放   /   " + recording.project.name, "title")
        title.setToolTip(escape(recording.project.name))
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(title, 1)
        origins = {SOURCE_TAGS.get(s.quality, "录制") for channel in recording.samples.values() for s in channel}
        origin = next(iter(origins)) + "数据" if len(origins) == 1 else (
            "混合来源 · 含合成" if "合成" in origins else "混合来源 · 含仿真")
        self.origin = _label(origin, "source")
        row.addWidget(self.origin)
        row.addSpacing(14)
        self.tabs = []
        for i, label in enumerate(("设备连接图", "数据表")):
            button = _button(label, lambda index=i: self.show_view(index), "tab")
            button.setCheckable(True)
            row.addWidget(button)
            self.tabs.append(button)
        return frame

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
        controls.setContentsMargins(18, 10, 18, 14)
        controls.setSpacing(5)
        info = _row()
        self.time = _label("", "heading")
        self.time.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        info.addWidget(self.time, 1)
        self.status = _label("", "muted")
        info.addWidget(self.status)
        controls.addLayout(info)
        self.slider = Scrubber(self.timeline)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.valueChanged.connect(self.seek)
        self.slider.scrubbed.connect(self.scrub)
        controls.addWidget(self.slider)
        row = _row()
        self.first = _button("首帧", lambda: self.seek(0))
        self.previous = _button("上一帧", lambda: self.step(-1))
        self.play_button = _button("播放", self.toggle, "primary", "空格键播放或暂停")
        self.play_button.setMinimumWidth(78)
        self.next = _button("下一帧", lambda: self.step(1))
        self.last = _button("末帧", lambda: self.seek(self.slider.maximum()))
        for button in (self.first, self.previous, self.play_button, self.next, self.last):
            row.addWidget(button)
        row.addSpacing(6)
        self.speed = QComboBox()
        self.speed.setAccessibleName("播放倍率")
        self.speed.addItem("自动 · 12 秒", (self.timeline.span, 12_000_000_000))
        for n, d in ((1, 1000), (1, 100), (1, 10), (1, 2), (1, 1), (2, 1), (5, 1), (10, 1), (100, 1)):
            self.speed.addItem(f"{n/d:g}×", (n, d))
        self.speed.setToolTip("自动将整段记录按原时间比例播放约 12 秒，1× 按原速播放")
        self.speed.currentIndexChanged.connect(self._change_speed)
        self.rate = self.speed.currentData()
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

    def show_view(self, index):
        self.views.setCurrentIndex(index)
        for i, button in enumerate(self.tabs):
            button.setChecked(i == index)

    def select_node(self, node_id):
        self.node_id = node_id
        with QSignalBlocker(self.devices):
            self.devices.setCurrentIndex(self.node_indices[node_id])
        self.diagram.select(node_id)
        self.tracks.select(node_id)
        count = len(self.tracks.rows)
        self.count.setText(f"{count} 个信号   ·   采样时间相对首帧" if count else "这台设备没有信号")

    def _render(self, index):
        with QSignalBlocker(self.slider):
            self.slider.setValue(index)
        self.slider.update()
        changed = self.model.seek(index)
        if changed:
            self.diagram.refresh(changed)
            # The previous sample can become a held value without itself changing.
            if self.tracks.rows:
                self.tracks.dataChanged.emit(self.tracks.index(0, 0),
                                             self.tracks.index(len(self.tracks.rows) - 1, 0))
        t = self.timeline
        self.time.setText(f"+{_stamp(t.position)}   /   {_stamp(t.span)}")
        self.time.setToolTip(f"相对首帧 {t.position} ns   ·   当前帧原始时刻 {t.times[index]} ns")
        self.status.setText(f"第 {index + 1:,} / {len(t.times):,} 帧    ·    "
                            f"已采集 {len(self.model.latest)} / {self.model.rowCount()} 个信号")
        self.first.setEnabled(index > 0 or t.position > 0)
        self.previous.setEnabled(index > 0)
        self.next.setEnabled(index < self.slider.maximum())
        self.last.setEnabled(index < self.slider.maximum())

    def seek(self, index):
        self.pause()
        if not 0 <= index <= self.slider.maximum():
            raise IndexError(index)
        self.timeline.seek(index)
        self._render(index)

    def scrub(self, position):
        self.pause()
        self.timeline.position = position
        self._render(self.timeline.frame_at(position))

    def step(self, offset):
        self.seek(max(0, min(self.slider.maximum(), self.cursor.index + offset)))

    def toggle(self):
        if self.timer.isActive():
            self.pause()
        else:
            self.play()

    def play(self):
        if self.timer.isActive() or not self.timeline.span:
            return
        self.timeline.resume()
        self.clock.start()
        self.play_button.setText("暂停")
        self.timer.start()
        self._render(self.timeline.frame_at(self.timeline.position))

    def pause(self):
        self.timer.stop()
        self.play_button.setText("播放")

    def tick(self):
        if self.timer.isActive():
            self._render(self.timeline.advance(self.clock.nsecsElapsed(), self.rate))
            if self.timeline.position == self.timeline.span:
                self.pause()

    def _change_speed(self):
        self.tick()
        self.rate = self.speed.currentData()
        if self.timer.isActive():
            self.timeline.resume()
            self.clock.start()

    def accept(self):
        self.pause()
        super().accept()

    def hideEvent(self, event):
        self.pause()
        super().hideEvent(event)
