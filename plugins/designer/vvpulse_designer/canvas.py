"""Connection editor surface. Device coordinates denote card centers."""

from html import escape
from math import hypot

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication, QGraphicsItem, QGraphicsScene, QGraphicsView,
)


def _font(px, bold=False):
    font = QFont(QApplication.font())
    font.setPixelSize(px)
    font.setBold(bold)
    return font


class _Device(QGraphicsItem):
    def __init__(self, node, count):
        super().__init__()
        self.node = node
        self.count = count
        self.active = False
        self.wires = []
        self.setPos(node.x, node.y)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(escape(f"{node.name} · {node.id}\n{node.kind}"))

    def boundingRect(self):
        return QRectF(-89, -44, 178, 90)

    def paint(self, p, option, widget=None):
        rect = QRectF(-85, -40, 170, 80)
        p.setBrush(QColor("#15273e5c"))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(rect.translated(0, 2), 10, 10)
        p.setBrush(QColor("#153b56" if self.active else "#ffffff"))
        p.setPen(QPen(QColor("#07867d" if self.active else "#b6cbd9"), 2 if self.active else 1))
        p.drawRoundedRect(rect, 10, 10)
        p.setBrush(QColor("#47c9b7" if self.active else "#008d83"))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(-69, -23, 4, 18), 2, 2)
        title = _font(15, True)
        p.setFont(title)
        p.setPen(QColor("#ffffff" if self.active else "#173955"))
        p.drawText(QRectF(-56, -28, 129, 28), Qt.AlignVCenter,
                   QFontMetricsF(title).elidedText(self.node.name, Qt.ElideRight, 128))
        small = _font(12)
        p.setFont(small)
        p.setPen(QColor("#cee3ee" if self.active else "#506d83"))
        text = f"{self.count} 个信号   ·   {self.node.id}"
        p.drawText(QRectF(-69, 2, 142, 26), Qt.AlignVCenter,
                   QFontMetricsF(small).elidedText(text, Qt.ElideRight, 140))


def _port(point, vector):
    return point + vector / max(abs(vector.x()) / 85, abs(vector.y()) / 40, 1e-8)


class _Wire:
    def __init__(self, scene, index, link, start, end, lane):
        self.start, self.end, self.lane = start, end, lane
        start.wires.append(self)
        if end is not start:
            end.wires.append(self)
        ink = QColor("#5b809c")
        self.path = scene.addPath(QPainterPath(), QPen(ink, 2))
        self.arrow = scene.addPolygon(QPolygonF(), QPen(Qt.NoPen), ink)
        font = _font(12)
        self.text = scene.addSimpleText(QFontMetricsF(font).elidedText(link.label, Qt.ElideRight, 128), font)
        self.text.setBrush(QColor("#315a77"))
        self.bg = scene.addRect(self.text.boundingRect().adjusted(-4, -1, 4, 1),
                                QPen(Qt.NoPen), QColor("#f4f8fb"))
        self.bg.setVisible(bool(link.label))
        for z, item in enumerate((self.path, self.arrow, self.bg, self.text)):
            item.setData(0, index)
            item.setZValue(-5 + z)
            item.setCursor(Qt.PointingHandCursor)
            item.setToolTip(escape(link.label or "双击编辑连线"))
        self.update()

    def update(self):
        a, b = self.start.pos(), self.end.pos()
        if self.start is self.end:
            height = -83 - self.lane * 29
            path = QPainterPath(a + QPointF(-34, -40))
            path.lineTo(a + QPointF(-34, height))
            path.lineTo(a + QPointF(34, height))
            path.lineTo(a + QPointF(34, -40))
        else:
            delta = b - a
            length = max(1, hypot(delta.x(), delta.y()))
            shift = QPointF(-delta.y(), delta.x()) * (self.lane * 56 / length)
            control = (a + b) / 2 + shift
            path = QPainterPath(_port(a, control - a))
            path.quadTo(control, _port(b, control - b))
        tip = path.currentPosition()
        direction = tip - path.pointAtPercent(.98)
        back = direction * (11 / max(.0001, hypot(direction.x(), direction.y())))
        side = QPointF(-back.y(), back.x()) * .4
        self.path.setPath(path)
        self.arrow.setPolygon(QPolygonF([tip, tip - back + side, tip - back - side]))
        center = path.pointAtPercent(.5)
        self.text.setPos(center - self.text.boundingRect().center())
        self.bg.setPos(self.text.pos())


