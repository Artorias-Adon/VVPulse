"""Read-only connection map. Coordinates are the centers of device cards."""

from html import escape
from math import atan2, cos, sin

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QGraphicsItem, QGraphicsScene, QGraphicsView, QWidget,
)

CARD = QRectF(-85, -40, 170, 80)
SOURCE_TAGS = {"simulation_synthetic": "合成", "simulation": "仿真"}


def _draw_dots(p, rect):
    p.fillRect(rect, QColor("#f5f8fb"))
    p.setPen(QPen(QColor("#d7e1ec"), 1.6, Qt.SolidLine, Qt.RoundCap))
    for x in range(12, rect.right() + 1, 22):
        p.drawPoints([QPointF(x, y) for y in range(12, rect.bottom() + 1, 22)])


def _dots(owner, p, rect):
    # Keep tile edges on native pixels even at 125%, 150%, etc. On an
    # uncommon fractional scale, draw directly instead of stretching a tile.
    ratio = p.device().devicePixelRatioF()
    cache = getattr(owner, "_dot_cache", None)
    key = (ratio, p.testRenderHint(QPainter.Antialiasing))
    if not cache or cache[0] != key:
        side = next((n for n in (22, 44, 88, 176, 352) if (n * ratio).is_integer()), None)
        if side is None:
            _draw_dots(p, rect)
            return
        pixels = round(side * ratio)
        tile = QPixmap(pixels, pixels)
        tile.setDevicePixelRatio(ratio)
        with QPainter(tile) as painter:
            painter.setRenderHint(QPainter.Antialiasing, key[1])
            _draw_dots(painter, QRectF(0, 0, side, side).toRect())
        cache = owner._dot_cache = (key, tile)
    p.drawTiledPixmap(rect, cache[1])


class Canvas(QWidget):
    def paintEvent(self, event):
        with QPainter(self) as painter:
            _dots(self, painter, self.rect())


def _font(size, bold=False):
    font = QFont(QApplication.font())
    font.setPixelSize(size)
    font.setBold(bold)
    return font


def _symbol(p, kind, color):
    """Draw the built-in device marks, falling back to a plain accent."""
    p.save()
    p.translate(-61, -14)
    p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    kind = kind.casefold()
    if kind in ("交流", "ac"):
        p.drawEllipse(QPointF(0, 0), 10, 10)
        p.drawPolyline(QPolygonF([QPointF(x, 3 * sin(x * .52)) for x in range(-6, 7)]))
    elif kind in ("直流", "dc"):
        p.drawLine(-9, -3, 9, -3)
        for x in (-9, -2, 5):
            p.drawLine(x, 3, x + 4, 3)
    elif kind in ("变换器", "converter"):
        p.drawRoundedRect(QRectF(-9, -9, 18, 18), 2, 2)
        p.drawLine(-8, 8, 8, -8)
        p.drawLine(-6, -4, -2, -4)
        p.drawLine(2, 4, 6, 4)
    elif kind in ("电网", "grid"):
        p.drawLine(-7, 9, 0, -9)
        p.drawLine(7, 9, 0, -9)
        p.drawLine(-7, -4, 7, -4)
        p.drawLine(-9, 1, 9, 1)
        p.drawLine(-4, 5, 4, 5)
    elif kind in ("采集", "daq"):
        p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in
                                  [(-10, 1), (-6, 1), (-2, -8), (2, 8), (6, 1), (10, 1)]]))
    else:
        p.fillRect(QRectF(-8, -9, 4, 18), color)
        p.restore()
        return -56
    p.restore()
    return -44


