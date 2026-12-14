"""Local graphical schematic editor. Imported only by the optional simulation plugin."""

from dataclasses import replace
from html import escape
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QKeySequence, QPainter, QPainterPath, QPainterPathStroker,
    QPen, QPolygonF, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from .circuit import Probe
from .schematic_model import Diagram, History, KINDS, UNITS, numbered, parse_quantity, quantity

STYLE = """
QDialog#sheet, QDialog#fields { background: white; }
QFrame#top { background: #132e49; }
QFrame#rail { background: white; border-left: 1px solid #d9e2eb; }
QLabel { color: #173651; font-size: 13px; background: transparent; }
QLabel#title {color: white; font-weight: 600; font-size: 17px;}
QLabel#note {color: #46637e;}
QLabel#ok {color: #00776e; font-weight: 600;}
QLabel#error {color: #a15014;}
QPushButton {
  background: white; color: #254b68; padding: 5px 9px; font-size: 13px;
  border: 1px solid #cbd9e4; border-radius: 5px; min-height: 19px;
}
QPushButton#dark {color: #f3faff; background: #203f5c; border-color: #4a6c87;}
QPushButton#dark:hover {background: #345d7b;}
QPushButton:hover {background: #f2fbff; border-color: #709cba;}
QPushButton:checked, QPushButton#go {color: white; background: #007f75; border-color: #00756b;}
QPushButton#go:hover {background: #006c65;}
QPushButton:disabled {color: #8ea3b7; border-color: #e0e8ee; background: #f7f9fb;}
QComboBox, QLineEdit, QListWidget {
  background: white; color: #1d3a54; border: 1px solid #cfdeea;
  border-radius: 5px; font-size: 13px; padding: 5px;
  selection-background-color: #dcf4f0; selection-color: #006b62;
}
QComboBox QAbstractItemView {background: white; color: #1d3a54;}
QListWidget::item {padding: 6px 2px; border-bottom: 1px solid #e2edf4;}
"""

TOOLS = {"ground": "参考地", "label": "节点名", "voltage": "电压探针", "current": "电流探针"}
HINTS = {
    "ground": "点击端子标记唯一参考地，重新选择可移动参考地",
    "label": "点击端子为该电气节点命名，清空名称可解除命名",
    "voltage": "按正、负顺序点击两个不同电气节点的端子",
    "current": "点击元件添加电流探针，正方向为 p → n",
    "select": "点击两个端子连线，拖动元件摆放，双击编辑",
    "wire": "点击目标端子完成连线，右键或 Esc 取消",
}


def _label(text="", kind=""):
    label = QLabel()
    label.setObjectName(kind)
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    return label


def _button(text, action, *, name="", key=None):
    btn = QPushButton(text)
    btn.setAutoDefault(False)
    btn.setObjectName(name)
    btn.setCursor(Qt.PointingHandCursor)
    btn.clicked.connect(lambda: action())
    if key:
        btn.setShortcut(QKeySequence(key))
        btn.setToolTip(QKeySequence(key).toString(QKeySequence.NativeText))
    return btn


def _row(parent=None, margin=0):
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(margin, 0, margin, 0)
    layout.setSpacing(6)
    return layout


