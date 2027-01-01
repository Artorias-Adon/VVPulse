"""Studio's workspace controls. Project data is always rendered as plain text."""

from html import escape
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel, QEvent, QItemSelectionModel, QModelIndex, QRect, QSize,
    QSortFilterProxyModel, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDockWidget, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSizePolicy,
    QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from .brand import icon, logo
from .diagram import Canvas, Diagram, SOURCE_TAGS, reading_text
from .workspace_theme import LIGHT


def label(text="", style=""):
    widget = QLabel()
    widget.setTextFormat(Qt.PlainText)
    widget.setText(text)
    widget.setObjectName(style)
    return widget


def row(parent=None, gap=6, margins=(0, 0, 0, 0)):
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(gap)
    return layout


def rule(vertical=False):
    widget = QWidget()
    widget.setObjectName("rule")
    if vertical:
        widget.setFixedWidth(1)
    else:
        widget.setFixedHeight(1)
    return widget


class ElidedLabel(QLabel):
    def __init__(self, style=""):
        super().__init__()
        self.full_name = ""
        self.setObjectName(style)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def _fit(self):
        width = self.contentsRect().width()
        self.setText(self.fontMetrics().elidedText(self.full_name, Qt.ElideRight, width))

    def resizeEvent(self, event):
        self._fit()
        super().resizeEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.FontChange:
            self._fit()
        super().changeEvent(event)

    def display(self, name):
        self.full_name = name
        self.setToolTip(escape(name))
        self._fit()


class ActionButton(QPushButton):
    """A menu action rendered as a button, with no second shortcut registration."""

    def __init__(self, action, text="", symbol=None, style=""):
        super().__init__()
        self.action, self.caption, self.symbol = action, text, symbol
        self.theme = LIGHT
        self.setObjectName(style)
        self.setIconSize(QSize(17, 17))
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(action.trigger)
        self.setAutoDefault(False)
        action.changed.connect(self.sync)
        self.sync()

    def sync(self):
        shortcut = self.action.shortcut().toString(QKeySequence.NativeText)
        title = self.action.text().replace("&", "")
        self.setAccessibleName(title)
        self.setToolTip(title + (f"  ·  {shortcut}" if shortcut else ""))
        self.setEnabled(self.action.isEnabled())
        self.setCheckable(self.action.isCheckable())
        self.setChecked(self.action.isChecked())
        self.setText(self.caption)
        if self.symbol:
            ink = "#ffffff" if self.objectName() == "primary" else self.theme.text
            self.setIcon(icon(self.symbol, ink if self.isEnabled() else self.theme.muted))


def sync_buttons(surface, theme):
    for button in surface.findChildren(ActionButton):
        button.theme = theme
        button.sync()


class _Rows(QStyledItemDelegate):
    """Pixel-sized text and elision keep narrow docks and fractional DPI usable."""

    def __init__(self, view):
        super().__init__(view)
        self.theme = LIGHT
        self.compact = False

    def sizeHint(self, option, index):
        return QSize(120, 48 if self.compact else 60)

    def text(self, painter, option, text, rect, color, size, bold=False, *, right=False, middle=False):
        font = QFont(option.font)
        font.setPixelSize(size)
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(QColor(color))
        mode = Qt.ElideMiddle if middle else Qt.ElideRight
        align = Qt.AlignRight if right else Qt.AlignLeft
        painter.drawText(rect, align | Qt.AlignVCenter,
                         QFontMetrics(font).elidedText(text, mode, max(0, rect.width())))

    def background(self, painter, option):
        active = bool(option.state & QStyle.State_Selected)
        if active or option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self.theme.selected if active else self.theme.inset))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.drawRoundedRect(option.rect.adjusted(1, 1, -1, -1), 6, 6)
        return active


class _RecentRows(_Rows):
    def paint(self, painter, option, index):
        painter.save()
        self.background(painter, option)
        path = index.data(Qt.UserRole)
        name = Path(path).name
        if name.lower().endswith(".vvp.json"):
            name = name[:-9] or name
        rect = option.rect
        x, y, width = rect.left(), rect.center().y(), rect.width()
        icon("file", self.theme.accent).paint(painter, QRect(x + 8, y - 10, 20, 20))
        self.text(painter, option, name, QRect(x + 37, y - 21, width - 48, 24),
                  self.theme.ink, 14, True)
        self.text(painter, option, path, QRect(x + 37, y + 2, width - 48, 20),
                  self.theme.muted, 12, middle=True)
        painter.restore()