class _Card(QGraphicsItem):
    def __init__(self, node, primary, view):
        super().__init__()
        self.setPos(node.x, node.y)
        self.setCursor(Qt.PointingHandCursor)
        self.setAcceptHoverEvents(True)
        self.node, self.primary, self.view = node, primary, view
        self.active = self.hovered = False
        self.reading = ""
        self.tag = ""
        self.warning = False
        self.refresh()

    def refresh(self):
        signal = self.primary
        sample = self.view.runtime.latest(signal.id) if signal else None
        detail = f"{self.node.name}\n{self.node.id} · {self.node.kind}"
        tag = SOURCE_TAGS.get(sample.quality, "") if sample else ""
        warning = sample is not None and sample.quality != "good" and not tag
        if signal is None:
            reading = "暂无信号"
        else:
            if sample is None:
                value = "未采样"
            else:
                value = str(sample.value) if isinstance(sample.value, bool) else f"{sample.value:.5g}"
            reading = (value + " " + signal.unit).rstrip()
            detail += f"\n{signal.name} · {signal.id}\n"
            detail += f"{sample.value} {signal.unit} · {sample.quality}" if sample else reading
        if (reading, warning, tag) != (self.reading, self.warning, self.tag):
            self.reading, self.warning, self.tag = reading, warning, tag
            self.update()
        self.setToolTip(escape(detail))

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
        x = _symbol(p, self.node.kind, QColor("#59dfca" if self.active else "#008c80"))
        end = 34 if self.tag else 73
        if self.tag:
            tag = QRectF(38, -23, 34, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#265777" if self.active else "#e8f3fa"))
            p.drawRoundedRect(tag, 4, 4)
            p.setPen(QColor("#ccecff" if self.active else "#336487"))
            p.setFont(_font(11))
            p.drawText(tag, Qt.AlignCenter, self.tag)
        title = _font(15, True)
        p.setFont(title)
        p.setPen(QColor("#ffffff" if self.active else "#163451"))
        p.drawText(QRectF(x, -28, end - x, 27), Qt.AlignVCenter,
                   QFontMetricsF(title).elidedText(self.node.name, Qt.ElideRight, end - x - 2))
        small = _font(12)
        number = _font(13, True)
        right = 56 if self.warning else 70
        width = min(95, QFontMetricsF(number).horizontalAdvance(self.reading) + 2)
        if self.primary:
            p.setFont(small)
            p.setPen(QColor("#c4dee9" if self.active else "#536b83"))
            available = right - width + 63
            p.drawText(QRectF(-69, 3, available, 25), Qt.AlignVCenter,
                       QFontMetricsF(small).elidedText(self.primary.name, Qt.ElideRight, available))
            p.setPen(QColor("#e8fafc" if self.active else "#1b4661"))
            p.setFont(number)
            p.drawText(QRectF(right - width, 3, width, 25), Qt.AlignRight | Qt.AlignVCenter,
                       QFontMetricsF(number).elidedText(self.reading, Qt.ElideRight, width))
            if self.warning:
                p.setPen(QColor("#ffd285" if self.active else "#af5400"))
                p.drawText(QRectF(58, 3, 15, 25), Qt.AlignCenter, "!")
            return
        p.setFont(small)
        p.setPen(QColor("#c4dee9" if self.active else "#536b83"))
        p.drawText(QRectF(-69, 3, 140, 25), Qt.AlignVCenter, self.reading)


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
        self.runtime = runtime
        self.primary_cards = {}
        self.current = None
        for node in runtime.project.nodes:
            group = runtime.signals_for(node.id)
            card = _Card(node, group[0] if group else None, self)
            self.cards[node.id] = card
            if group:
                self.primary_cards[group[0].id] = card
            self.scene().addItem(card)
        for link in runtime.project.links:
            _connect(self.scene(), self.cards[link.source], self.cards[link.target], link.label)
        self.bounds = self.scene().itemsBoundingRect().adjusted(-28, -28, 28, 28)
        self.setSceneRect(self.bounds.adjusted(-4000, -4000, 4000, 4000))

    def refresh(self, changes):
        for key in changes & self.primary_cards.keys():
            self.primary_cards[key].refresh()

    def drawBackground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        _dots(self, painter, self.viewport().rect())
        painter.restore()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        # The grid is anchored to the viewport, not the moving scene.
        self.viewport().update()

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
