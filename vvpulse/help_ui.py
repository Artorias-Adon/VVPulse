"""Local help browser. Render the catalog as plain text and validated media."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QFile, QIODevice, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFont, QImageReader, QKeySequence, QPainter, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton, QDialog, QFrame, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .brand import logo
from .help_player import VideoBox


STYLE = """
QDialog#helpDesk, QDialog#helpZoom, QDialog#helpCinema, QWidget#article {background: white;}
QFrame#mast {background: #142e49;}
QFrame#navigation {background: #f4f8fb; border-right: 1px solid #d5e2ec;}
QFrame#video {background: #f0f6fa; border: 1px solid #d6e4ed; border-radius: 7px;}
QLabel {background: transparent; color: #24435d; font-size: 14px; border: none;}
QLabel#brand {color: white; font-size: 18px; font-weight: 600;}
QLabel#offline {color: #94e6d9; font-size: 13px;}
QLabel#where {color: #007b73; font-size: 13px; font-weight: 600;}
QLabel#topic {color: #16334f; font-size: 23px; font-weight: 700;}
QLabel#caption {color: #2f516c; font-size: 13px; font-weight: 600;}
QLabel#sub, QLabel#time {color: #58738b; font-size: 13px;}
QLabel#number {background: #dff4f0; color: #006e66; font-weight: 600; font-size: 13px; border-radius: 12px;}
QLabel#tip {color: #315774; background: #edf5fc; border-left: 3px solid #739fbf; padding: 11px;}
QLabel#alert {color: #825316; background: #fff5dd; border-radius: 5px; padding: 10px;}
QPushButton {background: white; color: #254760; border: 1px solid #c1d2df; border-radius: 5px;
             min-height: 20px; padding: 5px 10px; font-size: 13px;}
QPushButton:hover, QPushButton:focus {background: #ebf8fc; border-color: #77aabc;}
QPushButton#action {background: #007e76; border-color: #007069; color: white;}
QPushButton#action:hover {background: #00695f;}
QPushButton#close {color: #f6fcff; border-color: #41607a; background: #234460;}
QPushButton#close:hover {background: #315671;}
QPushButton:disabled {background: #f1f5f8; color: #8195a8; border-color: #d9e3ec;}
QLineEdit {background: white; color: #183650; border: 1px solid #c7d7e4; padding: 8px;
           border-radius: 6px; font-size: 13px; selection-background-color: #007b73;}
QLineEdit:focus {border-color: #00877d;}
QTreeWidget {background: transparent; border: none; color: #213e59; font-size: 13px; outline: none;}
QTreeWidget::item {padding: 5px 2px; min-height: 21px;}
QTreeWidget::item:hover {background: #e8f1f6; border-radius: 4px;}
QTreeWidget::item:selected {background: #d8f1ec; color: #006860; border-radius: 4px;}
QScrollArea {border: none; background: white;}
QScrollArea > QWidget > QWidget {background: white;}
"""


def _label(text, name="", wrap=False):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setObjectName(name)
    label.setText(text)
    if wrap:
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return label


def _button(title, action, name=""):
    button = QPushButton(title)
    button.setObjectName(name)
    button.setCursor(Qt.PointingHandCursor)
    button.setAutoDefault(False)
    button.clicked.connect(action)
    return button


def _size(window, width, height):
    area = window.screen().availableGeometry()
    window.resize(min(width, max(600, area.width() - 42)),
                  min(height, max(390, area.height() - 72)))
    window.setWindowFlags(window.windowFlags() | Qt.WindowMaximizeButtonHint)


def _picture(path):
    if not isinstance(path, Path):
        return QPixmap()
    try:
        from .help_catalog import validate_media
        validate_media(path, "image")
    except (OSError, ValueError, ImportError):
        return QPixmap()
    # Explicit decoding from the catalog file, without Qt's filename search.
    device = QFile(str(path))
    if not device.open(QIODevice.ReadOnly):
        return QPixmap()
    reader = QImageReader(device, b"png")
    reader.setAutoDetectImageFormat(False)
    size = reader.size()
    if (size.isEmpty() or max(size.width(), size.height()) > 4096
            or size.width() * size.height() > 12_000_000):
        return QPixmap()
    return QPixmap.fromImage(reader.read())


class _ZoomView(QGraphicsView):
    def __init__(self, pixmap):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.image = self.scene().addPixmap(pixmap)
        self.image.setTransformationMode(Qt.SmoothTransformation)
        self.setSceneRect(self.image.boundingRect())
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor("#e9f1f6"))
        self.setFrameShape(QFrame.NoFrame)
        self.auto = True

    def fit(self):
        self.auto = True
        self.fitInView(self.image, Qt.KeepAspectRatio)

    def zoom(self, factor):
        self.auto = False
        value = self.transform().m11()
        ratio = min(8, max(.03, value * factor)) / value
        self.scale(ratio, ratio)

    def wheelEvent(self, event):
        if event.angleDelta().y():
            self.zoom(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto:
            self.fit()


class ImageViewer(QDialog):
    def __init__(self, parent, pixmap, caption):
        super().__init__(parent)
        self.setObjectName("helpZoom")
        self.setWindowTitle("帮助图片")
        _size(self, 1240, 800)
        layout = QVBoxLayout(self)
        self.view = _ZoomView(pixmap)
        layout.addWidget(self.view, 1)
        row = QHBoxLayout()
        title = _label(caption or "滚轮缩放，拖动平移", "sub")
        title.setToolTip(escape(caption))
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row.addWidget(title, 1)
        row.addWidget(_button("缩小", lambda: self.view.zoom(1 / 1.2)))
        row.addWidget(_button("放大", lambda: self.view.zoom(1.2)))
        row.addWidget(_button("适应窗口", self.view.fit))
        row.addWidget(_button("关闭", self.reject, "action"))
        layout.addLayout(row)


class Illustration(QAbstractButton):
    def __init__(self, picture, caption):
        super().__init__()
        self.picture = picture
        self.caption = caption
        self.setAccessibleName("放大图片 " + caption)
        self.setToolTip("点击放大图片")
        self.setCursor(Qt.PointingHandCursor)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def sizeHint(self):
        return QSize(340, self.heightForWidth(self.width()))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return max(64, min(465, round(width * self.picture.height() / self.picture.width()))) + 4

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#f7fafc"))
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            area = self.rect().adjusted(2, 2, -2, -2)
            rect = QRectF(0, 0, 0, 0)
            rect.setSize(self.picture.size().scaled(area.size(), Qt.KeepAspectRatio).toSizeF())
            rect.moveCenter(QRectF(area).center())
            p.drawPixmap(rect, self.picture, QRectF(self.picture.rect()))
            p.setPen(QColor("#008b80" if self.hasFocus() or self.underMouse() else "#cfdee8"))
            p.drawRect(self.rect().adjusted(0, 0, -1, -1))


def _catalog(providers):
    try:
        from .help_catalog import load_catalog
        return load_catalog(providers)
    except (ImportError, OSError, ValueError, RuntimeError):
        return ()


class HelpDialog(QDialog):
    def __init__(self, parent, providers=(), key="studio"):
        super().__init__(parent)
        self.setObjectName("helpDesk")
        self.setWindowTitle("VVPulse · 帮助中心")
        self.setMinimumSize(650, 390)
        self.setStyleSheet(STYLE)
        _size(self, 1080, 740)
        self.guides = _catalog(providers)
        self.current = None
        self.videos = []
        self._entries = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QFrame()
        header.setObjectName("mast")
        header.setFixedHeight(56)
        top = QHBoxLayout(header)
        top.setContentsMargins(18, 0, 16, 0)
        top.setSpacing(10)
        mark = _label("")
        mark.setPixmap(logo(32, light=True))
        top.addWidget(mark)
        top.addWidget(_label("VVPulse   帮助中心", "brand"))
        top.addStretch()
        top.addWidget(_label("离线文档", "offline"))
        top.addSpacing(10)
        top.addWidget(_button("关闭", self.reject, "close"))
        layout.addWidget(header)
        main = QHBoxLayout()
        main.setSpacing(0)
        layout.addLayout(main, 1)
        nav = QFrame()
        nav.setObjectName("navigation")
        nav.setMinimumWidth(216)
        nav.setMaximumWidth(290)
        left = QVBoxLayout(nav)
        left.setContentsMargins(12, 16, 12, 12)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索帮助   Ctrl+F")
        self.search.setAccessibleName("搜索标题、正文和关键词")
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(128)
        left.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(15)
        self.tree.setAccessibleName("帮助目录")
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.setUniformRowHeights(True)
        self.tree.setExpandsOnDoubleClick(False)
        left.addWidget(self.tree, 1)
        self.count = _label("", "sub")
        left.addWidget(self.count)
        main.addWidget(nav, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        main.addWidget(self.scroll, 3)
        self.find = QShortcut(QKeySequence.Find, self)
        self.find.activated.connect(self._focus_search)
        self.tree.currentItemChanged.connect(self._selected)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self.tree.setFocus)
        self._populate(key)
        self.search.setFocus()

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _category(self, title):
        item = QTreeWidgetItem(self.tree, [title])
        item.setFlags(Qt.NoItemFlags)
        item.setForeground(0, QColor("#638098"))

    def _populate(self, key):
        if not self.guides:
            self._message("暂时无法显示帮助", "未找到可读的离线文档，请检查工作台安装是否完整。")
            return
        title_font = QFont(self.tree.font())
        title_font.setBold(True)
        selected = None
        for i, guide in enumerate(self.guides):
            if i < 2:
                self._category("工作台" if i == 0 else "已安装插件")
            group = QTreeWidgetItem(self.tree, [guide.title])
            group.setFont(0, title_font)
            group.setToolTip(0, escape(guide.summary or guide.title))
            for topic in guide.topics:
                item = QTreeWidgetItem(group, [topic.title])
                item.setToolTip(0, escape(topic.title))
                target = (guide.id, topic.id)
                item.setData(0, Qt.UserRole, target)
                text = " ".join((guide.id, guide.title, topic.title,
                                 *topic.keywords, *(b.text for b in topic.blocks)))
                self._entries[target] = (item, guide, topic, text.casefold())
                if selected is None and guide.id == key:
                    selected = item
        self.count.setText(f"共 {len(self._entries)} 个主题")
        if selected is not None:
            self.tree.setCurrentItem(selected)
        elif key != "studio":
            self._message("此插件还没有帮助内容", "请从左侧目录选择已有主题，或查看插件提供方的说明。")
        else:
            self._message("暂无帮助主题", "请检查工作台安装是否完整。")

    def _filter(self, text):
        terms = text.casefold().split()
        matches = []
        for key, (item, _, _, haystack) in self._entries.items():
            matched = all(term in haystack for term in terms)
            item.setHidden(not matched)
            if matched:
                matches.append(key)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.childCount():
                item.setHidden(not any(not item.child(j).isHidden() for j in range(item.childCount())))
                if terms:
                    item.setExpanded(True)
        self.count.setText(f"匹配 {len(matches)} 个主题" if terms else f"共 {len(matches)} 个主题")
        if not matches:
            self.tree.setCurrentItem(None)
            self._message("没有匹配的帮助主题", "尝试缩短关键词，或清空搜索框查看全部主题。")
        elif self.current not in matches:
            self.tree.setCurrentItem(self._entries[matches[0]][0])
        elif not terms:
            self.tree.collapseAll()
            active = self._entries[self.current][0]
            active.parent().setExpanded(True)
            self.tree.scrollToItem(active)

    def _selected(self, item):
        if item is None:
            return
        key = item.data(0, Qt.UserRole)
        if not key:
            for i in range(item.childCount()):
                if not item.child(i).isHidden():
                    self.tree.setCurrentItem(item.child(i))
                    break
            return
        if not self.search.text().strip():
            self.tree.collapseAll()
        item.parent().setExpanded(True)
        self.tree.scrollToItem(item)
        if self.current == key:
            return
        _, guide, topic, _ = self._entries[key]
        self._article(guide, topic)

    def _page(self):
        self._stop()
        self.videos.clear()
        self.current = None
        content = QWidget()
        content.setObjectName("article")
        column = QVBoxLayout(content)
        column.setContentsMargins(25, 21, 25, 24)
        column.setSpacing(13)
        return content, column

    def _publish(self, widget, column):
        column.addStretch(1)
        old = self.scroll.takeWidget()
        if old is not None:
            old.deleteLater()
        self.scroll.setWidget(widget)
        self.scroll.verticalScrollBar().setValue(0)

    def _message(self, title, description):
        page, column = self._page()
        column.addWidget(_label(title, "topic", True))
        column.addWidget(_label(description, "sub", True))
        self._publish(page, column)

    def _article(self, guide, topic):
        page, column = self._page()
        self.current = (guide.id, topic.id)
        actions = QHBoxLayout()
        actions.addWidget(_label(guide.title, "where", True), 1)
        column.addLayout(actions)
        column.addWidget(_label(topic.title, "topic", True))
        if guide.summary and getattr(guide, "available", True):
            column.addWidget(_label(guide.summary, "sub", True))
        count = 0
        first_image = True
        pictures = {}
        for block in topic.blocks:
            if block.kind == "p":
                column.addWidget(_label(block.text, "", True))
            elif block.kind == "step":
                count += 1
                row = QHBoxLayout()
                row.setSpacing(10)
                number = _label(str(count), "number")
                number.setFixedSize(24, 24)
                number.setAlignment(Qt.AlignCenter)
                row.addWidget(number, 0, Qt.AlignTop)
                row.addWidget(_label(block.text, "", True), 1)
                column.addLayout(row)
            elif block.kind == "note":
                column.addWidget(_label(block.text, "tip", True))
            elif block.kind == "image":
                if block.path not in pictures:
                    pictures[block.path] = _picture(block.path)
                picture = pictures[block.path]
                if picture.isNull():
                    column.addWidget(_label("图片不可用，请检查本地安装。", "alert", True))
                else:
                    button = Illustration(picture, block.text)
                    button.clicked.connect(lambda checked=False, obj=button: self._zoom(obj))
                    column.addWidget(button)
                    if first_image:
                        actions.addWidget(_button("放大图片", button.click))
                        first_image = False
                if block.text:
                    caption = _label(block.text, "sub", True)
                    caption.setAlignment(Qt.AlignCenter)
                    column.addWidget(caption)
            elif block.kind == "video":
                video = VideoBox(block.path, block.text)
                video.set_inline_height(max(120, self.height() - 190))
                self.videos.append(video)
                video.starting.connect(self._start_video)
                video.expanded.connect(self._reveal_video)
                column.addWidget(video)
                if len(self.videos) == 1 and video.start.isEnabled():
                    actions.addWidget(_button("查看演示", self._show_video, "action"))
        self._publish(page, column)

    def _show_video(self):
        video = self.videos[0]
        if video.player is None:
            video.toggle()
        else:
            self.scroll.ensureWidgetVisible(video, 0, 5)

    def _zoom(self, image):
        self._stop()
        dialog = ImageViewer(self, image.picture, image.caption)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def _start_video(self):
        selected = self.sender()
        for video in self.videos:
            if video is not selected:
                video.dispose()

    def _reveal_video(self):
        self._align_video(self.sender())

    def _align_video(self, selected):

        def reveal():
            if selected in self.videos and selected.viewer is None:
                self.scroll.verticalScrollBar().setValue(max(0, selected.y() - 10))

        QTimer.singleShot(0, selected, reveal)

    def _stop(self):
        for video in self.videos:
            video.dispose()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for video in self.videos:
            video.set_inline_height(max(120, self.height() - 190))

    def hideEvent(self, event):
        self._stop()
        super().hideEvent(event)
