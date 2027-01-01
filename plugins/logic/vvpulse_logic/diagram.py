"""Layered view of a draft. Only the drawing changes during zoom and selection."""

from collections import defaultdict, deque
from html import escape

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsScene, QGraphicsView


OPS = {
    "input": "输入", "const": "常量", "add": "加法", "sub": "减法", "mul": "乘法",
    "div": "除法", "delay": "延时", "clamp": "限幅",
}
_SYMBOLS = {"add": "+", "sub": "−", "mul": "×", "div": "÷"}
_WIDTH, _HEIGHT = 146, 82
_X, _Y = 202, 113
_OVERVIEW_LIMIT = 128
_NEIGHBORS = 32


def expression(node):
    op = node["op"]
    if op == "input":
        return "外部输入"
    if op == "const":
        return str(node["value"])
    args = node["args"]
    if op == "delay":
        return f"上一拍 {args[0]}  ·  初值 {node['initial']}"
    if op == "clamp":
        return f"限制 {args[0]} 到 [{node['min']}, {node['max']}]"
    return f"{args[0]} {_SYMBOLS[op]} {args[1]}"


def _layout(nodes, outputs):
    """Use only same-tick edges for depth. Keep sources close to their first user."""
    children = defaultdict(list)
    depth = dict.fromkeys(nodes, 0)
    count = {}
    for key, node in nodes.items():
        args = () if node["op"] == "delay" else node.get("args", ())
        count[key] = 0
        for arg in args:
            if arg in nodes:
                children[arg].append(key)
                count[key] += 1
    sources = [key for key in nodes if count[key] == 0]
    queue = deque(sources)
    while queue:
        key = queue.popleft()
        for child in children[key]:
            depth[child] = max(depth[key] + 1, depth[child])
            count[child] -= 1
            if not count[child]:
                queue.append(child)
    for key in sources:
        if children[key]:
            depth[key] = min(depth[child] for child in children[key]) - 1

    columns = defaultdict(list)
    for key, level in depth.items():
        columns[level].append(key)
    row = {}
    positions = {}
    for level in sorted(columns, reverse=True):
        column = columns[level]

        def priority(key):
            indices = [row[child] for child in children[key] if child in row]
            return (sum(indices) / len(indices) if indices else 0, key not in outputs)

        column.sort(key=priority)
        for index, key in enumerate(column):
            row[key] = index - (len(column) - 1) / 2
            positions[key] = QPointF(level * _X, row[key] * _Y)
    return positions


def _font(size, bold=False):
    font = QFont(QApplication.font())
    font.setPixelSize(size)
    font.setBold(bold)
    return font


class _Card(QGraphicsItem):
    def __init__(self, node, unit, output, dark):
        super().__init__()
        self.dark = dark
        self.key = node["id"]
        self.active = False
        self.op = node["op"]
        self.description = expression(node)
        self.header = OPS[self.op] + ("   /   输出" if output else "")
        self.unit = unit
        self.color = ("#007b70" if output else "#97611b" if self.op == "delay" else
                      "#2865ae" if self.op == "input" else "#4b6179")
        if dark:
            self.color = ("#6fe0cb" if output else "#ffc378" if self.op == "delay" else
                          "#8fcbff" if self.op == "input" else "#b1c8dd")
        self.value = None
        self.setCursor(Qt.PointingHandCursor)
        self.show_value(None)

    def show_value(self, value):
        self.value = value
        suffix = f" {self.unit}" if self.unit and self.unit != "1" else ""
        self.reading = f"{value:.8g}{suffix}" if value is not None else self.description
        if value is None and self.op == "input":
            self.reading += suffix
        tip = f"{self.key} · {self.header}\n{self.description}"
        if value is not None:
            tip += f"\n{value}{suffix}"
        self.setToolTip(escape(tip))
        self.update()

    def boundingRect(self):
        return QRectF(-3, -3, _WIDTH + 6, _HEIGHT + 8)

    def paint(self, painter, option, widget=None):
        rect = QRectF(0, 0, _WIDTH, _HEIGHT)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#130e304d"))
        painter.drawRoundedRect(rect.translated(0, 3), 9, 9)
        border = "#4c6881" if self.dark else "#bdcede"
        painter.setPen(QPen(QColor("#078579" if self.active else border), 2.5 if self.active else 1))
        painter.setBrush(QColor("#153854" if self.active else "#20364b" if self.dark else "#ffffff"))
        painter.drawRoundedRect(rect, 9, 9)
        accent = "#80e4d1" if self.active else self.color
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(accent))
        painter.drawRoundedRect(QRectF(12, 11, 5, 12), 2, 2)
        painter.setPen(QColor(accent))
        painter.setFont(_font(12, True))
        painter.drawText(QRectF(23, 4, _WIDTH - 28, 25), Qt.AlignVCenter, self.header)
        for y, text, px, bold, color in (
            (27, self.key, 16, True, "#ffffff" if self.active or self.dark else "#153854"),
            (52, self.reading, 14, False, "#d8e9f5" if self.active or self.dark else "#345470"),
        ):
            font = _font(px, bold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRectF(12, y, _WIDTH - 24, 24), Qt.AlignVCenter,
                             QFontMetricsF(font).elidedText(text, Qt.ElideRight, _WIDTH - 24))


