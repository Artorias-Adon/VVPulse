"""Linked signal paths, two time bases, and a Studio device-map preview."""

from html import escape

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QSizePolicy, QSlider, QStackedWidget, QTableView, QTabWidget,
    QVBoxLayout, QWidget,
)

from vvpulse.core import Project, Runtime
from vvpulse.diagram import Diagram

from .loop_editor import button, combo, drive_units
from .run_config import label
from .waveform import Plot


def _value(value, unit):
    if value is None:
        return "—"
    return f"{value:.6g}" if unit == "1" else f"{value:.6g} {unit}"


def _fit_text(widget, text):
    widget.setToolTip(escape(text))
    widget.setText(text)
    widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)


class Flow(QWidget):
    """One representative path. Explicitly identify the channels being shown."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("闭环信号流")
        self.setFixedHeight(131)
        self.cards = ()
        self.feedback = ""
        self.drive = ""
        self.focus = None

    def display(self, doc, result=None, index=0):
        logic = doc["logic"]
        inputs, drives = doc["inputs"], doc["drives"]
        feedback = next((k for k, link in inputs.items() if link.get("probe")), None)
        source = next((k for k, link in inputs.items() if "value" in link), None)
        channel = next((k for k, v in drives.items() if v.get("output") or v.get("pwm")), None)
        if self.focus:
            group, key = self.focus
            link = doc[group].get(key, {})
            if group == "drives" and (link.get("output") or link.get("pwm")):
                channel = key
            elif link.get("probe"):
                feedback = key
            elif group == "inputs" and "value" in link:
                source = key
        probe = inputs[feedback]["probe"] if feedback else None
        route = drives.get(channel, {})
        output = route.get("pwm") or route.get("output")
        if result:
            trace = result.analysis.trace
            tick = trace.times_ns[index] // result.plan.sample_ns
        else:
            tick = 0

        def reading(group, name):
            unit = logic.get(group + "_units", {}).get(name, "")
            if not result or not name:
                return "无量纲" if unit == "1" else unit or "—"
            return _value(getattr(result, group + "s")[name][tick], unit)

        target = reading("input", source)
        if source and not result:
            link = inputs[source]
            unit = "" if target == "无量纲" else target
            target = (f"{link['initial']} → " if "initial" in link else "") + f"{link['value']} {unit}"
        controller = reading("output", output)
        if "pwm" in route and result:
            controller = f"{result.outputs[output][tick] * 100:.4g} %"
        self.drive = ""
        if channel:
            mode = "反相 PWM" if route.get("invert") else "PWM" if "pwm" in route else "输出"
            self.drive = f"{mode}   {channel}"
            if result:
                value = result.analysis.record.drives[channel][index]
                self.drive += "  =  " + _value(value, drive_units(doc["circuit"])[channel])
        self.feedback = ""
        if feedback:
            self.feedback = f"反馈   {probe} → {feedback}    {reading('input', feedback)}"
        if not probe and doc["circuit"]:
            probe = doc["circuit"]["probes"][0]["id"]
        after = "—"
        if result:
            unit = next(p.unit for p in result.plan.circuit.probes if p.id == probe)
            after = _value(trace.values[probe][index], unit)
        self.cards = (
            ("给定", source or "未设外部输入", target),
            ("控制器", output or "未连接输出", controller),
            ("电路", probe or "待添加探针", after),
        )
        tooltip = "\n".join("  ".join(card) for card in self.cards) + f"\n{self.drive}\n{self.feedback}"
        self.setToolTip(escape(tooltip))
        self.setAccessibleDescription(tooltip)
        self.update()

    def paintEvent(self, event):
        if not self.cards:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)

            def text(x, y, w, string, size, color, bold=False):
                font = QFont(self.font())
                font.setPixelSize(size)
                font.setBold(bold)
                p.setFont(font)
                p.setPen(QColor(color))
                p.drawText(QRectF(x, y, w, 22), Qt.AlignCenter,
                           p.fontMetrics().elidedText(string, Qt.ElideRight, int(w)))

            def arrow(x, y, up=False):
                p.save()
                p.translate(x, y)
                if up:
                    p.rotate(-90)
                p.setBrush(p.pen().color())
                p.drawPolygon(QPolygonF([QPointF(-5, -3), QPointF(0, 0), QPointF(-5, 3)]))
                p.restore()

            gap = min(70, self.width() * .072)
            width = (self.width() - 2 * gap - 4) / 3
            centers = [2 + width / 2 + n * (width + gap) for n in range(3)]
            compact = self.height() < 120
            bottom = 50 if compact else 76
            mid_y = (bottom + 4) / 2
            for i, (name, key, value) in enumerate(self.cards):
                mid = centers[i]
                x = mid - width / 2
                p.setPen(QPen(QColor("#cbdde6" if i != 1 else "#087f78")))
                p.setBrush(QColor("#f7fbfd" if i != 1 else "#e2f7f3"))
                p.drawRoundedRect(QRectF(x, 4, width, bottom - 4), 8, 8)
                ink = "#006f69" if i == 1 else "#1a3c54"
                if compact:
                    text(x + 4, 5, width - 8, f"{name} · {key}", 12, "#476780")
                else:
                    text(x + 4, 8, width - 8, name, 12, "#476780")
                    text(x + 4, 27, width - 8, key, 13, ink)
                text(x + 4, bottom - 26, width - 8, value, 15, ink, True)
                if i and (self.drive if i == 2 else self.cards[0][1] != "未设外部输入"):
                    p.setPen(QPen(QColor("#08877e"), 1.8))
                    p.drawLine(QPointF(x - gap + 3, mid_y), QPointF(x - 6, mid_y))
                    arrow(x - 4, mid_y)
            a, b, c = centers
            if self.feedback:
                y = bottom + (11 if compact else 23)
                p.setPen(QPen(QColor("#3179a8"), 1.6))
                path = QPainterPath(QPointF(c, bottom + 1))
                path.lineTo(c, y - 5)
                path.quadTo(c, y, c - 6, y)
                path.lineTo(b + 6, y)
                path.quadTo(b, y, b, y - 5)
                path.lineTo(b, bottom + 4)
                p.drawPath(path)
                arrow(b, bottom + 3, True)
            half = self.width() / 2
            text(0, self.height() - 28, half - 18, self.drive or "无动态驱动", 13, "#09766e", True)
            text(half - 14, self.height() - 23, half + 12, self.feedback or "未连接探针反馈", 13, "#286e9e", True)


class TraceTable(QAbstractTableModel):
    """Read samples directly from the result. Never populate a matrix of Qt items."""

    def __init__(self, result):
        super().__init__()
        self.result = result
        self.times = result.analysis.trace.times_ns
        self.columns = []
        self.headings = ["电路时刻 / ms", "最近控制拍 / ms"]
        program = result.plan.program
        circuit = result.analysis.circuit
        units = {e.channel: {"V": "V", "I": "A", "S": "1"}[e.kind]
                 for e in circuit.elements if e.channel}
        for role, series, labels in (
            ("探针", result.analysis.trace.values, {p.id: p.unit for p in circuit.probes}),
            ("输入", result.inputs, program.input_units),
            ("输出", result.outputs, program.output_units),
            ("驱动", result.analysis.record.drives, units),
        ):
            for key, values in series.items():
                self.columns.append((role, key, labels[key], values))
                self.headings.append(f"{role}  {key} / {labels[key]}")

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.times)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            title = self.headings[section] if orientation == Qt.Horizontal else str(section + 1)
            return title if role == Qt.DisplayRole else escape(title)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        row, col = index.row(), index.column()
        ns = self.times[row]
        tick = ns // self.result.plan.sample_ns
        if col < 2:
            timestamp = ns if col == 0 else self.result.control_times_ns[tick]
            return f"{timestamp / 1e6:.6f}" if role == Qt.DisplayRole else f"{timestamp} ns"
        source, key, unit, values = self.columns[col - 2]
        value = values[tick if source in ("输入", "输出") else row]
        return f"{value:.9g}" if role == Qt.DisplayRole else escape(f"{key}   {value} " + ("" if unit == "1" else unit))

    def series(self, column):
        role, _, unit, values = self.columns[column]
        if role in ("输入", "输出"):
            # Show the last sampled control value on the full event grid.
            period = self.result.plan.sample_ns
            values = tuple(values[ns // period] for ns in self.times)
        return role, unit, values


class LoopView(QWidget):
    configure = Signal()
    detach = Signal()
    save_project = Signal()
    export_record = Signal()
    open_workspace = Signal()

    def __init__(self):
        super().__init__()
        self.model = self.reference = self.diagram = self.binding = None
        self.index = 0
        self.setMinimumWidth(446)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 8)
        layout.setSpacing(6)
        self.flow = Flow()
        layout.addWidget(self.flow)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.page = QStackedWidget()
        self.tabs.addTab(self.page, "波形对照")
        self.intro = label("", "intro")
        self.intro.setAlignment(Qt.AlignCenter)
        self.intro.setWordWrap(True)
        self.page.addWidget(self.intro)
        curves = QWidget()
        self.page.addWidget(curves)
        wave = QVBoxLayout(curves)
        wave.setContentsMargins(0, 6, 0, 0)
        row = QHBoxLayout()
        self.trace = combo("主曲线")
        self.reference_box = combo("对照曲线")
        row.addWidget(self.trace, 1)
        row.addWidget(label("对照", "hint"))
        row.addWidget(self.reference_box, 1)
        wave.addLayout(row)
        self.plot = Plot()
        self.plot.setAccessibleName("闭环波形")
        self.plot.setMinimumSize(422, 165)
        wave.addWidget(self.plot, 1)
        self.trace.currentIndexChanged.connect(self.choose_trace)
        self.reference_box.currentIndexChanged.connect(self.plot_series)
        self.plot.picked.connect(self.locate)
        self.table = QTableView()
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setDefaultSectionSize(146)
        self.tabs.addTab(self.table, "全部数据")
        self._device_tab()
        self.tabs.currentChanged.connect(self.tab_changed)
        self.navigation = QWidget()
        row = QHBoxLayout(self.navigation)
        row.setContentsMargins(0, 2, 0, 0)
        self.cursor = QSlider(Qt.Horizontal)
        self.cursor.setAccessibleName("选中电路采样时刻")
        self.cursor.valueChanged.connect(self.locate)
        row.addWidget(self.cursor, 1)
        self.time = label("", "hint")
        row.addWidget(self.time)
        layout.addWidget(self.navigation)

    def _device_tab(self):
        devices = QWidget()
        self.tabs.addTab(devices, "设备图")
        layout = QVBoxLayout(devices)
        layout.setContentsMargins(0, 6, 0, 0)
        row = QHBoxLayout()
        self.project_name = label("", "hint")
        row.addWidget(self.project_name, 1)
        row.addWidget(button("配置映射…", lambda: self.configure.emit()))
        self.remove = button("移除", lambda: self.detach.emit())
        row.addWidget(self.remove)
        layout.addLayout(row)
        self.canvas = QStackedWidget()
        blank = label("载入电路后，选择当前工作台或本地设备工程。\n"
                      "把探针和控制器端口映射到相同单位的信号。", "intro")
        blank.setAlignment(Qt.AlignCenter)
        self.canvas.addWidget(blank)
        layout.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        self.project = button("另存工程…", lambda: self.save_project.emit())
        self.record = button("导出回放…", lambda: self.export_record.emit())
        self.frame = button("打开设备帧", lambda: self.open_workspace.emit(), "primary")
        for action in (self.project, self.record, self.frame):
            row.addWidget(action)
        layout.addLayout(row)

    def show_document(self, doc):
        self.doc = doc
        self.binding = self.model = self.reference = None
        self.index = 0
        self.flow.display(doc)
        if doc["circuit"] and doc["logic"]:
            title = "将控制器输入接到探针或设定值，\n再为每路驱动选择控制器输出或常值。\n\n校验后点「运行」，即可查看响应。"
        else:
            title = "打开已有的 .loop.json 实验\n\n或在左侧添加电路和 Logic v2 逻辑图，\n再到「信号映射」连接反馈与驱动。"
        self.intro.setText(title)
        self.navigation.hide()
        self.table.setModel(None)
        self.plot.times = self.plot.series = ()
        self.plot.time_window = None
        self.plot.cache.clear()
        self.plot.secondary_times = None
        self.page.setCurrentIndex(0)
        self.tabs.setTabEnabled(1, False)
        self.set_device()

    def set_device(self):
        workspace = self.doc.get("workspace")
        if self.diagram:
            self.canvas.removeWidget(self.diagram)
            self.diagram.deleteLater()
            self.diagram = None
        self.remove.setEnabled(bool(workspace))
        self.project.setEnabled(bool(workspace))
        self.record.setEnabled(self.binding is not None)
        self.frame.setEnabled(self.binding is not None)
        _fit_text(self.project_name, workspace["project"]["name"] if workspace else "未连接设备工程")
        self.tab_changed()

    def tab_changed(self):
        if self.tabs.currentIndex() == 1 and self.model:
            self.table.scrollTo(self.table.currentIndex())
        if self.tabs.currentIndex() == 2 and "workspace" in self.doc:
            if not self.diagram:
                runtime = Runtime(Project.from_dict(self.doc["workspace"]["project"]))
                self.diagram = Diagram(runtime)
                self.diagram.node_clicked.connect(self.diagram.select)
                self.canvas.addWidget(self.diagram)
                self.canvas.setCurrentWidget(self.diagram)
            self.update_device()

    def update_device(self):
        if self.diagram and self.binding and self.tabs.currentIndex() == 2:
            # Rewind by replacing the snapshot. Runtime.apply ignores older values.
            self.diagram.runtime = self.binding.runtime_at(self.index)
            self.diagram.refresh(self.diagram.runtime.snapshot().keys())

    def display(self, doc, result, previous):
        old_choice = self.trace.currentText()
        self.doc = doc
        self.model = TraceTable(result)
        self.reference = TraceTable(previous) if previous else None
        self.binding = result.workspace_binding() if result.plan.workspace else None
        self.table.setModel(self.model)
        self.table.selectionModel().currentRowChanged.connect(lambda idx: self.locate(idx.row()))
        with QSignalBlocker(self.trace):
            self.trace.clear()
            self.trace.addItems(self.model.headings[2:])
            self.trace.setCurrentIndex(max(0, self.trace.findText(old_choice)))
        self.page.setCurrentIndex(1)
        self.tabs.setTabEnabled(1, True)
        self.tabs.setCurrentIndex(0)
        self.plot.times = ()
        self.choose_trace()
        self.navigation.show()
        with QSignalBlocker(self.cursor):
            self.cursor.setRange(0, self.model.rowCount() - 1)
        self.locate(self.model.rowCount() - 1)
        self.set_device()

    def choose_trace(self):
        column = self.trace.currentIndex()
        role, key, unit, _ = self.model.columns[column]
        choices = self.reference_box
        with QSignalBlocker(choices):
            choices.clear()
            choices.addItem("无对照", None)
            default = 0
            if self.reference:
                for i, col in enumerate(self.reference.columns):
                    if col[:3] == (role, key, unit):
                        choices.addItem("上次运行 · 同信号", (True, i))
                        default = 1
                        break
            for i, (r, name, u, _) in enumerate(self.model.columns):
                if i != column and u == unit:
                    choices.addItem(self.model.headings[i + 2], (False, i))
                    if not default and r == "输入" and "value" in self.doc["inputs"][name]:
                        default = choices.count() - 1
            choices.setCurrentIndex(default)
        self.plot_series()

    def plot_series(self):
        column = self.trace.currentIndex()
        compare = self.reference_box.currentData()
        role, unit, values = self.model.series(column)
        held = [0] if role != "探针" else []
        series = [(role, values)]
        other_times = None
        if compare:
            previous, i = compare
            other = self.reference if previous else self.model
            second, _, values = other.series(i)
            other_times = other.times
            if second != "探针":
                held.append(1)
            series.append(("上次运行" if previous else "对照", values))
        self.plot.bind((column, tuple(compare or ())), self.model.times, series, "" if unit == "1" else unit,
                       held=tuple(held), secondary_times=other_times)

    def focus_port(self, item):
        self.flow.focus = item.data(Qt.UserRole) if item else None
        self.flow.display(self.doc, self.model.result if self.model else None, self.index)

    def locate(self, index):
        if not self.model or not 0 <= index < self.model.rowCount():
            return
        self.index = index
        self.plot.locate(index)
        if self.table.currentIndex().row() != index:
            with QSignalBlocker(self.table.selectionModel()):
                self.table.selectRow(index)
            if self.tabs.currentIndex() == 1:
                self.table.scrollTo(self.table.currentIndex())
        with QSignalBlocker(self.cursor):
            self.cursor.setValue(index)
        result = self.model.result
        ns = self.model.times[index]
        tick = ns // result.plan.sample_ns
        self.time.setText(f"第 {index+1:,} 点   {ns/1e6:.6f} ms   ·   第 {tick+1:,} 拍")
        self.time.setToolTip(f"电路采样 {ns} ns，控制器最近采样 {result.control_times_ns[tick]} ns")
        self.flow.display(self.doc, result, index)
        self.update_device()
