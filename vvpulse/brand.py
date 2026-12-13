"""Small, resolution-independent Studio marks and controls."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


def _pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def logo(size=48, *, light=False):
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(size / 48, size / 48)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ffab49"))
        painter.drawChord(QRectF(18, 5, 23, 23), 0, 180 * 16)
        painter.setPen(_pen("#5bdace" if light else "#008f86", 4))
        painter.drawPolyline(QPolygonF([
            QPointF(3, 18), QPointF(7, 18), QPointF(15, 39),
            QPointF(23, 18),
        ]))
        painter.setPen(_pen("#f7faff" if light else "#162f51", 4))
        painter.drawPolyline(QPolygonF([
            QPointF(23, 18), QPointF(31, 39), QPointF(39, 18),
            QPointF(45, 18),
        ]))
    return pixmap


def icon(symbol, color="#35506c"):
    pixmap = QPixmap(48, 48)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(_pen(color, 1.75))
        if symbol == "open":
            p.drawPolyline(QPolygonF([
                QPointF(x, y) for x, y in
                [(3, 19), (3, 5), (9, 5), (11, 7), (20, 7), (20, 10)]
            ]))
            p.drawPolygon(QPolygonF([
                QPointF(x, y) for x, y in [(3, 19), (6, 10), (22, 10), (19, 19)]
            ]))
        elif symbol == "plugins":
            for x, y in [(4, 4), (4, 14), (14, 14)]:
                p.drawRoundedRect(QRectF(x, y, 6, 6), 1, 1)
            p.drawLine(14, 7, 20, 7)
            p.drawLine(17, 4, 17, 10)
        elif symbol == "fit":
            for _ in range(4):
                p.drawLine(4, 4, 4, 9)
                p.drawLine(4, 4, 9, 4)
                p.translate(24, 0)
                p.rotate(90)
        elif symbol in {"plus", "minus"}:
            p.drawLine(5, 12, 19, 12)
            if symbol == "plus":
                p.drawLine(12, 5, 12, 19)
        elif symbol == "scope":
            p.drawPolyline(QPolygonF([
                QPointF(x, y) for x, y in
                [(2, 12), (7, 12), (10, 5), (14, 19), (17, 12), (22, 12)]
            ]))
    return QIcon(pixmap)