class Canvas(QGraphicsView):
    selected = Signal(str)
    moved = Signal(str, float, float)
    edit_device = Signal(str)
    add_at = Signal(float, float)
    edit_wire = Signal(int)
    zoom_changed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setAccessibleName("设备连接编辑区")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.cards = {}
        self.drag = None
        self.current = None
        self.auto_fit = True

    def populate(self, project):
        self.drag = self.current = None
        for old in self.cards.values():
            old.wires.clear()
        self.scene().clear()
        counts = {node.id: 0 for node in project.nodes}
        for signal in project.signals:
            counts[signal.node] += 1
        self.cards = {}
        for node in project.nodes:
            card = _Device(node, counts[node.id])
            self.scene().addItem(card)
            self.cards[node.id] = card
        lanes = {}
        for index, link in enumerate(project.links):
            pair = tuple(sorted((link.source, link.target)))
            lane = lanes.get(pair, 0)
            lanes[pair] = lane + 1
            if link.source > link.target:
                lane *= -1
            _Wire(self.scene(), index, link, self.cards[link.source], self.cards[link.target], lane)
        if not self.cards:
            tip = self.scene().addSimpleText("双击空白处添加第一台设备", _font(16, True))
            tip.setBrush(QColor("#526e86"))
            tip.setPos(-tip.boundingRect().center())
        self._expand_scene()
        if self.auto_fit:
            self.fit()

    def _expand_scene(self):
        bounds = self.scene().itemsBoundingRect()
        self.setSceneRect(bounds.adjusted(-6000, -6000, 6000, 6000))

    def select(self, key, *, reveal=False):
        if self.current:
            self.current.active = False
            self.current.update()
        self.current = self.cards.get(key)
        if self.current:
            self.current.active = True
            self.current.update()
            if reveal:
                self.ensureVisible(self.current, 6, 6)

    def fit(self):
        self.auto_fit = True
        bounds = self.scene().itemsBoundingRect().adjusted(-28, -28, 28, 28)
        scale = min(self.viewport().width() / bounds.width(),
                    self.viewport().height() / bounds.height(), 1.25 if self.cards else 1)
        self._scale(max(scale, .0001))
        self.centerOn(bounds.center())

    def _scale(self, value):
        factor = value / self.transform().m11()
        self.scale(factor, factor)
        self.zoom_changed.emit(round(value * 100))

    def zoom(self, factor):
        self.auto_fit = False
        scale = self.transform().m11()
        self._scale(max(min(.06, scale), min(4, scale * factor)))

    def drawBackground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        area = self.viewport().rect()
        painter.fillRect(area, QColor("#f4f8fb"))
        painter.setPen(QPen(QColor("#d1dfec"), 1.5, Qt.SolidLine, Qt.RoundCap))
        for x in range(10, area.width(), 22):
            painter.drawPoints([QPointF(x, y) for y in range(10, area.height(), 22)])
        painter.restore()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit:
            self.fit()

    def wheelEvent(self, event):
        self.zoom(1.2 ** max(-4, min(4, event.angleDelta().y() / 120)))
        event.accept()

    def mousePressEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if event.button() == Qt.LeftButton and isinstance(item, _Device):
            self.drag = item
            self.start_pos = item.pos()
            self.offset = item.pos() - self.mapToScene(event.position().toPoint())
            self.selected.emit(item.node.id)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag and event.buttons() & Qt.LeftButton:
            self.auto_fit = False
            self.drag.setPos(self.mapToScene(event.position().toPoint()) + self.offset)
            for wire in self.drag.wires:
                wire.update()
            event.accept()
            return
        if event.buttons() & Qt.LeftButton:
            self.auto_fit = False
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.drag and event.button() == Qt.LeftButton:
            item = self.drag
            self.drag = None
            if item.pos() != self.start_pos:
                self._expand_scene()
                self.moved.emit(item.node.id, item.x(), item.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        self.drag = None
        item = self.itemAt(event.position().toPoint())
        pos = self.mapToScene(event.position().toPoint())
        if isinstance(item, _Device):
            callback, args = self.edit_device.emit, (item.node.id,)
        elif item and item.data(0) is not None:
            callback, args = self.edit_wire.emit, (item.data(0),)
        else:
            callback, args = self.add_at.emit, (pos.x(), pos.y())
        QTimer.singleShot(0, self, lambda: callback(*args))
        event.accept()