class Welcome(QScrollArea):
    def __init__(self, actions, open_project):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.canvas = Canvas()
        self.setWidget(self.canvas)
        outer = QVBoxLayout(self.canvas)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.addStretch()
        center = row()
        center.addStretch()
        self.card = QFrame()
        self.card.setObjectName("welcome")
        self.card.setMaximumSize(902, 432)
        self.card.setMinimumSize(540, 310)
        self.card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        center.addWidget(self.card, 100)
        center.addStretch()
        outer.addLayout(center, 7)
        outer.addStretch()
        body = row(self.card, 0)
        left = QVBoxLayout()
        left.setSpacing(10)
        left.setContentsMargins(30, 24, 30, 24)
        left.addStretch()
        self.mark = label()
        left.addWidget(self.mark)
        left.addWidget(label("打开你的工作台", "hero"))
        note = label("查看设备连接图与节点信号。", "hint")
        note.setWordWrap(True)
        left.addWidget(note)
        left.addSpacing(16)
        left.addWidget(ActionButton(actions["project.open"], "打开工程", "open", "primary"))
        self.new_button = ActionButton(actions["project.new"], "新建工程", "plus", "outline")
        self.start_button = ActionButton(actions["studio.plugins"], "从插件开始", "plugins")
        left.addWidget(self.new_button)
        left.addWidget(self.start_button)
        left.addStretch()
        body.addLayout(left, 2)
        body.addWidget(rule(True))
        right = QVBoxLayout()
        right.setContentsMargins(24, 24, 24, 20)
        top = row()
        top.addWidget(label("最近工程", "heading"))
        top.addStretch()
        self.clear = ActionButton(actions["project.clear_recent"], "清空记录", style="tiny")
        top.addWidget(self.clear)
        right.addLayout(top)
        self.recent = QListWidget()
        self.recent.setAccessibleName("最近工程")
        self.recent.setUniformItemSizes(True)
        self.recent.setMouseTracking(True)
        self.recent.setCursor(Qt.PointingHandCursor)
        self.recent.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.recent.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.recent.setItemDelegate(_RecentRows(self.recent))
        self.recent.itemActivated.connect(lambda item: open_project(item.data(Qt.UserRole)))
        right.addWidget(self.recent, 1)
        self.empty = QWidget()
        blank = QVBoxLayout(self.empty)
        blank.addStretch()
        self.file_mark = label()
        blank.addWidget(self.file_mark, 0, Qt.AlignCenter)
        self.empty_title = label("暂无最近工程", "heading")
        blank.addWidget(self.empty_title, 0, Qt.AlignCenter)
        self.explanation = explanation = label("", "hint")
        explanation.setAlignment(Qt.AlignCenter)
        explanation.setWordWrap(True)
        blank.addWidget(explanation)
        blank.addStretch()
        right.addWidget(self.empty, 1)
        right.addWidget(rule())
        bottom = row()
        bottom.addWidget(ActionButton(actions["project.manage"], "工程管理", "devices"))
        bottom.addStretch()
        self.restore = ActionButton(actions["project.restore"], "恢复草稿")
        bottom.addWidget(self.restore)
        self.open_recent = QPushButton("打开选中")
        self.open_recent.clicked.connect(lambda: open_project(self.recent.currentItem().data(Qt.UserRole))
                                         if self.recent.currentItem() else None)
        bottom.addWidget(self.open_recent)
        right.addLayout(bottom)
        body.addLayout(right, 3)

    def update_recent(self, paths, recoveries, *, allowed=True, remember=True):
        self.empty_title.setText("暂无最近工程" if allowed and remember else "最近工程已隐藏")
        self.explanation.setText("当前会话权限不显示历史路径。" if not allowed else
                                 "可在工作台设置中开启最近工程记录。" if not remember else
                                 "从本地打开工程后，可在这里快速返回。")
        self.recent.clear()
        for path in paths:
            item = QListWidgetItem(Path(path).name)
            item.setData(Qt.UserRole, path)
            item.setToolTip(escape(path))
            self.recent.addItem(item)
        self.recent.setCurrentRow(0)
        self.empty.setVisible(not paths)
        self.recent.setVisible(bool(paths))
        self.open_recent.setVisible(bool(paths) and not recoveries)
        self.clear.setVisible(bool(paths))
        self.restore.setVisible(bool(recoveries))
        self.restore.caption = f"恢复草稿 ({recoveries})"
        self.restore.sync()

    def set_theme(self, theme, compact):
        self.canvas.theme = theme
        self.canvas.update()
        self.card.setStyleSheet(f"QFrame#welcome {{ background: {theme.paper}; "
                                f"border: 1px solid {theme.line}; border-radius: 16px; }}")
        self.mark.setPixmap(logo(54, light=theme.dark))
        self.file_mark.setPixmap(icon("file", theme.edge).pixmap(40, 40))
        self.recent.itemDelegate().theme = theme
        self.recent.itemDelegate().compact = compact
        self.recent.doItemsLayout()