class Diagram(QGraphicsView):
    selected = Signal(str)
    edit_requested = Signal(str)
    add_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setAccessibleName("逻辑依赖图")
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setBackgroundBrush(QColor("#f1f6fa"))
        self.dark = False
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.cards = {}
        self._nodes = {}
        self._values = {}
        self._auto_fit = True
        self._active = None

    def set_dark(self, dark):
        if dark != self.dark:
            self.dark = dark
            self.setBackgroundBrush(QColor("#101c2b" if dark else "#f1f6fa"))
            self._draw(self._active)

    def load(self, graph, active):
        self._nodes = {name: {"id": name, "op": "input"} for name in graph["inputs"]}
        self._nodes.update((node["id"], node) for node in graph["nodes"])
        self._outputs = graph["output_units"]
        self._units = graph["input_units"] | self._outputs
        self._values = {}
        self._draw(active)

    def _draw(self, active):
        self._active = active
        nodes = self._nodes
        if len(nodes) > _OVERVIEW_LIMIT:
            key = active or next(iter(nodes))
            local = {key: nodes[key]}
            for source in nodes[key].get("args", ()):
                local[source] = nodes[source]
            for name, node in nodes.items():
                if key in node.get("args", ()):
                    local[name] = node
                    if len(local) >= _NEIGHBORS:
                        break
            nodes = local
        self.cards.clear()
        self.scene().clear()
        if nodes:
            positions = _layout(nodes, self._outputs)
            for key, node in nodes.items():
                item = _Card(node, self._units.get(key), key in self._outputs, self.dark)
                item.active = key == active
                item.setPos(positions[key])
                if key in self._values:
                    item.show_value(self._values[key])
                self.scene().addItem(item)
                self.cards[key] = item
            lane = max(point.y() for point in positions.values()) + _HEIGHT + 32
            for key, node in nodes.items():
                args = node.get("args", ())
                for i, source in enumerate(args):
                    if source not in positions:
                        continue
                    dy = _HEIGHT * (i + 1) / (len(args) + 1)
                    start = positions[source] + QPointF(_WIDTH, _HEIGHT / 2)
                    end = positions[key] + QPointF(0, dy)
                    delayed = node["op"] == "delay"
                    if self._wire(start, end, delayed, lane):
                        lane += 11
        bounds = self.scene().itemsBoundingRect().adjusted(-18, -18, 18, 18)
        self.setSceneRect(bounds)
        self.fit()
        self.viewport().update()

    def _wire(self, start, end, delayed, lane):
        color = QColor("#b7791d" if delayed else "#688ca7")
        pen = QPen(color, 2, Qt.DashLine if delayed else Qt.SolidLine)
        path = QPainterPath(start)
        dx = end.x() - start.x()
        around = dx <= 0 or dx > _X
        if around:
            path.lineTo(start.x() + 20, start.y())
            path.lineTo(start.x() + 20, lane)
            path.lineTo(end.x() - 20, lane)
            path.lineTo(end.x() - 20, end.y())
            path.lineTo(end)
        else:
            path.cubicTo(start + QPointF(dx / 2, 0), end - QPointF(dx / 2, 0), end)
        self.scene().addPath(path, pen).setZValue(-2)
        arrow = QPolygonF([end, end - QPointF(9, 5), end - QPointF(9, -5)])
        self.scene().addPolygon(arrow, QPen(Qt.NoPen), color).setZValue(-1)
        return around

    def select(self, name):
        if name == self._active:
            return
        if len(self._nodes) > _OVERVIEW_LIMIT:
            self._draw(name)
            return
        for key in (self._active, name):
            if key in self.cards:
                self.cards[key].active = key == name
                self.cards[key].update()
        self._active = name
        if name in self.cards:
            self.ensureVisible(self.cards[name], 12, 12)

    def set_values(self, values):
        self._values = values
        for key, card in self.cards.items():
            value = values.get(key)
            if value != card.value or (value == 0 and str(value) != str(card.value)):
                card.show_value(value)

    def fit(self):
        self._auto_fit = True
        self.resetTransform()
        if self.cards:
            self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)
            if self.transform().m11() > 1.2:
                self.resetTransform()
                self.scale(1.2, 1.2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._auto_fit:
            self.fit()

    def zoom(self, factor):
        scale = self.transform().m11()
        if scale * factor <= 3 and (factor > 1 or scale * factor >= 0.04):
            self._auto_fit = False
            self.scale(factor, factor)

    def wheelEvent(self, event):
        self.zoom(1.16 if event.angleDelta().y() > 0 else 1 / 1.16)
        event.accept()

    def mousePressEvent(self, event):
        card = self.itemAt(event.position().toPoint())
        if event.button() == Qt.LeftButton and isinstance(card, _Card):
            self.selected.emit(card.key)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        card = self.itemAt(event.position().toPoint())
        if event.button() == Qt.LeftButton:
            if isinstance(card, _Card):
                self.edit_requested.emit(card.key)
            else:
                self.add_requested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def drawForeground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        area = self.viewport().rect()
        if not self.cards:
            painter.setPen(QColor("#e2edf5" if self.dark else "#244866"))
            painter.setFont(_font(18, True))
            painter.drawText(area.translated(0, -24), Qt.AlignCenter, "从输入端开始构图")
            painter.setFont(_font(13))
            painter.setPen(QColor("#b5c9db" if self.dark else "#567189"))
            painter.drawText(area.translated(0, 8), Qt.AlignCenter, "添加输入和运算节点，再将结果设为输出")
            painter.drawText(area.translated(0, 31), Qt.AlignCenter, "也可打开已有的 .logic.json 文件")
        elif len(self._nodes) > _OVERVIEW_LIMIT:
            painter.setFont(_font(12))
            painter.setPen(QColor("#b5c9db" if self.dark else "#39556d"))
            painter.drawText(area.adjusted(8, 4, -8, -4), Qt.AlignTop,
                             f"仅显示所选节点及相邻节点，最多 {_NEIGHBORS} 项")
        painter.restore()
