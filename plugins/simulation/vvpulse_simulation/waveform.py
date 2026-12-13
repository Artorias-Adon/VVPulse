"""Interactive time-domain traces. Only the display is reduced to screen resolution."""

from bisect import bisect_left, bisect_right
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QWidget


def visible_indices(times, values, pixels: int):
    """Retain each occupied pixel's endpoints and both extrema, in timestamp order."""
    if len(times) <= 4 * pixels:
        return range(len(times))
    result = []
    first, duration = times[0], times[-1] - times[0]
    start = 0
    for pixel in range(1, pixels + 1):
        # The first time at or beyond the next pixel boundary starts its own bucket.
        next_ns = first + (duration * pixel + pixels - 1) // pixels
        end = len(times) if pixel == pixels else bisect_left(times, next_ns, start)
        if end - start <= 4:
            result.extend(range(start, end))
        else:
            indexes = range(start, end)
            trough = min(indexes, key=values.__getitem__)
            peak = max(indexes, key=values.__getitem__)
            result.extend(sorted({start, trough, peak, end - 1}))
        start = end
    return result


class Plot(QWidget):
    picked = Signal(int)
    help = "左键选 A，右键选 B，滚轮缩放，拖动平移，双击复位。"

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CrossCursor)
        self.setToolTip(self.help)
        self.setMinimumSize(440, 185)
        self.cache = OrderedDict()
        self.times = ()
        self.time_window = None
        self.selected = 0
        self.second = None
        self.drag = None

    def bind(self, key, times, series, unit, *, held=None, reset=False):
        # A probe change keeps the record, both cursors and the visible time span.
        if reset or times is not self.times:
            self.cache.clear()
            self.times = times
            self.time_window = times[0], times[-1]
            self.selected = len(times) - 1
            self.second = None
        self.key, self.series, self.unit, self.held = key, series, unit, held
        self.update()

    def area(self):
        return QRectF(self.rect()).adjusted(110, 56, -44, -36)

    def set_window(self, start, duration):
        first, last = self.times[0], self.times[-1]
        duration = max(1, min(round(duration), last - first))
        start = max(first, min(round(start), last - duration))
        self.time_window = start, start + duration
        self.update()

    def locate(self, row):
        if self.time_window and 0 <= row < len(self.times) and row != self.selected:
            self.selected = row
            begin, end = self.time_window
            if not begin <= self.times[row] <= end:
                self.set_window(self.times[row] - (end - begin) // 2, end - begin)
            self.update()

    def fraction(self, x):
        return min(1.0, max(0.0, (x - self.area().left()) / self.area().width()))

    def nearest(self, x):
        left, right = self.time_window
        ns = left + round(self.fraction(x) * (right - left))
        i = min(bisect_left(self.times, ns), len(self.times) - 1)
        return i - 1 if i and ns - self.times[i - 1] < self.times[i] - ns else i

    def zoom(self, x, factor):
        left, right = self.time_window
        width = max(1, min(round((right - left) * factor), self.times[-1] - self.times[0]))
        self.set_window(left + round((right - left - width) * self.fraction(x)), width)

    def wheelEvent(self, event):
        if self.time_window and self.area().contains(event.position()):
            steps = max(-6, min(6, event.angleDelta().y() / 120))
            self.zoom(event.position().x(), 0.65 ** steps)
            event.accept()

    def mousePressEvent(self, event):
        if not self.time_window or not self.area().contains(event.position()):
            return
        if event.button() == Qt.RightButton:
            self.second = self.nearest(event.position().x())
            self.update()
        elif event.button() == Qt.LeftButton:
            self.drag = (event.position().x(), self.time_window)

    def mouseMoveEvent(self, event):
        if self.drag:
            x, (start, end) = self.drag
            offset = round((x - event.position().x()) / self.area().width() * (end - start))
            self.set_window(start + offset, end - start)

    def mouseReleaseEvent(self, event):
        if self.drag and event.button() == Qt.LeftButton:
            if abs(self.drag[0] - event.position().x()) < 3:
                index = self.nearest(event.position().x())
                self.locate(index)
                self.picked.emit(index)
            self.drag = None

    def mouseDoubleClickEvent(self, event):
        if self.time_window:
            self.drag = None
            self.time_window = self.times[0], self.times[-1]
            self.second = None
            self.update()

    def curves(self, width):
        key = self.key, width, self.time_window
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        start, stop = self.time_window
        # Interpolate only the two clipped boundaries for display, never the readings.
        first, last = bisect_right(self.times, start), bisect_left(self.times, stop)
        times = (start, *self.times[first:last], stop)

        def edge(values, left, t, held):
            delta = self.times[left + 1] - self.times[left]
            weight = (t - self.times[left]) / delta
            if held and weight != 1:
                return values[left]
            return (1 - weight) * values[left] + weight * values[left + 1]

        columns = []
        for i, (_, values) in enumerate(self.series):
            held = i == self.held
            columns.append((edge(values, first - 1, start, held), *values[first:last],
                            edge(values, last - 1, stop, held)))
        lo = min(map(min, columns))
        hi = max(map(max, columns))
        scale = max(abs(lo), abs(hi)) or 1.0
        span = hi / scale - lo / scale
        paths = []
        for i, values in enumerate(columns):
            path = QPainterPath()
            for index in visible_indices(times, values, width):
                x = (times[index] - start) / (stop - start)
                y = (hi / scale - values[index] / scale) / span if span else 0.5
                if index == 0:
                    path.moveTo(x, y)
                else:
                    if i == self.held:
                        path.lineTo(x, path.currentPosition().y())
                    path.lineTo(x, y)
            paths.append(path)
        self.cache[key] = lo, hi, paths
        if len(self.cache) > 8:
            self.cache.popitem(last=False)
        return self.cache[key]

    def readout(self, compact=False):
        times = self.times
        values = self.series[0][1]
        a, b = self.selected, self.second
        text = f"A  #{a + 1:,}   {values[a]:.7g} {self.unit}"
        if b is not None:
            dt = (times[b] - times[a]) / 1e9
            delta = f"Δt  {dt:.9g} s     Δ值  {values[b] - values[a]:.7g} {self.unit}"
            if compact:
                return "B−A  " + delta.replace("     ", "  ")
            text += f"     B  #{b + 1:,}   {values[b]:.7g} {self.unit}     " + delta
        return text

    def paintEvent(self, event):
        area = self.area()
        if not self.time_window or area.isEmpty():
            return
        lo, hi, paths = self.curves(max(1, round(area.width() * self.devicePixelRatioF())))
        start, stop = self.time_window
        duration = stop - start
        colors = ("#50ead0", "#ffca77", "#92bfff")
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), QColor("#112e45"))
            for tick in range(5):
                fraction = tick / 4
                x = area.left() + fraction * area.width()
                y = area.top() + fraction * area.height()
                p.setPen(QColor("#325168"))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                p.setPen(QColor("#c0d4e2"))
                value = (1 - fraction) * hi + fraction * lo
                if lo != hi or tick == 2:
                    p.drawText(QRectF(3, y - 10, 95, 20), Qt.AlignRight | Qt.AlignVCenter,
                               f"{value:.5g}")
                if not tick % 2 or self.width() > 575:
                    p.drawText(QRectF(x - 42, area.bottom() + 6, 84, 22), Qt.AlignCenter,
                               f"{fraction * duration / 1e9:.5g}")
            p.drawText(QPointF(5, area.bottom() + 22), "相对时间 / s")
            p.drawText(QPointF(14, 21), self.unit)
            transform = QTransform.fromTranslate(area.left(), area.top())
            transform.scale(area.width(), area.height())
            for i, path in enumerate(paths):
                p.setPen(QPen(QColor(colors[i]), 1.6, Qt.DashLine if i == 1 else Qt.SolidLine))
                p.drawText(88 + i * 102, 21, "━  " + self.series[i][0])
                p.drawPath(transform.map(path))
            p.setPen(QColor("#e8f3fa"))
            if self.width() > 660:
                p.drawText(QRectF(390, 3, self.width() - 413, 24), Qt.AlignRight | Qt.AlignVCenter,
                           f"窗口起始  {(start - self.times[0]) / 1e9:.9f} s")
            full = self.readout()
            available = self.width() - 28
            text = self.readout(compact=True) if p.fontMetrics().horizontalAdvance(full) > available else full
            # A large system font and long exponents can exceed even the compact width.
            p.save()
            p.translate(14, 43)
            p.scale(min(1.0, available / max(1, p.fontMetrics().horizontalAdvance(text))), 1.0)
            p.drawText(QPointF(0, 0), text)
            p.restore()
            for row, color in ((self.selected, "#e8f3fa"), (self.second, "#f9c386")):
                if row is not None and start <= self.times[row] <= stop:
                    x = area.left() + (self.times[row] - start) / duration * area.width()
                    p.setPen(QPen(QColor(color), 1, Qt.DotLine))
                    p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