class _PanelScroll(QScrollArea):
    """Keep the panel at its real minimum; only the viewport may be shorter."""

    def __init__(self, parent, content, limit):
        super().__init__(parent)
        self.limit = limit
        self.setObjectName("dockOverflow")
        self.setFrameShape(QFrame.NoFrame)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWidgetResizable(True)
        self.setWidget(content)

    def sizeHint(self):
        return self.widget().sizeHint()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Descendants may move again while the inner layout is settling.
        QTimer.singleShot(0, self, self.reveal_focus)

    def reveal_focus(self):
        focused = QApplication.focusWidget()
        if focused and self.widget().isAncestorOf(focused):
            self.ensureWidgetVisible(focused, 4, 4)

    def minimumSizeHint(self):
        body = self.widget()
        size = body.minimumSizeHint().expandedTo(body.minimumSize())
        if not self.parentWidget().isFloating() and size.height() > self.limit:
            size.setHeight(self.limit)
            size.setWidth(size.width() + self.verticalScrollBar().sizeHint().width())
        return size


class Pane(QDockWidget):
    closed = Signal()

    def __init__(self, title, name, symbol, parent):
        super().__init__(title, parent)
        self.setObjectName(name)
        self.setAllowedAreas(Qt.AllDockWidgetAreas)
        self.symbol = symbol
        self._scroll = None
        self.theme = LIGHT
        bar = QWidget()
        bar.setObjectName("surface")
        tools = row(bar, 4, (10, 6, 6, 6))
        self.mark = label()
        tools.addWidget(self.mark)
        caption = ElidedLabel("heading")
        caption.display(title)
        caption.setMinimumWidth(62)
        tools.addWidget(caption, 1)
        self.detach = QPushButton()
        self.detach.clicked.connect(self._toggle_floating)
        self.dismiss = QPushButton()
        self.dismiss.clicked.connect(self.close)
        self.dismiss.setToolTip("隐藏面板，可从「视图」重新打开")
        self.dismiss.setAccessibleName("隐藏" + title)
        for button in (self.detach, self.dismiss):
            button.setFixedSize(24, 24)
            button.setIconSize(QSize(15, 15))
            button.setObjectName("tiny")
            button.setCursor(Qt.PointingHandCursor)
            tools.addWidget(button)
        self.setTitleBarWidget(bar)
        self.topLevelChanged.connect(self.update_icons)
        self.update_icons()
        self.hide()

    def _toggle_floating(self):
        self.setFloating(not self.isFloating())
        # Reparenting may activate a sibling tab or the main window.
        self.raise_()
        self.window().activateWindow()
        self.detach.setFocus()

    def widget(self):
        # Callers (including focus restoration) need the original panel.
        return self._scroll.widget() if self._scroll else super().widget()

    def fit_column(self, height):
        limit = max(1, height - self.titleBarWidget().height())
        if self._scroll is None:
            if self.minimumSizeHint().height() <= height:
                return
            content = self.widget()
            focused = QApplication.focusWidget()
            self._scroll = _PanelScroll(self, content, limit)
            self.setWidget(self._scroll)
            self._scroll.show()
            content.show()
            if focused and (content == focused or content.isAncestorOf(focused)):
                focused.setFocus()
        elif self._scroll.limit != limit:
            self._scroll.limit = limit
            self._scroll.updateGeometry()

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            self.closed.emit()

    def update_icons(self):
        self.mark.setPixmap(icon(self.symbol, self.theme.accent).pixmap(18, 18))
        self.dismiss.setIcon(icon("close", self.theme.muted))
        floating = self.isFloating()
        title = "停靠面板" if floating else "浮动面板，可拖至另一块屏幕"
        self.detach.setAccessibleName(title)
        self.detach.setToolTip(title)
        self.detach.setIcon(icon("dock" if floating else "float", self.theme.muted))


