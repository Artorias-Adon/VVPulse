"""Data-only loop editor. No Logic, Designer or recorder plugin imports."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation
from html import escape

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from .circuit import MAX_SUBSTEPS
from .loop import SCHEMA
from .run_config import METHOD_LABELS, label
from .schematic_model import KINDS, UNITS, parse_quantity, quantity


def button(title, action, style=""):
    control = QPushButton(title)
    control.setObjectName(style)
    control.setAutoDefault(False)
    control.setCursor(Qt.PointingHandCursor)
    control.clicked.connect(action)
    return control


def combo(name):
    box = QComboBox()
    box.setAccessibleName(name)
    box.setMinimumContentsLength(4)
    box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    box.currentTextChanged.connect(lambda text: box.setToolTip(escape(text)))
    return box


def field(name):
    line = QLineEdit()
    line.setAccessibleName(name)
    line.setMaxLength(64)
    return line


def _scaled(ns, places):
    return format(Decimal(ns).scaleb(-places), "f").rstrip("0").rstrip(".") if ns else "0"


def _ns(text, places, name):
    try:
        value = Decimal(text)
        if value.is_finite() and 0 <= value <= 2**63 - 1:
            ns = int(value.scaleb(places))
            if value == Decimal(ns).scaleb(-places) and ns <= 2**63 - 1:
                return ns
    except (InvalidOperation, ValueError):
        pass
    raise ValueError(f"{name} 必须能精确换算成非负整数纳秒。")


def _page(tabs, title):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    panel = QWidget()
    panel.setObjectName("panel")
    scroll.setWidget(panel)
    tabs.addTab(scroll, title)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(14, 14, 14, 14)
    layout.setSpacing(10)
    return layout


def _searchable_list(layout, name):
    search = field(name)
    search.setMaxLength(128)
    search.setPlaceholderText(name)
    search.setClearButtonEnabled(True)
    layout.addWidget(search)
    rows = QListWidget()
    rows.setAccessibleName(name)
    rows.setMinimumHeight(104)
    rows.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
    rows.setUniformItemSizes(True)
    rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    layout.addWidget(rows, 1)

    def filter_rows(text):
        first = -1
        for i in range(rows.count()):
            item = rows.item(i)
            hidden = text.casefold() not in item.text().casefold()
            item.setHidden(hidden)
            if first < 0 and not hidden:
                first = i
        if not rows.currentItem() or rows.currentItem().isHidden():
            rows.setCurrentRow(first)

    search.textChanged.connect(filter_rows)
    return search, rows


def _short_label(text, widget):
    widget.setToolTip(escape(text))
    widget.setText(widget.fontMetrics().elidedText(text, Qt.ElideMiddle, 238))


def drive_units(circuit):
    return {e["channel"]: {"V": "V", "I": "A", "S": "1"}[e["kind"]]
            for e in circuit.get("elements", []) if "channel" in e}


def _probe_units(circuit):
    return {p["id"]: "V" if p["kind"] == "voltage" else "A" for p in circuit.get("probes", [])}


def _mode(link):
    for key in ("probe", "pwm", "output"):
        if key in link:
            return "reverse" if link.get("invert") else key
    if "at_ns" in link:
        return "step"
    return "value" if "value" in link else ""


def _summary(link):
    mode = _mode(link)
    if mode == "probe":
        return "探针 " + (link["probe"] or "待选")
    if mode in ("pwm", "reverse"):
        return ("反相 PWM " if mode == "reverse" else "PWM ") + (link["pwm"] or "待选")
    if mode == "output":
        return "输出 " + (link["output"] or "待选")
    if mode == "step":
        return f"{link['initial']} → {link['value']}"
    if mode == "value":
        return "常值 " + str(link["value"])
    return "待连接"


class LoopEditor(QTabWidget):
    changed = Signal()
    pick_circuit = Signal()
    draw_circuit = Signal()
    pick_logic = Signal()
    draw_logic = Signal()

    def __init__(self):
        super().__init__()
        self.setAccessibleName("实验编辑器")
        self.setMinimumWidth(290)
        self._settings()
        self._ports()
        self._parameters()
        self.reset()

    def _settings(self):
        layout = _page(self, "模型设置")
        self.name = field("实验名称")
        self.name.setMaxLength(128)
        layout.addWidget(label("实验名称", "heading"))
        layout.addWidget(self.name)
        self.circuit_title = label("", "heading")
        self.logic_title = label("", "heading")
        for title, action, text in ((self.circuit_title, self.pick_circuit, "载入电路…"),
                                    (self.logic_title, self.pick_logic, "载入逻辑图…")):
            layout.addSpacing(4)
            layout.addWidget(title)
            row = QHBoxLayout()
            row.addWidget(button(text, lambda checked=False, signal=action: signal.emit()))
            if title is self.circuit_title:
                row.addWidget(button("绘制 / 编辑…", lambda: self.draw_circuit.emit()))
            else:
                row.addWidget(button("编辑控制图…", lambda: self.draw_logic.emit()))
            layout.addLayout(row)
        layout.addSpacing(4)
        layout.addWidget(label("仿真时间与精度", "heading"))
        settings = QFormLayout()
        settings.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.duration = field("总时长 / ms")
        self.step = field("电路步长 / µs")
        self.period = field("控制周期 / µs")
        self.method = combo("积分方法")
        for key, text in METHOD_LABELS.items():
            self.method.addItem(text, key)
        self.substeps = QSpinBox()
        self.substeps.setAccessibleName("每区间子步")
        self.substeps.setRange(1, MAX_SUBSTEPS)
        for obj in (self.duration, self.step, self.period, self.method, self.substeps):
            settings.addRow(label(obj.accessibleName(), "hint"), obj)
        layout.addLayout(settings)
        self.estimate = label("", "hint")
        self.estimate.setWordWrap(True)
        layout.addWidget(self.estimate)
        layout.addStretch()
        for line in (self.name, self.duration, self.step, self.period):
            line.textChanged.connect(self._setting_changed)
        self.method.currentIndexChanged.connect(lambda: self.changed.emit())
        self.substeps.valueChanged.connect(lambda: self.changed.emit())

    def _setting_changed(self):
        try:
            duration, step, period = self._times()
        except ValueError:
            message = "请填写时长、步长与控制周期，精确到纳秒。"
        else:
            message = f"基础网格 {duration // step + 1:,} 点，控制器采样 {duration // period + 1:,} 次。自动补齐采样点、切换边沿和终点。"
        self.estimate.setText(message)
        self.changed.emit()

    def _times(self):
        times = tuple(_ns(line.text(), places, line.accessibleName())
                      for line, places in ((self.duration, 6), (self.step, 3), (self.period, 3)))
        if not all(times):
            raise ValueError("时长、步长与控制周期必须大于零。")
        return times

    def _ports(self):
        layout = _page(self, "信号映射")
        self.filter_ports, self.ports = _searchable_list(layout, "搜索输入、驱动或连接")
        self.port = label("", "heading")
        layout.addWidget(self.port)
        self.mode = combo("映射方式")
        self.endpoint = combo("对应的探针或控制器输出")
        self.number = field("设定值")
        self.initial = field("初值")
        self.at = field("切换时刻 / ms")
        self.form = QFormLayout()
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for title, obj in (("来源", self.mode), ("通道", self.endpoint), ("初值", self.initial),
                           ("切换 / ms", self.at), ("设定值", self.number)):
            self.form.addRow(label(title, "hint"), obj)
        layout.addLayout(self.form)
        self.note = label("", "hint")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.ports.currentRowChanged.connect(self._show_port)
        self.mode.currentIndexChanged.connect(self._new_source)
        self.endpoint.currentIndexChanged.connect(self._edit_link)
        for line in (self.initial, self.at, self.number):
            line.textChanged.connect(self._edit_link)
        self.updating = False

    def _parameters(self):
        layout = _page(self, "参数")
        self.filter_params, self.params = _searchable_list(layout, "搜索元件、逻辑常量或初值")
        self.parameter = label("", "heading")
        layout.addWidget(self.parameter)
        self.param = field("参数值")
        layout.addWidget(self.param)
        hint = label("可用 1e-6 或 1u 等写法。改动只作用于当前实验。拓扑请在原理图或 Logic 中编辑。", "hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.params.currentRowChanged.connect(self._show_param)
        self.param.textChanged.connect(self._edit_param)

    def reset(self, data=None):
        with QSignalBlocker(self):
            self.doc = deepcopy(data) if data else {
                "schema": SCHEMA, "name": "新建闭环实验", "logic": {}, "circuit": {},
                "settings": {"duration_ns": 10_000_000, "step_ns": 10_000, "substeps": 1, "method": "be"},
                "inputs": {}, "drives": {},
            }
            config = self.doc["settings"]
            self.name.setText(self.doc["name"])
            self.duration.setText(_scaled(config["duration_ns"], 6))
            self.step.setText(_scaled(config["step_ns"], 3))
            self.substeps.setValue(config["substeps"])
            self.method.setCurrentIndex(self.method.findData(config["method"]))
            self.period.setText(_scaled(self.doc["logic"]["sample_ns"], 3) if self.doc["logic"] else "")
            self._reload()
            self.setCurrentIndex(0)

    def replace_part(self, key, data, *, sheet=None):
        """Retain only compatible links. Require review even when all IDs match."""
        old = self.doc[key]
        self.doc[key] = deepcopy(data)
        if key == "logic":
            workspace = self.doc.get("workspace", {})
            for group in ("input", "output"):
                targets = workspace.get(group + "_targets", {})
                for name in list(targets):
                    units = group + "_units"
                    if old.get(units, {}).get(name) != data[units].get(name):
                        del targets[name]
                if not targets:
                    workspace.pop(group + "_targets", None)
            with QSignalBlocker(self):
                self.period.setText(_scaled(data["sample_ns"], 3))
            for name in list(self.doc["inputs"]):
                if old["input_units"][name] != data["input_units"].get(name):
                    del self.doc["inputs"][name]
            for name, link in list(self.doc["drives"].items()):
                output = link.get("output") or link.get("pwm")
                if output and old["output_units"].get(output) != data["output_units"].get(output):
                    del self.doc["drives"][name]
        else:
            self.doc.pop("schematic", None)
            if sheet is not None:
                self.doc["schematic"] = sheet.to_dict()
            new_drives = drive_units(data)
            for name, unit in drive_units(old).items():
                if unit != new_drives.get(name):
                    self.doc["drives"].pop(name, None)
            probes = {p["id"]: p for p in data["probes"]}
            changed = {p["id"] for p in old.get("probes", []) if p != probes.get(p["id"])}
            for name, link in list(self.doc["inputs"].items()):
                if link.get("probe") in changed:
                    del self.doc["inputs"][name]
            if changed.intersection(self.doc.get("workspace", {}).get("targets", {})):
                del self.doc["workspace"]
        with QSignalBlocker(self):
            self._reload()
        if self.doc["logic"] and self.doc["circuit"]:
            self.setCurrentIndex(1)
        self.changed.emit()

    def _reload(self):
        logic, circuit = self.doc["logic"], self.doc["circuit"]
        _short_label("电路   " + circuit.get("name", "待添加"), self.circuit_title)
        title = logic.get("name") or (f"{len(logic['nodes'])} 个节点" if logic else "待添加")
        _short_label("控制器   " + title, self.logic_title)
        self.period.setEnabled(bool(logic))
        self.units = {"inputs": logic.get("input_units", {}), "drives": drive_units(circuit)}
        self.targets = {"inputs": _probe_units(circuit), "drives": logic.get("output_units", {})}
        with QSignalBlocker(self.ports):
            self.filter_ports.clear()
            self.ports.clear()
        for group, names in (("inputs", logic.get("inputs", [])), ("drives", self.units["drives"])):
            for key in names:
                item = QListWidgetItem()
                item.setData(Qt.UserRole, (group, key))
                self._port_text(item)
                self.ports.addItem(item)
        self.ports.setCurrentRow(0 if self.ports.count() else -1)
        self._show_port()
        with QSignalBlocker(self.params):
            self.filter_params.clear()
            self.params.clear()
        self.fields = []
        for n in logic.get("nodes", []):
            for field_id, text in (("value", "常量"), ("min", "下限"), ("max", "上限"), ("initial", "延时初值")):
                if field_id in n:
                    self._add_param(n, field_id, text, None)
        for e in circuit.get("elements", []):
            kind = e["kind"]
            if "value" in e:
                self._add_param(e, "value", KINDS[kind], UNITS[kind])
            if kind in ("L", "C"):
                self._add_param(e, "initial", "初值", "A" if kind == "L" else "V")
            if kind == "S":
                self._add_param(e, "ron", "导通", "Ω")
                self._add_param(e, "roff", "关断", "Ω")
        self.params.setCurrentRow(0 if self.fields else -1)
        self._show_param()

    def _port_text(self, item):
        group, key = item.data(Qt.UserRole)
        text = ("输入" if group == "inputs" else "驱动") + f"  {key} / {self.units[group][key]}"
        text += "   ←   " + _summary(self.doc[group].get(key, {}))
        item.setText(text)
        item.setToolTip(escape(text))

    def _show_port(self):
        self.updating = True
        item = self.ports.currentItem()
        self.mode.clear()
        self.mode.addItem("请选择…", "")
        self.mode.setEnabled(item is not None)
        if item:
            group, key = item.data(Qt.UserRole)
            unit = self.units[group][key]
            _short_label(("控制器输入" if group == "inputs" else "电路驱动") + f"   {key} / {unit}", self.port)
            self.mode.addItem("常值", "value")
            if group == "inputs":
                self.mode.addItem("阶跃", "step")
                self.mode.addItem("探针反馈", "probe")
            else:
                self.mode.addItem("控制器输出", "output")
                if unit == "1":
                    self.mode.addItem("PWM", "pwm")
                    self.mode.addItem("反相 PWM", "reverse")
            link = self.doc[group].get(key, {})
            self.mode.setCurrentIndex(self.mode.findData(_mode(link)))
        else:
            self.port.setText("未找到端口" if self.ports.count() else "请先载入模型")
            link = {}
        self._fill_link(link)
        self.updating = False

    def _fill_link(self, link):
        mode = self.mode.currentData()
        mapped = mode in ("probe", "output", "pwm", "reverse")
        self.form.setRowVisible(self.endpoint, mapped)
        for line in (self.initial, self.at):
            self.form.setRowVisible(line, mode == "step")
        self.form.setRowVisible(self.number, mode in ("value", "step"))
        self.form.labelForField(self.number).setText("终值" if mode == "step" else "设定值")
        self.endpoint.clear()
        if mapped:
            group, key = self.ports.currentItem().data(Qt.UserRole)
            unit = self.units[group][key]
            self.form.labelForField(self.endpoint).setText("探针" if mode == "probe" else "输出")
            self.endpoint.addItem("请选择…", "")
            for name, u in self.targets[group].items():
                if u == unit:
                    self.endpoint.addItem(f"{name} / {u}", name)
                    self.endpoint.setItemData(self.endpoint.count()-1, escape(name), Qt.ToolTipRole)
            endpoint = link.get("pwm" if mode == "reverse" else mode)
            self.endpoint.setCurrentIndex(max(0, self.endpoint.findData(endpoint)))
        self.number.setText(str(link.get("value", "")))
        self.initial.setText(str(link.get("initial", "")))
        at = link.get("at_ns", "")
        self.at.setText(_scaled(at, 6) if isinstance(at, int) else at)
        message = {
            "": "逐项选择输入与驱动来源。1 表示无量纲。",
            "value": "固定数值，门控只接受 0 或 1。",
            "step": "从切换时刻起，在首个控制采样点应用终值。",
            "probe": "先采样，再更新驱动。只显示同单位探针。",
            "output": "每拍保持至下次更新。门控只接受 0 或 1。",
            "pwm": "占空比取无量纲输出，范围 0 到 1。每拍开始时先导通。",
            "reverse": "与同一输出的正向 PWM 互补，不含死区。",
        }[mode]
        if mapped and self.endpoint.count() == 1:
            message = "没有相同单位的来源，请核对电路探针和逻辑端口。"
        self.note.setText(message)

    def _new_source(self):
        if not self.updating:
            self.updating = True
            self._fill_link({})
            self.updating = False
            self._edit_link()

    def _edit_link(self):
        if self.updating:
            return
        item = self.ports.currentItem()
        group, key = item.data(Qt.UserRole)
        mode, source = self.mode.currentData(), self.endpoint.currentData()
        unit = self.units[group][key]

        def number(line):
            try:
                return parse_quantity(line.text(), key, unit if unit != "1" else None)
            except ValueError:
                return line.text()

        if mode in ("probe", "output"):
            link = {mode: source}
        elif mode in ("pwm", "reverse"):
            link = {"pwm": source, "invert": mode == "reverse"}
        elif mode == "step":
            try:
                ns = _ns(self.at.text(), 6, "阶跃切换时刻")
            except ValueError:
                ns = self.at.text()
            link = {"initial": number(self.initial), "at_ns": ns, "value": number(self.number)}
        else:
            link = {"value": number(self.number)} if mode else {}
        self.doc[group][key] = link
        self._port_text(item)
        self.changed.emit()

    def _add_param(self, obj, key, title, unit):
        self.fields.append((obj, key, f"{obj['id']}   {title}", unit))
        item = QListWidgetItem()
        self._param_text(item, self.fields[-1])
        self.params.addItem(item)

    def _param_text(self, item, field_data):
        obj, key, name, unit = field_data
        value = obj.get(key, 0)
        formatted = quantity(value, unit) if unit and not isinstance(value, str) else str(value)
        item.setText(f"{name}     {formatted}")
        item.setToolTip(escape(item.text()))

    def _show_param(self):
        row = self.params.currentRow()
        self.param.setEnabled(row >= 0)
        with QSignalBlocker(self.param):
            if row < 0:
                self.param.clear()
                self.parameter.setText("无匹配的参数")
                return
            obj, key, title, unit = self.fields[row]
            _short_label(title + (f" / {unit}" if unit else ""), self.parameter)
            self.param.setText(str(obj.get(key, 0)))

    def _edit_param(self, text):
        row = self.params.currentRow()
        obj, key, title, unit = self.fields[row]
        try:
            obj[key] = parse_quantity(text, title, unit)
        except ValueError:
            obj[key] = text
        self._param_text(self.params.currentItem(), self.fields[row])
        self.changed.emit()

    def data(self):
        for key, title in (("circuit", "电路"), ("logic", "Logic 逻辑图 v2")):
            if not self.doc[key]:
                self.setCurrentIndex(0)
                raise ValueError("请先载入" + title + "。")
        duration, step, period = self._times()
        for i in range(self.ports.count()):
            group, key = self.ports.item(i).data(Qt.UserRole)
            link = self.doc[group].get(key)
            if not link or any(not link.get(k) for k in ("output", "probe", "pwm") if k in link) or any(
                isinstance(link.get(k), str) for k in ("value", "at_ns", "initial")
            ):
                self.filter_ports.clear()
                self.ports.setCurrentRow(i)
                self.setCurrentIndex(1)
                raise ValueError(f"请核对 {key} 的来源、数值和切换时刻。")
        for i, (obj, key, name, unit) in enumerate(self.fields):
            if isinstance(obj.get(key), str):
                self.filter_params.clear()
                self.params.setCurrentRow(i)
                self.setCurrentIndex(2)
                raise ValueError(f"请核对参数 {name} 的数值和单位。")
        data = deepcopy(self.doc)
        if "schematic" in data:
            data["schematic"] = self.schematic()
        data["name"] = self.name.text()
        data["logic"]["sample_ns"] = period
        data["settings"] = {"duration_ns": duration, "step_ns": step, "substeps": self.substeps.value(),
                            "method": self.method.currentData()}
        return data

    def schematic(self):
        if "schematic" in self.doc:
            from .loop import refresh_schematic
            return refresh_schematic(self.doc["schematic"], self.doc["circuit"])
        return None

    def logic_for_editing(self):
        graph = deepcopy(self.doc["logic"])
        if graph:
            graph["sample_ns"] = _ns(self.period.text(), 3, "控制周期")
        return graph or None
