"""Explicit source selection and per-channel excitation settings."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTabWidget, QVBoxLayout,
    QWidget,
)

from .circuit import Circuit, MAX_SUBSTEPS, METHODS
from .excitation import Excitation, Wave
from .model import _timestamp

METHOD_LABELS = {"be": "后向欧拉", "trapezoidal": "隐式梯形"}

STYLE = """
QDialog {background:#f5f8fb;}
QLabel {color:#183650; background:transparent; font-size:14px;}
QCheckBox {color:#183650; font-size:14px;}
QLabel#heading {font-size:20px; font-weight:700;}
QLabel#hint {color:#506a82; font-size:13px;}
QLabel#error {color:#a33e18;}
QTabWidget::pane, QScrollArea {border:0; background:white;}
QTabBar::tab {padding:9px 18px; color:#425e77; background:#e2eaf1;}
QTabBar::tab:selected {background:#143b59; color:white;}
QWidget#panel {background:white;}
QLineEdit, QSpinBox, QComboBox {color:#163452; background:white; border:1px solid #c1d2df;
 border-radius:4px; padding:6px; font-size:14px;}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPushButton:focus {border:1px solid #007f77;}
QLineEdit:disabled {border-color:transparent; background:#f0f4f7;}
QPushButton {padding:8px 15px; color:#163452; border:1px solid #c1d2df; background:white;
 border-radius:5px; font-size:14px;}
QPushButton:hover {border:1px solid #007f77;}
QPushButton#primary {background:#007f77; color:white; border-color:#007f77;}
"""


def label(text, style=""):
    widget = QLabel()
    widget.setTextFormat(Qt.PlainText)
    widget.setText(text)
    widget.setObjectName(style)
    return widget


def choose_action(parent):
    dialog = QDialog(parent)
    dialog.setStyleSheet(STYLE)
    dialog.setWindowTitle("仿真与测量")
    dialog.setMinimumWidth(440)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 20, 22, 20)
    layout.setSpacing(5)
    layout.addWidget(label("选择起点", "heading"))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    panel = QWidget()
    options = QVBoxLayout(panel)
    options.setContentsMargins(0, 0, 0, 0)
    options.setSpacing(5)
    scroll.setWidget(panel)
    layout.addWidget(scroll)
    dialog.resize(510, 540)
    for code, title, hint in (
        (2, "绘制或编辑电路", "从空白原理图开始，或打开已有电路继续编辑。"),
        (4, "闭环实验", "打开 .loop.json，或连接电路、Logic 控制器与设备图。"),
        (1, "打开电路模型或 RC 测量", "选择 .circuit.json 配置仿真，或选 CSV 做一阶 RC 分析。"),
        (5, "数据核查与误差对照", "预检原始时钟与量程，核对验证区间或比较粗细步长。"),
        (3, "转换 VVPhmi 记录", "从本地数据记录 CSV 选择电压列，转换到新文件。"),
    ):
        button = QPushButton(title)
        if code == 2:
            button.setObjectName("primary")
        button.clicked.connect(lambda checked=False, result=code: dialog.done(result))
        options.addWidget(button)
        detail = label(hint, "hint")
        detail.setWordWrap(True)
        options.addWidget(detail)
        options.addSpacing(3)
    cancel = QPushButton("取消")
    cancel.clicked.connect(dialog.reject)
    layout.addWidget(cancel, alignment=Qt.AlignRight)
    try:
        return dialog.exec()
    finally:
        dialog.deleteLater()


class Channel:
    def __init__(self, grid, row, name, units):
        self.name = name
        self.mode = QComboBox()
        self.mode.setAccessibleName(f"{name} 波形")
        for title, shape in (("常值", "constant"), ("阶跃", "step"), ("正弦", "sine"), ("PWM", "pwm")):
            if units == "0/1" and shape == "sine":
                continue
            self.mode.addItem(title, shape)
        title = label(f"{name}  /  {units}")
        title.setToolTip(title.text())
        title.setMaximumWidth(175)
        grid.addWidget(title, row, 0)
        grid.addWidget(self.mode, row, 1)
        self.fields = []
        for column in range(4):
            field = QLineEdit()
            field.setMinimumWidth(74)
            grid.addWidget(field, row, column + 2)
            self.fields.append(field)
        self.history = {}
        self.current = None
        self.mode.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        if self.current:
            self.history[self.current] = [field.text() for field in self.fields]
        self.current = self.mode.currentData()
        titles = {
            "constant": ["常值"],
            "step": ["切换前", "切换后", "切换时刻 / s"],
            "sine": ["偏置", "幅值", "频率 / Hz"],
            "pwm": ["低电平", "高电平", "频率 / Hz", "占空比 / %"],
        }[self.current]
        values = self.history.get(self.current, ["", "", "", ""])
        for i, field in enumerate(self.fields):
            active = i < len(titles)
            field.setEnabled(active)
            field.setAccessibleName(f"{self.name} {titles[i]}" if active else "")
            field.setText(values[i])
            field.setPlaceholderText(titles[i] if active else "")
            field.setToolTip(titles[i] if active else "")

    def wave(self):
        a, b, rate, duty = (f.text() for f in self.fields)
        try:
            return Wave(self.current, float(a), float(b) if self.current != "constant" else 0.0,
                        _timestamp(rate) if self.current == "step" else 0,
                        float(rate) if self.current in ("sine", "pwm") else 0.0,
                        float(duty) if self.current == "pwm" else 50.0)
        except ValueError as exc:
            raise ValueError(f"{self.name} · 请填写所有启用的数值参数，时间精确到纳秒") from exc


class RunConfig(QDialog):
    def __init__(self, parent, circuit: Circuit, *, prefer_csv=False):
        super().__init__(parent)
        self.circuit = circuit
        self.source = None
        self.path = None
        self.setWindowTitle("运行设置  ·  " + circuit.name)
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(460)
        self.resize(890, 555)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(8)
        layout.addWidget(label("运行设置", "heading"))
        layout.addWidget(label(f"{len(circuit.elements)} 个元件    ·    {len(circuit.channels)} 路驱动"
                               f"    ·    {len(circuit.probes)} 个探针    ·    本地离线计算", "hint"))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        synthetic = QWidget()
        synthetic.setObjectName("panel")
        self.tabs.addTab(synthetic, "生成激励")
        body = QVBoxLayout(synthetic)
        params = QHBoxLayout()
        self.step = QLineEdit("0.0001")
        self.duration = QLineEdit("0.1")
        for title, field in (("采样步长 / s", self.step), ("总时长 / s", self.duration)):
            params.addWidget(label(title))
            field.setAccessibleName(title)
            params.addWidget(field)
        body.addLayout(params)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(94)
        panel = QWidget()
        panel.setObjectName("panel")
        scroll.setWidget(panel)
        body.addWidget(scroll)
        grid = QGridLayout(panel)
        grid.setAlignment(Qt.AlignTop)
        for i, title in enumerate(("通道 / 单位", "波形", "初值 / 偏置 / 低", "终值 / 幅值 / 高",
                                   "时刻 s / 频率 Hz", "占空比 %")):
            grid.addWidget(label(title, "hint"), 0, i)
        self.channels = []
        for i, name in enumerate(circuit.channels, 1):
            units = sorted({{"V": "V", "I": "A", "S": "0/1"}[item.kind]
                            for item in circuit.elements if item.channel == name})
            self.channels.append(Channel(grid, i, name, " · ".join(units)))
        if not self.channels:
            grid.addWidget(label("全部源均为固定值，只需指定采样步长和时长。"), 1, 0, 1, 6)
        self.align_edges = QCheckBox("补齐阶跃和 PWM 边沿")
        self.align_edges.setChecked(bool(self.channels))
        self.align_edges.setEnabled(bool(self.channels))
        body.addWidget(self.align_edges)
        self.grid_hint = label("", "hint")
        self.grid_hint.setWordWrap(True)
        # QTabWidget does not account for word-wrapping when calculating its
        # minimum height. Reserve three lines so the channel grid never overlaps.
        self.grid_hint.setMinimumHeight(3 * self.grid_hint.fontMetrics().lineSpacing() + 12)
        self.grid_hint.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        body.addWidget(self.grid_hint)
        self.align_edges.toggled.connect(self.update_grid_hint)
        self.step.textChanged.connect(self.update_grid_hint)
        self.duration.textChanged.connect(self.update_grid_hint)
        self.update_grid_hint()
        recording = QWidget()
        recording.setObjectName("panel")
        self.tabs.addTab(recording, "载入测量 CSV")
        fields = QVBoxLayout(recording)
        note = label("保留原始时间点，不补边沿。可载入实测记录或上次导出的完整轨迹。", "hint")
        note.setWordWrap(True)
        fields.addWidget(note)
        columns = QScrollArea()
        columns.setWidgetResizable(True)
        names = QWidget()
        names.setObjectName("panel")
        columns.setWidget(names)
        names_layout = QVBoxLayout(names)
        names_layout.setAlignment(Qt.AlignTop)
        for text in ("必填列    " + ", ".join(("time_s", *circuit.channels)),
                     "可选参考    " + ", ".join(f"measured_{p.id} / {p.unit}" for p in circuit.probes)):
            field = label(text)
            field.setWordWrap(True)
            field.setTextInteractionFlags(Qt.TextSelectableByMouse)
            names_layout.addWidget(field)
        fields.addWidget(columns, 1)
        self.file_name = label("尚未选择记录", "hint")
        self.file_name.setWordWrap(True)
        self.file_name.setMinimumWidth(0)
        self.file_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        fields.addWidget(self.file_name)
        pick = QPushButton("选择本地 CSV…")
        pick.setAutoDefault(False)
        pick.clicked.connect(self.pick)
        fields.addWidget(pick, alignment=Qt.AlignLeft)
        self.tabs.setCurrentIndex(1 if prefer_csv else 0)
        footer = QHBoxLayout()
        footer.addWidget(label("积分方法"))
        self.method = QComboBox()
        self.method.setAccessibleName("积分方法")
        self.method.addItem("自动", None)
        for key in METHODS:
            self.method.addItem(METHOD_LABELS[key], key)
        footer.addWidget(self.method, 1)
        footer.addSpacing(12)
        footer.addWidget(label("每区间子步"))
        self.steps = QSpinBox()
        self.steps.setAccessibleName("每个采样间隔的积分子步")
        self.steps.setRange(0, MAX_SUBSTEPS)
        self.steps.setSpecialValueText("自动")
        footer.addWidget(self.steps, 1)
        layout.addLayout(footer)
        hint = label("自动沿用 CSV 中的设置。未指定时用后向欧拉，每区间 1 子步。", "hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.error = label("", "error")
        self.error.setWordWrap(True)
        self.error.hide()
        self.tabs.currentChanged.connect(self.error.hide)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        buttons.button(QDialogButtonBox.Ok).setText("运行仿真")
        buttons.button(QDialogButtonBox.Ok).setDefault(True)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_grid_hint(self):
        try:
            step = _timestamp(self.step.text())
            duration = _timestamp(self.duration.text())
        except ValueError:
            step = duration = 0
        count = (f"基础网格 {duration // step + 1:,} 点。" if step and duration and not duration % step
                 else "时长须为步长的正整数倍。")
        if self.align_edges.isChecked():
            count += "网格外边沿会增加采样点，总计最多 10 万点。PWM 高低电平各至少 1 ns。"
        elif self.channels:
            count += "PWM 每周期至少 4 个间隔，高低电平各至少 1 个间隔。"
        if self.channels:
            count += "正弦每周期至少 4 个间隔。"
        self.grid_hint.setText(count)

    def pick(self):
        name, _ = QFileDialog.getOpenFileName(self, "选择驱动和实测记录", "", "CSV (*.csv)")
        if name:
            self.path = Path(name)
            self.file_name.setText(self.path.name)

    def accept(self):
        self.source = None
        self.error.clear()
        self.error.hide()
        if self.tabs.currentIndex() == 1:
            if self.path is None:
                self.pick()
            if self.path is None:
                return
            self.source = self.path
        else:
            try:
                source = Excitation(_timestamp(self.step.text()), _timestamp(self.duration.text()),
                                    {row.name: row.wave() for row in self.channels},
                                    align_edges=self.align_edges.isChecked())
                source.validate(self.circuit, self.steps.value() or 1)
            except ValueError as exc:
                self.error.setText(str(exc))
                self.error.show()
                return
            self.source = source
        super().accept()