def _ask(parent, message, choices=()):
    box = QMessageBox(parent)
    box.setWindowTitle("电气原理图")
    box.setTextFormat(Qt.PlainText)
    box.setText(message)
    buttons = [box.addButton(text, QMessageBox.ActionRole) for text in choices]
    cancel = box.addButton("取消" if choices else "关闭", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return next((name for name, btn in zip(choices, buttons) if btn == box.clickedButton()), None)


def _position(x, y):
    return QPointF(round(x / 10) * 10, round(y / 10) * 10)


def _axis(part):
    return (QPointF(1, 0), QPointF(0, 1), QPointF(-1, 0), QPointF(0, -1))[part.turns]


def _terminals(part):
    center = QPointF(part.x, part.y)
    direction = _axis(part)
    return [(pin, center + direction * (72 * sign), direction * sign)
            for sign, pin in zip((-1, 1), part.pins)]


def _wire(start, end, lane):
    a, av = start
    b, bv = end
    u, v = a + av * 20, b + bv * 20
    path = QPainterPath(a)
    path.lineTo(u)
    if av.x() and bv.x():
        if av.x() == bv.x():
            x = max(u.x(), v.x()) if av.x() > 0 else min(u.x(), v.x())
            x += av.x() * (lane if u.x() != v.x() else 0)
            path.lineTo(x, u.y())
            path.lineTo(x, v.y())
        elif (v.x() - u.x()) * av.x() >= 0:
            x = (u.x() + v.x()) / 2
            path.lineTo(x, u.y())
            path.lineTo(x, v.y())
        else:
            y = max(u.y(), v.y()) + 66 + lane
            path.lineTo(u.x(), y)
            path.lineTo(v.x(), y)
    elif av.y() and bv.y():
        if av.y() == bv.y():
            y = max(u.y(), v.y()) if av.y() > 0 else min(u.y(), v.y())
            y += av.y() * (lane if u.y() != v.y() else 0)
            path.lineTo(u.x(), y)
            path.lineTo(v.x(), y)
        elif (v.y() - u.y()) * av.y() >= 0:
            y = (u.y() + v.y()) / 2
            path.lineTo(u.x(), y)
            path.lineTo(v.x(), y)
        else:
            x = max(u.x(), v.x()) + 88 + lane
            path.lineTo(x, u.y())
            path.lineTo(x, v.y())
    else:
        path.lineTo(v.x(), u.y()) if av.x() else path.lineTo(u.x(), v.y())
    path.lineTo(v)
    path.lineTo(b)
    return path


def _symbol(p, kind, vertical):
    """Draw at the origin in local part coordinates. Positive pin on the left."""
    radius = {"V": 19, "I": 19, "R": 30, "C": 6, "L": 32, "S": 22}[kind]
    p.drawLine(-72, 0, -radius, 0)
    p.drawLine(radius, 0, 72, 0)
    if kind == "R":
        p.drawRect(-30, -10, 60, 20)
    elif kind == "C":
        p.drawLine(-6, -19, -6, 19)
        p.drawLine(6, -19, 6, 19)
    elif kind == "L":
        path = QPainterPath(QPointF(-32, 0))
        for x in (-32, -16, 0, 16):
            path.cubicTo(x, -20, x + 16, -20, x + 16, 0)
        p.drawPath(path)
    elif kind == "S":
        p.drawEllipse(QPointF(-22, 0), 3, 3)
        p.drawEllipse(QPointF(22, 0), 3, 3)
        p.drawLine(-20, -1, 17, -16)
    else:
        p.drawEllipse(QPointF(), 19, 19)
        if kind == "V":
            p.drawLine(-13, 0, -5, 0)
            p.drawLine(-9, -4, -9, 4)
            if vertical:
                p.drawLine(9, -4, 9, 4)
            else:
                p.drawLine(5, 0, 13, 0)
        else:
            p.drawLine(-11, 0, 10, 0)
            p.drawPolyline(QPolygonF([QPointF(4, -5), QPointF(10, 0), QPointF(4, 5)]))


def _value(part):
    return part.channel if part.channel is not None else quantity(part.value, UNITS[part.kind])


def _draw(p, center, text, color, width=120, size=12, bold=False):
    font = QFont(QApplication.font())
    font.setBold(bold)
    font.setPixelSize(size)
    p.setFont(font)
    p.setPen(QColor(color))
    p.drawText(QRectF(center.x() - width / 2, center.y() - 11, width, 22), Qt.AlignCenter,
               QFontMetricsF(font).elidedText(text, Qt.ElideRight, width))


class Surface(QWidget):
    selected = Signal(object)
    operated = Signal(str, object)
    zoom_changed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setMinimumSize(360, 210)
        self.setAccessibleName("电气原理图画布")
        self.setFocusPolicy(Qt.ClickFocus)
        self.zoom = 1.0
        self.center = QPointF()
        self.mode = "select"
        self.first = None
        self.drag = None
        self.choice = None
        self.hover = None
        self.cursor_pos = QPointF()
        self.set_sheet(Diagram())

    def set_sheet(self, sheet):
        self.sheet = sheet
        self.drag = None
        self.nets = sheet.nets()
        self.joined = {pin for wire in sheet.wires for pin in wire}
        self._geometry(sheet.parts)
        self.hover = None
        self.update()

    def _geometry(self, parts):
        self.parts = parts
        self.terminals = {pin: (pos, direction)
                          for part in parts for pin, pos, direction in _terminals(part)}
        self.paths = [_wire(self.terminals[a], self.terminals[b], 8 * (index % 4))
                      for index, (a, b) in enumerate(self.sheet.wires)]

    def configure(self, mode):
        self.first = None
        self.mode = mode
        self.setCursor(Qt.CrossCursor if mode != "select" else Qt.ArrowCursor)
        self.update()

    def logical(self, pos):
        return self.center + (pos - QPointF(self.width() / 2, self.height() / 2)) / self.zoom

    def screen(self, point):
        return (QPointF(self.width() / 2, self.height() / 2) + (point - self.center) * self.zoom).toPoint()

    def scale_by(self, factor):
        self.zoom = max(min(.03, self.zoom), min(4, self.zoom * factor))
        self.zoom_changed.emit(round(self.zoom * 100))
        self.update()

    def fit(self):
        box = QRectF()
        for part in self.parts:
            rect = QRectF(-88, -130, 232, 260) if part.turns % 2 else QRectF(-115, -86, 230, 172)
            box = box.united(rect.translated(part.x, part.y))
        for path in self.paths:
            box = box.united(path.boundingRect().adjusted(-25, -25, 25, 25))
        self.center = box.center()
        self.zoom = min(1.35, self.width() / box.width(), self.height() / box.height()) if self.parts else 1
        self.zoom_changed.emit(round(self.zoom * 100))
        self.update()

    def _at(self, pos):
        for pin, (tip, _) in self.terminals.items():
            if (pos - tip).manhattanLength() < max(14, 11 / self.zoom):
                return ("pin", pin)
        for part in reversed(self.parts):
            w, h = (49, 58) if part.turns % 2 else (59, 52)
            if abs(pos.x() - part.x) <= w and abs(pos.y() - part.y) <= h:
                return ("part", part.id)
        stroke = QPainterPathStroker()
        stroke.setWidth(10 / self.zoom)
        for i in reversed(range(len(self.paths))):
            if stroke.createStroke(self.paths[i]).contains(pos):
                return ("wire", i)
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.operated.emit("cancel", None)
            return
        if event.button() != Qt.LeftButton:
            return
        pos = self.logical(event.position())
        hit = self._at(pos)
        if self.mode in KINDS:
            self.operated.emit("place", _position(pos.x(), pos.y()))
        elif self.mode == "current":
            if hit and hit[0] == "part":
                self.operated.emit("current", hit[1])
        elif hit and hit[0] == "pin":
            pin = hit[1]
            if self.mode in ("ground", "label"):
                self.operated.emit(self.mode, pin)
            elif self.first is None:
                self.first = pin
                self.operated.emit("first", pin)
            else:
                self.operated.emit("voltage" if self.mode == "voltage" else "wire", (self.first, pin))
        elif self.mode == "select" and self.first is None:
            self.selected.emit(hit)
            if hit and hit[0] == "part":
                part = self.sheet.part(hit[1])
                self.drag = (part, pos)
            elif hit is None:
                self.drag = (None, event.position())
        self.update()

    def mouseMoveEvent(self, event):
        pos = self.logical(event.position())
        self.cursor_pos = pos
        if self.drag and event.buttons() & Qt.LeftButton:
            part, origin = self.drag
            if part is None:
                self.center -= (event.position() - origin) / self.zoom
                self.drag = (None, event.position())
            else:
                delta = pos - origin
                x = min(1e6, max(-1e6, part.x + delta.x()))
                y = min(1e6, max(-1e6, part.y + delta.y()))
                target = _position(x, y)
                moved = replace(part, x=target.x(), y=target.y())
                self._geometry(tuple(moved if p.id == part.id else p for p in self.sheet.parts))
        else:
            self.hover = self._at(pos)
            tip = ""
            if self.hover and self.hover[0] == "pin":
                pin = self.hover[1]
                tip = f"{pin}  ·  {self.nets[pin]}"
            self.setToolTip(escape(tip))
            if self.mode == "select" and self.first is None:
                cursor = {"part": Qt.OpenHandCursor, "pin": Qt.CrossCursor, "wire": Qt.PointingHandCursor}
                self.setCursor(cursor.get(self.hover[0], Qt.ArrowCursor) if self.hover else Qt.ArrowCursor)
        self.update()

    def mouseReleaseEvent(self, event):
        if self.drag:
            part, _ = self.drag
            self.drag = None
            if part:
                moved = next(item for item in self.parts if item.id == part.id)
                if moved != part:
                    self.operated.emit("move", moved)

    def mouseDoubleClickEvent(self, event):
        hit = self._at(self.logical(event.position()))
        if self.mode == "select" and hit and hit[0] == "part":
            self.drag = None
            self.selected.emit(hit)
            self.operated.emit("edit", hit)

    def wheelEvent(self, event):
        before = self.logical(event.position())
        self.scale_by(1.17 ** max(-4, min(4, event.angleDelta().y() / 120)))
        self.center += before - self.logical(event.position())
        event.accept()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), QColor("#f5f9fc"))
            p.setPen(QPen(QColor("#d2e0ec"), 1.6, Qt.SolidLine, Qt.RoundCap))
            for x in range(10, self.width(), 20):
                p.drawPoints([QPointF(x, y) for y in range(10, self.height(), 20)])
            p.translate(self.width() / 2, self.height() / 2)
            p.scale(self.zoom, self.zoom)
            p.translate(-self.center)
            if not self.parts:
                _draw(p, self.center, "选择上方元件，再单击画布放置", "#476883", 350, 16, True)
            selected_net = self.nets.get(self.first)
            if self.choice and self.choice[0] in ("wire", "net"):
                selected_net = (self.nets[self.sheet.wires[self.choice[1]][0]]
                                if self.choice[0] == "wire" else self.nets[self.choice[1]])
            by_net = {}
            for index, path in enumerate(self.paths):
                name = self.nets[self.sheet.wires[index][0]]
                by_net.setdefault(name, []).append((index, path))
            for name, group in by_net.items():
                p.setPen(QPen(QColor("#f5f9fc"), 7))
                for _, path in group:
                    p.drawPath(path)
                for index, path in group:
                    active = self.choice == ("wire", index)
                    ink = "#f58b2b" if active else "#009184" if name == selected_net else "#426e91"
                    p.setPen(QPen(QColor(ink), 3 if active else 2))
                    p.drawPath(path)
            for part in self.parts:
                self._paint_part(p, part)
            self._paint_probes(p)
            if self.first in self.terminals:
                p.setPen(QPen(QColor("#008577"), 2, Qt.DashLine))
                p.drawLine(self.terminals[self.first][0], self.cursor_pos)

    def _paint_part(self, p, part):
        center = QPointF(part.x, part.y)
        selected = self.choice == ("part", part.id)
        vertical = part.turns % 2
        p.save()
        p.translate(center)
        p.rotate(90 * part.turns)
        if selected:
            p.setBrush(QColor("#def4ef"))
            p.setPen(QPen(QColor("#0c9488"), 1.4))
            p.drawRoundedRect(QRectF(-57, -48, 114, 96), 9, 9)
        p.setPen(QPen(QColor("#153e5b"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        _symbol(p, part.kind, vertical)
        p.restore()
        offset = QPointF(78, -10) if vertical else QPointF(0, -33)
        _draw(p, center + offset, part.id, "#123753", 103, 14, True)
        offset = QPointF(78, 12) if vertical else QPointF(0, 33)
        _draw(p, center + offset, _value(part), "#366882", 104, 12)
        for pin, tip, direction in _terminals(part):
            ink = "#008a7e" if pin in self.joined else "#c67227"
            hover = self.hover == ("pin", pin) or self.first == pin
            p.setBrush(QColor(ink) if pin in self.joined or hover else QColor("#fffaf4"))
            p.setPen(QPen(QColor(ink), 1.8))
            p.drawEllipse(tip, 7 if hover else 5, 7 if hover else 5)
            offset = QPointF(-33, 0) if vertical else QPointF(0, -17)
            _draw(p, tip + offset, pin[-1] + " · " + self.nets[pin], "#396077", 54, 10)
            if pin == self.sheet.ground:
                base = tip + QPointF(36 if vertical and direction.y() < 0 else 0, 38)
                p.setPen(QPen(QColor("#00857a"), 2))
                bend = QPointF(base.x(), tip.y())
                p.drawLine(tip, bend)
                p.drawLine(bend, base)
                for i in range(3):
                    span = 12 - 4 * i
                    p.drawLine(base + QPointF(-span, i * 5), base + QPointF(span, i * 5))

    def _paint_probes(self, p):
        slots = {}
        for index, probe in enumerate(self.sheet.probes):
            if probe.kind == "voltage":
                badges = [(probe.p, "V+"), (probe.n, "V−")]
            else:
                badges = [(probe.element + ":p", "A")]
            for pin, title in badges:
                tip, direction = self.terminals[pin]
                offset = slots.get(pin, 0) * 28
                slots[pin] = slots.get(pin, 0) + 1
                pos = tip + (QPointF(30 + offset, 0) if direction.y() else QPointF(offset, 19))
                if self.sheet.ground == pin:
                    pos += QPointF(28, 0)
                p.setBrush(QColor("#bf5818" if self.choice == ("probe", index) else "#7353a1"))
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(pos.x() - 12, pos.y() - 9, 24, 18), 4, 4)
                _draw(p, pos, title, "#ffffff", 24, 10, True)


class _Fields(QDialog):
    def __init__(self, parent, title, fields, validate):
        super().__init__(parent)
        self.setObjectName("fields")
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        self.validate = validate
        self.fields = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for name, label, value in fields:
            if isinstance(value, tuple):
                current, options = value
                widget = QComboBox()
                widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                for key, text in options:
                    widget.addItem(text, key)
                widget.setCurrentIndex(widget.findData(current))
            else:
                widget = QLineEdit(str(value))
            widget.setAccessibleName(label)
            self.fields[name] = widget
            form.addRow(_label(label), widget)
        layout.addLayout(form)
        if "value" in self.fields or "ron" in self.fields:
            layout.addWidget(_label("支持 1u、1 µF、10 kΩ 等写法。单位可省略，m 和 M 不同。", "note"))
        if "source" in self.fields:
            source = self.fields["source"]
            source.currentIndexChanged.connect(self.source_changed)
            self.source_changed()
        self.error = _label("", "error")
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        row = _row()
        row.addStretch()
        row.addWidget(_button("取消", self.reject))
        ok = _button("确定", self.accept, name="go")
        ok.setDefault(True)
        row.addWidget(ok)
        layout.addLayout(row)

    def source_changed(self):
        fixed = self.fields["source"].currentData() == "fixed"
        self.fields["value"].setEnabled(fixed)
        self.fields["channel"].setEnabled(not fixed)

    def accept(self):
        values = {name: field.currentData() if isinstance(field, QComboBox) else field.text().strip()
                  for name, field in self.fields.items()}
        try:
            self.result_sheet = self.validate(values)
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        super().accept()


class SchematicEditor(QDialog):
    def __init__(self, parent, run_callback, circuit=None, *, sheet=None, for_loop=False):
        super().__init__(parent)
        self.run_callback = run_callback
        self.for_loop = for_loop
        self.runtime = None
        self.history = History(sheet or (Diagram.from_circuit(circuit) if circuit else None))
        self.setObjectName("sheet")
        self.setWindowTitle("VVPulse · 电气原理图")
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        self.setStyleSheet(STYLE)
        self.setMinimumSize(810, 480)
        area = self.screen().availableGeometry()
        self.resize(min(1180, area.width() - 40), min(740, area.height() - 75))
        self.tools = {}
        self.canvas = Surface()
        self.canvas.selected.connect(self.select)
        self.canvas.operated.connect(self.operate)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        layout.addWidget(self._tools())
        body = _row()
        body.setSpacing(0)
        body.addWidget(self.canvas, 1)
        body.addWidget(self._rail())
        layout.addLayout(body, 1)
        layout.addWidget(self._footer())
        self.shortcuts = []
        for key, action in (("Delete", self.delete), ("R", self.rotate), ("F2", self.properties),
                            ("Ctrl+0", self.canvas.fit), ("Ctrl++", lambda: self.canvas.scale_by(1.2)),
                            ("Ctrl+-", lambda: self.canvas.scale_by(1 / 1.2))):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(action)
            self.shortcuts.append(shortcut)
        self._sync()

    @property
    def sheet(self):
        return self.history.current

    def showEvent(self, event):
        super().showEvent(event)
        self.canvas.fit()

    def _header(self):
        frame = QFrame()
        frame.setObjectName("top")
        frame.setFixedHeight(58)
        row = _row(frame, 14)
        self.title = _label("", "title")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.title, 1)
        row.addWidget(_button("重命名", self.rename, name="dark"))
        row.addSpacing(8)
        row.addWidget(_button("新建", self.new, name="dark", key=QKeySequence.New))
        row.addWidget(_button("打开…", self.load, name="dark", key=QKeySequence.Open))
        row.addWidget(_button("保存草稿…", self.save, name="dark", key=QKeySequence.Save))
        row.addWidget(_button("导出模型…", lambda: self.save(True), name="dark"))
        if not self.for_loop:
            row.addWidget(_button("用于闭环…", self.open_loop, name="dark"))
        row.addWidget(_button("用于实验" if self.for_loop else "运行仿真", self.run, name="go", key="Ctrl+Return"))
        return frame

    def _tool(self, key, text):
        button = _button(text, lambda: self.mode(key))
        button.setCheckable(True)
        self.tools[key] = button
        return button

    def _tools(self):
        panel = QWidget()
        panel.setFixedHeight(51)
        row = _row(panel, 12)
        for kind, label in KINDS.items():
            row.addWidget(self._tool(kind, f"{kind}  {label}"))
        row.addStretch()
        self.undo_button = _button("撤销", self.undo, key=QKeySequence.Undo)
        self.redo_button = _button("重做", self.redo, key=QKeySequence.Redo)
        row.addWidget(self.undo_button)
        row.addWidget(self.redo_button)
        row.addWidget(_button("−", lambda: self.canvas.scale_by(1 / 1.2)))
        scale = _label("100%", "note")
        scale.setFixedWidth(43)
        scale.setAlignment(Qt.AlignCenter)
        self.canvas.zoom_changed.connect(lambda value: scale.setText(f"{value}%"))
        row.addWidget(scale)
        row.addWidget(_button("＋", lambda: self.canvas.scale_by(1.2)))
        row.addWidget(_button("适应", self.canvas.fit))
        return panel

    def _rail(self):
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(255)
        column = QVBoxLayout(rail)
        column.setContentsMargins(12, 12, 12, 10)
        column.setSpacing(9)
        for pair in (("ground", "label"), ("voltage", "current")):
            row = _row()
            for mode in pair:
                row.addWidget(self._tool(mode, TOOLS[mode]))
            column.addLayout(row)
        self.filter = QComboBox()
        self.filter.setAccessibleName("对象列表")
        self.filter.currentIndexChanged.connect(self._list)
        column.addWidget(self.filter)
        self.items = QListWidget()
        self.items.setAccessibleName("电路对象")
        self.items.setTextElideMode(Qt.ElideRight)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.items.currentRowChanged.connect(self._pick_row)
        self.items.itemDoubleClicked.connect(self.properties)
        column.addWidget(self.items, 1)
        row = _row()
        self.edit_button = _button("编辑", self.properties)
        self.rotate_button = _button("旋转", self.rotate)
        self.delete_button = _button("删除", self.delete)
        for button in (self.edit_button, self.rotate_button, self.delete_button):
            row.addWidget(button)
        column.addLayout(row)
        return rail

    def _footer(self):
        footer = QWidget()
        footer.setFixedHeight(67)
        row = _row(footer, 14)
        column = QVBoxLayout()
        column.setSpacing(4)
        self.hint = _label("", "note")
        self.diagnostics = _label("", "error")
        self.diagnostics.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        column.addWidget(self.hint)
        column.addWidget(self.diagnostics)
        row.addLayout(column, 1)
        row.addWidget(_button("检查", self.inspect))
        row.addWidget(_button("关闭", self.reject))
        return footer

    def mode(self, key="select"):
        self.canvas.configure(key)
        for mode, button in self.tools.items():
            button.setChecked(mode == key)
        self.hint.setText(f"在画布上单击放置{KINDS[key]}，按 Esc 取消" if key in KINDS else HINTS[key])

    def _sync(self, choice=None, *, fit=False):
        self.mode()
        self.title.setText(self.sheet.name + ("  *" if self.history.dirty else ""))
        self.title.setToolTip(escape(self.sheet.name))
        self.undo_button.setEnabled(bool(self.history.past))
        self.redo_button.setEnabled(bool(self.history.future))
        self.canvas.choice = choice
        self.canvas.set_sheet(self.sheet)
        if fit:
            self.canvas.fit()
        tab = choice[0] if choice else self.filter.currentData() or "part"
        self.filter.blockSignals(True)
        self.filter.clear()
        for key, title, count in (
            ("part", "元件", len(self.sheet.parts)), ("wire", "导线", len(self.sheet.wires)),
            ("probe", "探针", len(self.sheet.probes)), ("net", "电气节点", len(set(self.canvas.nets.values()))),
        ):
            self.filter.addItem(f"{title}    ·    {count}", key)
        self.filter.setCurrentIndex(self.filter.findData(tab))
        self.filter.blockSignals(False)
        self._list()
        try:
            circuit = self.sheet.compile()
        except ValueError as exc:
            self._diagnose(str(exc))
        else:
            self._diagnose(f"检查通过   ·   {len(circuit.nodes)} 个节点   ·   "
                           f"{len(circuit.elements)} 个元件   ·   {len(circuit.probes)} 个探针", True)

    def _diagnose(self, text, valid=False):
        self.diagnostics.setStyleSheet("color: #00776e;" if valid else "color: #a15014;")
        self.diagnostics.setText(text)
        self.diagnostics.setToolTip(escape(text))

    def _list(self):
        tab = self.filter.currentData()
        self.items.blockSignals(True)
        self.items.clear()
        nets = self.canvas.nets
        listing = []
        if tab == "part":
            for part in self.sheet.parts:
                p, n = part.pins
                listing.append((part.id, f"{part.id}   ·   {KINDS[part.kind]}   {_value(part)}\n"
                                         f"p  {nets[p]}     →     n  {nets[n]}"))
        elif tab == "wire":
            for index, (a, b) in enumerate(self.sheet.wires):
                listing.append((index, f"{a}    —    {b}\n节点  {nets[a]}"))
        elif tab == "probe":
            for index, probe in enumerate(self.sheet.probes):
                target = probe.element if probe.element else f"{probe.p}  −  {probe.n}"
                listing.append((index, f"{probe.id}   ·   {probe.unit}\n{target}"))
        else:
            groups = {}
            for pin, name in nets.items():
                groups.setdefault(name, []).append(pin)
            for name, pins in groups.items():
                mark = "   ·   参考地" if self.sheet.ground in pins else ""
                listing.append((pins[0], f"{name}{mark}\n" + "  ".join(pins)))
        for key, text in listing:
            item = QListWidgetItem(text)
            item.setToolTip(escape(text))
            item.setData(Qt.UserRole, key)
            self.items.addItem(item)
            if self.canvas.choice == (tab, key):
                self.items.setCurrentItem(item)
        self.items.blockSignals(False)
        self._pick_row()

    def _pick_row(self):
        item = self.items.currentItem()
        tab = self.filter.currentData()
        self.canvas.choice = (tab, item.data(Qt.UserRole)) if item else None
        self.edit_button.setEnabled(item is not None and tab != "wire")
        self.rotate_button.setEnabled(item is not None and tab == "part")
        self.delete_button.setEnabled(item is not None and tab != "net")
        self.canvas.update()

    def select(self, choice):
        self.canvas.choice = choice
        if choice:
            self.filter.blockSignals(True)
            self.filter.setCurrentIndex(self.filter.findData(choice[0]))
            self.filter.blockSignals(False)
        self._list()

    def _change(self, sheet, choice=None):
        self.history.apply(sheet)
        self._sync(choice)

    def operate(self, action, value):
        try:
            if action == "place":
                sheet = self.sheet.add(self.canvas.mode, value.x(), value.y())
                self._change(sheet, ("part", sheet.parts[-1].id))
            elif action == "move":
                self._change(self.sheet.edit(value.id, value), ("part", value.id))
            elif action == "first":
                self.hint.setText(f"已选择 {value}，继续点击另一端，右键或 Esc 取消")
            elif action == "wire":
                self._change(self.sheet.connect(*value), ("wire", len(self.sheet.wires)))
            elif action == "ground":
                self._change(replace(self.sheet, ground=value))
            elif action == "label":
                self.mode()
                self.name_net(value)
            elif action in ("voltage", "current"):
                prefix = "U" if action == "voltage" else "A"
                key = numbered(prefix, {p.id for p in self.sheet.probes})
                probe = Probe(key, action, *value) if action == "voltage" else Probe(key, action, element=value)
                self._change(replace(self.sheet, probes=(*self.sheet.probes, probe)),
                             ("probe", len(self.sheet.probes)))
            elif action == "edit":
                self.properties()
            else:
                self.mode()
        except ValueError as exc:
            self.mode()
            self._diagnose(str(exc))

    def undo(self):
        self.history.undo()
        self._sync()

    def redo(self):
        self.history.redo()
        self._sync()

    def delete(self):
        if self.canvas.choice:
            kind, key = self.canvas.choice
            if kind == "part":
                self._change(self.sheet.remove(key))
            elif kind == "wire":
                self._change(self.sheet.cut(key))
            elif kind == "probe":
                probes = self.sheet.probes
                self._change(replace(self.sheet, probes=probes[:key] + probes[key + 1:]))

    def rotate(self):
        if self.canvas.choice and self.canvas.choice[0] == "part":
            part = self.sheet.part(self.canvas.choice[1])
            rotated = replace(part, turns=(part.turns + 1) % 4)
            self._change(self.sheet.edit(part.id, rotated), self.canvas.choice)

    def _form(self, title, fields, validate, choice=None):
        dialog = _Fields(self, title, fields, validate)
        try:
            if dialog.exec():
                if choice and choice[0] == "part":
                    choice = ("part", dialog.fields["id"].text().strip())
                self._change(dialog.result_sheet, choice)
        finally:
            dialog.deleteLater()

    def rename(self):
        self._form("电路名称", [("name", "名称", self.sheet.name)],
                   lambda data: replace(self.sheet, name=data["name"]))

    def name_net(self, pin):
        nets = self.canvas.nets
        name = next((value for p, value in self.sheet.labels if nets[p] == nets[pin]), "")
        self._form("电气节点命名", [("name", f"{pin} 所在节点", name)],
                   lambda data: self.sheet.label(pin, data["name"]))

    def properties(self):
        if not self.canvas.choice:
            return
        kind, key = self.canvas.choice
        if kind == "net":
            self.name_net(key)
        elif kind == "probe":
            self._probe_fields(key)
        elif kind == "part":
            self._part_fields(self.sheet.part(key))

    def _probe_fields(self, index):
        probe = self.sheet.probes[index]
        fields = [("id", "探针 ID", probe.id)]
        if probe.kind == "current":
            names = [(p.id, f"{p.id}  ·  p → n") for p in self.sheet.parts]
            fields.append(("element", "电流支路", (probe.element, names)))
        else:
            pins = [(pin, f"{pin}  ·  {net}") for pin, net in self.canvas.nets.items()]
            fields.extend([("p", "电压正端", (probe.p, pins)), ("n", "电压负端", (probe.n, pins))])

        def validate(values):
            probes = list(self.sheet.probes)
            probes[index] = replace(probe, **values)
            return replace(self.sheet, probes=tuple(probes))

        self._form("编辑探针", fields, validate, self.canvas.choice)

    def _part_fields(self, part):
        fields = [("id", "元件 ID", part.id)]
        if part.kind in ("V", "I"):
            options = [("fixed", "固定值"), ("channel", "测量 CSV 通道")]
            fields.append(("source", "输入方式", ("channel" if part.channel else "fixed", options)))
        if part.kind != "S":
            fields.append(("value", "数值 (" + UNITS[part.kind] + ")",
                           quantity(part.value) if part.value is not None else ""))
        if part.kind in ("L", "C"):
            fields.append(("initial", "初始电流 (A)" if part.kind == "L" else "初始电压 (V)", quantity(part.initial)))
        if part.kind == "S":
            fields.extend([("ron", "导通电阻 (Ω)", quantity(part.ron)),
                           ("roff", "关断电阻 (Ω)", quantity(part.roff))])
        if part.kind in ("V", "I", "S"):
            fields.append(("channel", "门控通道 (0/1)" if part.kind == "S" else "驱动通道", part.channel or ""))

        def validate(data):
            values = {"id": data["id"]}
            if part.kind == "S":
                values.update(ron=parse_quantity(data["ron"], "导通电阻", "Ω"),
                              roff=parse_quantity(data["roff"], "关断电阻", "Ω"),
                              channel=data["channel"])
            elif data.get("source") == "channel":
                values.update(value=None, channel=data["channel"])
            else:
                values.update(value=parse_quantity(data["value"], "元件参数", UNITS[part.kind]), channel=None)
            if "initial" in data:
                values["initial"] = parse_quantity(data["initial"], "初值", "A" if part.kind == "L" else "V")
            return self.sheet.edit(part.id, replace(part, **values))

        self._form("编辑" + KINDS[part.kind], fields, validate, self.canvas.choice)

    def inspect(self):
        try:
            circuit = self.sheet.compile()
        except ValueError as exc:
            _ask(self, str(exc))
            return
        channels = "、".join(circuit.channels) or "无"
        _ask(self, f"模型可用，共 {len(circuit.nodes)} 个电气节点，参考地为 {circuit.ground}。\n"
                   f"输入通道为 {channels}。数值求解还需要通过时间与输入数据检查。")

    def save(self, runnable=False):
        if runnable:
            try:
                self.sheet.compile()
            except ValueError as exc:
                _ask(self, str(exc))
                return False
        suffix = ".circuit.json" if runnable else ".schematic.json"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出电路模型" if runnable else "保存原理图草稿", "design" + suffix,
            f"JSON (*{suffix})", options=QFileDialog.DontConfirmOverwrite)
        if not path:
            return False
        file = Path(path if path.lower().endswith(suffix) else path + suffix)
        try:
            self.sheet.save(file, runnable=runnable)
        except FileExistsError:
            _ask(self, "文件已存在，请改用新文件名。")
            return False
        except (OSError, ValueError) as exc:
            _ask(self, str(exc))
            return False
        if not runnable:
            self.history.saved = self.sheet
            self._sync(self.canvas.choice)
        self.hint.setText(f"已保存 {file.name}")
        return True

    def _leave(self):
        if not self.history.dirty:
            return True
        result = _ask(self, "布局和编辑进度尚未保存为原理图草稿。是否先保存？", ("保存草稿", "不保存"))
        return result == "不保存" or (result == "保存草稿" and self.save())

    def load(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开原理图或电路模型", "",
                                               "电路 (*.schematic.json *.circuit.json *.json)")
        if not path:
            return
        try:
            sheet = Diagram.load(path)
        except (ValueError, OSError) as exc:
            _ask(self, str(exc))
            return
        if self._leave():
            self.history = History(sheet)
            self._sync(fit=True)

    def new(self):
        if self._leave():
            self.history = History()
            self._sync(fit=True)

    def open_loop(self):
        from .loop_ui import open_loop
        try:
            self.sheet.compile()
        except ValueError as exc:
            _ask(self, str(exc))
            return
        runtime = open_loop(self, circuit=self.sheet.model(), sheet=self.sheet)
        if runtime is not None and self._leave():
            self.runtime = runtime
            self.accept()

    def run(self):
        try:
            circuit = self.sheet.compile()
        except ValueError as exc:
            _ask(self, str(exc))
            return
        result = self.run_callback(self, circuit)
        if result is not None and (self.for_loop or self._leave()):
            self.runtime = result
            self.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and (self.canvas.mode != "select" or self.canvas.first):
            self.mode()
            event.accept()
            return
        super().keyPressEvent(event)

    def reject(self):
        if self._leave():
            super().reject()


def edit_circuit(parent, run_callback, circuit=None):
    editor = SchematicEditor(parent, run_callback, circuit)
    try:
        return editor.runtime if editor.exec() else None
    finally:
        editor.deleteLater()