class Devices(QAbstractListModel):
    """Search the project structure once per query, never during a sample update."""

    def __init__(self, runtime, parent):
        super().__init__(parent)
        self.nodes = runtime.project.nodes
        self.counts = [len(runtime.signals_for(node.id)) for node in self.nodes]
        self._runtime = runtime
        self._keys = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.nodes)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        i = index.row()
        node = self.nodes[i]
        if role == Qt.DisplayRole:
            return node.name
        if role == Qt.UserRole:
            return node.id
        if role == Qt.ToolTipRole:
            return escape(f"{node.name}\n{node.id} · {node.kind}\n{self.counts[i]} 个信号")
        if role == Qt.UserRole + 1:
            return node, self.counts[i]
        if role == Qt.UserRole + 2:
            if i not in self._keys:
                fields = [node.name, node.id, node.kind]
                for sig in self._runtime.signals_for(node.id):
                    fields.extend([sig.name, sig.id])
                self._keys[i] = "\n".join(fields)
            return self._keys[i]
        return None


class _DeviceRows(_Rows):
    def paint(self, painter, option, index):
        painter.save()
        selected = self.background(painter, option)
        node, count = index.data(Qt.UserRole + 1)
        t = self.theme
        rect = option.rect
        x, y, width = rect.left() + 10, rect.center().y(), rect.width() - 20
        self.text(painter, option, node.name, QRect(x, y - 20, width, 22),
                  t.accent if selected else t.ink, 14, selected)
        self.text(painter, option, node.id, QRect(x, y + 1, width - 64, 20), t.muted, 12)
        self.text(painter, option, f"{count} 信号", QRect(x + width - 64, y + 1, 64, 20),
                  t.muted, 12, right=True)
        painter.restore()


class Navigation(QWidget):
    selected = Signal(str)

    def __init__(self, runtime):
        super().__init__()
        self.setObjectName("surface")
        self.setMinimumWidth(160)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("设备、信号或 ID")
        self.search.setToolTip("查找设备或信号，输入名称或 ID 后按 Enter 定位")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(self.search.placeholderText())
        layout.addWidget(self.search)
        self.model = Devices(runtime, self)
        self.filter = QSortFilterProxyModel(self)
        self.filter.setSourceModel(self.model)
        self.filter.setFilterRole(Qt.UserRole + 2)
        self.filter.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.view = QListView()
        self.view.setAccessibleName("设备导航")
        self.view.setModel(self.filter)
        self.view.setItemDelegate(_DeviceRows(self.view))
        self.view.setUniformItemSizes(True)
        self.view.setMouseTracking(True)
        self.view.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.selectionModel().currentChanged.connect(self._select)
        self.search.textChanged.connect(self._query)
        self.search.returnPressed.connect(self._first)
        layout.addWidget(self.view, 1)
        self.message = label("", "note")
        self.message.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.message)
        self._current = -1
        self._query("")

    def _query(self, text):
        self._syncing = True
        try:
            self.filter.setFilterFixedString(text.strip())
            count = self.filter.rowCount()
            self.message.setText(f"{count} / {self.model.rowCount()} 个设备" if count else
                                 "没有匹配项" if text else "工程中没有设备")
            self._sync()
        finally:
            self._syncing = False

    def _first(self):
        if self.filter.rowCount():
            self.view.setCurrentIndex(self.filter.index(0, 0))
            self.view.setFocus()

    def _select(self, current, previous):
        if not self._syncing and current.isValid():
            self.selected.emit(current.data(Qt.UserRole))

    def _sync(self):
        index = self.filter.mapFromSource(self.model.index(self._current, 0))
        self.view.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
        if index.isValid():
            self.view.scrollTo(index)

    def navigate(self, index):
        self._current = index
        if not self.filter.mapFromSource(self.model.index(index, 0)).isValid():
            self.search.clear()
        self._sync()


