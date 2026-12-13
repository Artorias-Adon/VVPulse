"""Read-only connection map. Coordinates are the centers of device cards."""

from html import escape
from math import atan2, cos, sin

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QGraphicsItem, QGraphicsScene, QGraphicsView, QWidget,
)

CARD = QRectF(-85, -40, 170, 80)


def _dots(p, rect):
    p.fillRect(rect, QColor("#f5f8fb"))
    p.setPen(QPen(QColor("#d7e1ec"), 1.6, Qt.SolidLine, Qt.RoundCap))
    for x in range(12, rect.right() + 1, 22):
        p.drawPoints([QPointF(x, y) for y in range(12, rect.bottom() + 1, 22)])


class Canvas(QWidget):
    def paintEvent(self, event):
        with QPainter(self) as painter:
            _dots(painter, self.rect())


def _font(size, bold=False):
    font = QFont(QApplication.font())
    font.setPixelSize(size)
    font.setBold(bold)
    return font


class _Card(QGraphicsItem):
    def __init__(self, node, count, view):
        super().__init__()
        self.setPos(node.x, node.y)
        self.setCursor(Qt.PointingHandCursor)
        self.setAcceptHoverEvents(True)
        self.node, self.count, self.view = node, count, view
        self.active = self.hovered = False
        self.setToolTip(escape(f"{node.name}\n{node.id} · {node.kind}"))

    def boundingRect(self):
        return CARD.adjusted(-3, -3, 3, 5)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.view.node_clicked.emit(self.node.id)
            event.accept()
        else:
            event.ignore()

    def hoverEnterEvent(self, event):
        self.hovered = True
        self.update()

    def hoverLeaveEvent(self, event):
        self.hovered = False
        self.update()

    def paint(self, p, option, widget=None):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0e1b3650"))
        p.drawRoundedRect(CARD.translated(0, 2), 10, 10)
        p.setBrush(QColor("#143b59" if self.active else "#ffffff"))
        outline = "#0a9a90" if self.active or self.hovered else "#bccddb"
        p.setPen(QPen(QColor(outline), 2 if self.active else 1.2))
        p.drawRoundedRect(CARD, 10, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#59dfca" if self.active else "#008c80"))
        p.drawRoundedRect(QRectF(-69, -23, 4, 18), 2, 2)
        title = _font(15, True)
        p.setFont(title)
        p.setPen(QColor("#ffffff" if self.active else "#163451"))
        p.drawText(QRectF(-56, -28, 129, 27), Qt.AlignVCenter,
                   QFontMetricsF(title).elidedText(self.node.name, Qt.ElideRight, 127))
        small = _font(12)
        p.setFont(small)
        p.setPen(QColor("#c4dee9" if self.active else "#536b83"))
        text = f"{self.count} 个信号  ·  {self.node.kind}"
        p.drawText(QRectF(-69, 3, 140, 25), Qt.AlignVCenter,
                   QFontMetricsF(small).elidedText(text, Qt.ElideRight, 139))


def _port(a, b):
    dx, dy = b.x() - a.x(), b.y() - a.y()
    return a + (b - a) / max(abs(dx) / 85, abs(dy) / 40, 1e-9)


def _connect(scene, source, target, label):
    a, b = source.pos(), target.pos()
    start, stop = _port(a, b), _port(b, a)
    ink = QColor("#6287a4")
    if source is target:
        points = [a + QPointF(x, y) for x, y in
                  [(32, -40), (32, -77), (-32, -77), (-32, -40)]]
        mid = a + QPointF(0, -77)
    else:
        points = [start, stop]
        mid = (start + stop) / 2
    for start, stop in zip(points, points[1:]):
        edge = scene.addLine(start.x(), start.y(), stop.x(), stop.y(), QPen(ink, 2))
        edge.setZValue(-3)
    angle = atan2(stop.y() - start.y(), stop.x() - start.x())
    arrow = scene.addPolygon(QPolygonF([
        stop, *(stop - QPointF(cos(angle + d), sin(angle + d)) * 11 for d in (-.4, .4))
    ]), QPen(Qt.NoPen), ink)
    arrow.setZValue(-2)
    if label:
        font = _font(12)
        text = scene.addSimpleText(QFontMetricsF(font).elidedText(label, Qt.ElideRight, 124), font)
        text.setBrush(QColor("#395974"))
        text.setPos(mid - text.boundingRect().center())
        text.setToolTip(escape(label))
        text.setZValue(-.5)
        bg = scene.addRect(text.sceneBoundingRect().adjusted(-4, -1, 4, 1),
                           QPen(Qt.NoPen), QColor("#f5f8fb"))
        bg.setZValue(-1)


class Diagram(QGraphicsView):
    node_clicked = Signal(str)
    zoom_changed = Signal(int)

    def __init__(self, runtime, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setAccessibleName("设备连接图")
        self.auto_fit = True
        self.cards = {}
        self.current = None
        for node in runtime.project.nodes:
            card = _Card(node, len(runtime.signals_for(node.id)), self)
            self.cards[node.id] = card
            self.scene().addItem(card)
        for link in runtime.project.links:
            _connect(self.scene(), self.cards[link.source], self.cards[link.target], link.label)
        self.bounds = self.scene().itemsBoundingRect().adjusted(-28, -28, 28, 28)
        self.setSceneRect(self.bounds.adjusted(-4000, -4000, 4000, 4000))

    def drawBackground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        _dots(painter, self.viewport().rect())
        painter.restore()

    def select(self, node_id):
        if self.current:
            self.current.active = False
            self.current.update()
        self.current = self.cards[node_id]
        self.current.active = True
        self.current.update()
        self.ensureVisible(self.current, 8, 8)

    def fit(self):
        self.auto_fit = True
        scale = min(self.viewport().width() / self.bounds.width(),
                    self.viewport().height() / self.bounds.height(), 1.35)
        self._scale_to(max(scale, .0001))
        self.centerOn(self.bounds.center())

    def _scale_to(self, scale):
        factor = scale / self.transform().m11()
        self.scale(factor, factor)
        self.zoom_changed.emit(round(scale * 100))

    def zoom(self, factor):
        self.auto_fit = False
        current = self.transform().m11()
        self._scale_to(min(4, max(min(.08, current), current * factor)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit:
            self.fit()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.zoom(1.2 ** max(-4, min(4, delta / 120)))
        event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.auto_fit = False
        super().mouseMoveEvent(event)