class MapPage(QWidget):
    def __init__(self, runtime, actions):
        super().__init__()
        self.setObjectName("surface")
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        bar = row(gap=2, margins=(8, 4, 8, 4))
        self.title = ElidedLabel("heading")
        self.title.display("设备连接图")
        bar.addWidget(self.title, 1)
        self.zoom = label("100%", "note")
        self.zoom.setFixedWidth(42)
        self.zoom.setAlignment(Qt.AlignCenter)
        bar.addWidget(ActionButton(actions["view.zoom_out"], symbol="minus", style="icon"))
        bar.addWidget(self.zoom)
        bar.addWidget(ActionButton(actions["view.zoom_in"], symbol="plus", style="icon"))
        bar.addWidget(ActionButton(actions["view.fit"], symbol="fit", style="icon"))
        bar.addWidget(ActionButton(actions["view.focus"], symbol="focus", style="icon"))
        bar.addWidget(ActionButton(actions["view.fullscreen"], symbol="fullscreen", style="icon"))
        body.addLayout(bar)
        self.diagram = Diagram(runtime)
        self.diagram.zoom_changed.connect(lambda n: self.zoom.setText(f"{n}%"))
        body.addWidget(self.diagram, 1)
        if not runtime.project.nodes:
            empty = QVBoxLayout(self.diagram.viewport())
            empty.addStretch()
            empty.addWidget(label("工程中还没有设备", "heading"), 0, Qt.AlignCenter)
            empty.addStretch()
        self.hint = ElidedLabel("note")
        self.hint.setContentsMargins(10, 6, 10, 6)
        self.hint.display("滚轮缩放    ·    拖动平移    ·    点击设备查看节点信号")
        body.addWidget(self.hint)


def _stamp(ns):
    # A provider may use elapsed time, so never assume a Unix epoch.
    for scale, unit in ((9, "s"), (6, "ms"), (3, "µs")):
        if ns >= 10 ** scale:
            whole, rest = divmod(ns, 10 ** scale)
            fraction = f".{rest:0{scale}d}".rstrip("0").rstrip(".")
            return f"{whole}{fraction} {unit}"
    return f"{ns} ns"


def _fields(sample):
    if sample is None:
        return "—", "未采样", ""
    value = sample.value
    text = str(value) if isinstance(value, bool) else f"{value:.8g}"
    return text, SOURCE_TAGS.get(sample.quality, sample.quality), _stamp(sample.timestamp_ns)


class SignalList(QAbstractListModel):
    """One row per selected signal. Off-screen nodes require no repaint."""

    def __init__(self, runtime, parent):
        super().__init__(parent)
        self.runtime = runtime
        self.rows = ()
        self.indices = {}

    def select(self, node):
        self.beginResetModel()
        self.rows = self.runtime.signals_for(node)
        self.indices = {s.id: row for row, s in enumerate(self.rows)}
        self.endResetModel()

    def refresh(self, changes):
        visible = changes & self.indices.keys()
        if not visible:
            return
        if len(visible) == len(self.rows):
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))
            return
        rows = iter(sorted(map(self.indices.__getitem__, visible)))
        first = last = next(rows)
        for row in rows:
            if row != last + 1:
                self.dataChanged.emit(self.index(first), self.index(last))
                first = row
            last = row
        self.dataChanged.emit(self.index(first), self.index(last))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        if role not in (Qt.UserRole, Qt.DisplayRole, Qt.ToolTipRole):
            return None
        signal = self.rows[index.row()]
        sample = self.runtime.latest(signal.id)
        if role == Qt.UserRole:
            return signal, sample
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            value, quality, when = _fields(sample)
            if role == Qt.ToolTipRole:
                if sample:
                    value, when = str(sample.value), f"{when} ({sample.timestamp_ns} ns)"
                    if sample.quality in SOURCE_TAGS:
                        quality = f"{quality} ({sample.quality})"
                return escape(f"{signal.name} · {signal.id}\n{reading_text(value, signal.unit)}\n{quality}  {when}")
            return f"{signal.name}  {reading_text(value, signal.unit)}  {quality}  {when}"
        return None


class _SignalRows(_Rows):
    def sizeHint(self, option, index):
        third_row = 18 if self.parent().width() < 212 else 0
        return QSize(130, third_row + (64 if self.compact else 76))

    def paint(self, painter, option, index):
        signal, sample = index.data(Qt.UserRole)
        value, quality, stamp = _fields(sample)
        painter.save()
        t = self.theme
        self.background(painter, option)
        x = option.rect.left() + 6
        narrow = self.parent().width() < 212
        y = option.rect.center().y() - (9 if narrow else 0)
        w = option.rect.width() - 12
        size = min(90, max(46, len(quality) * 10))
        caption = signal.name
        if sample is None and signal.unit not in ("", "1"):
            caption += f" ({signal.unit})"
        self.text(painter, option, caption, QRect(x, y - 26, w - size - 4, 24), t.ink, 14, True)
        if sample is None:
            ink = t.muted
        elif sample.quality in SOURCE_TAGS:
            ink = t.info
        else:
            ink = t.accent if quality == "good" else t.warning
        self.text(painter, option, quality, QRect(x + w - size, y - 26, size, 24), ink, 12, right=True)
        width = 0 if not stamp or narrow else min(w // 2, max(55, len(stamp) * 8))
        reading = reading_text(value, signal.unit) if sample else value
        self.text(painter, option, reading, QRect(x, y, w - width - 4, 26),
                  t.text, 16, True)
        stamp_rect = QRect(x, y + 24, w, 18) if narrow else QRect(x + w - width, y, width, 26)
        self.text(painter, option, stamp, stamp_rect, t.muted, 12, right=not narrow)
        painter.setPen(QColor(t.line))
        painter.drawLine(x, option.rect.bottom(), x + w, option.rect.bottom())
        painter.restore()


class _Readings(QListView):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 212
        if getattr(self, "_narrow", None) != narrow:
            self._narrow = narrow
            self.scheduleDelayedItemsLayout()


class Signals(QWidget):
    def __init__(self, runtime, devices):
        super().__init__()
        self.setObjectName("surface")
        self.setMinimumWidth(172)
        body = QVBoxLayout(self)
        body.setContentsMargins(10, 6, 10, 8)
        body.setSpacing(7)
        self.selector = QComboBox()
        self.selector.setAccessibleName("选择节点")
        self.selector.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        # A styled QComboBox measures seven roles of every option twice on
        # first docking. Keep that work inside Qt, not the Python search model.
        self.selector.addItems([node.name for node in devices.nodes])
        for index, node in enumerate(devices.nodes):
            self.selector.setItemData(index, node.id)
        self.selector.setEnabled(bool(devices.rowCount()))
        body.addWidget(self.selector)
        self.details = ElidedLabel("note")
        self.details.display("无可用节点")
        body.addWidget(self.details)
        self.model = SignalList(runtime, self)
        self.view = _Readings()
        self.view.setObjectName("signals")
        self.view.setAccessibleName("节点信号、质量与采样时间")
        self.view.setModel(self.model)
        self.view.setItemDelegate(_SignalRows(self.view))
        self.view.setSelectionMode(QListView.SingleSelection)
        self.view.setUniformItemSizes(True)
        self.view.setMouseTracking(True)
        self.view.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body.addWidget(self.view, 1)
        self.empty = label("此设备没有信号", "note")
        self.empty.setAlignment(Qt.AlignCenter)
        body.addWidget(self.empty, 1)
        self.empty.hide()

    def select(self, index, node_id):
        self.selector.setCurrentIndex(index)
        self.selector.setToolTip(escape(self.selector.currentText() + " · " + node_id))
        self.model.select(node_id)
        self.details.display(f"{self.model.rowCount()} 个信号   ·   {node_id}")
        self.view.scrollToTop()
        self.view.setVisible(bool(self.model.rows))
        self.empty.setVisible(not self.model.rows)
