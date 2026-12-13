"""Browse an in-memory recording, including channels not yet observed."""

from html import escape

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QLabel, QSlider, QTableView, QVBoxLayout,
)

from .recording import Recording


class Channels(QAbstractTableModel):
    headers = ("信号 ID", "信号名称", "值", "单位", "质量", "采样时刻 / ns")

    def __init__(self, recording: Recording):
        super().__init__()
        self.recording = recording
        self.latest = {}

    def seek(self, index: int):
        self.latest = self.recording.frame(index)
        self.dataChanged.emit(self.index(0, 2), self.index(self.rowCount() - 1, 5))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.recording.project.signals)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.headers[section] if orientation == Qt.Horizontal else str(section + 1)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        signal = self.recording.project.signals[index.row()]
        sample = self.latest.get(signal.id)
        if sample is None:
            row = (signal.id, signal.name, "—", signal.unit, "尚无数据", "—")
        else:
            row = (
                signal.id, signal.name, str(sample.value), signal.unit,
                sample.quality, str(sample.timestamp_ns),
            )
        value = row[index.column()]
        return escape(value) if role == Qt.ToolTipRole else value


class Preview(QDialog):
    def __init__(self, parent, recording: Recording):
        super().__init__(parent)
        self.setObjectName("recordingPreview")
        self.setStyleSheet("QDialog#recordingPreview { background: white; }")
        self.setWindowTitle("录制数据查看  ·  " + recording.project.name)
        self.resize(900, 480)
        layout = QVBoxLayout(self)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setAccessibleName("采样时刻")
        self.slider.setRange(0, len(recording.times) - 1)
        self.slider.setValue(self.slider.maximum())
        self.slider.valueChanged.connect(self.seek)
        layout.addWidget(self.slider)
        table = QTableView()
        self.model = Channels(recording)
        table.setModel(self.model)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.horizontalHeader().setMinimumSectionSize(115)
        layout.addWidget(table)
        layout.addWidget(QLabel("按时间点逐帧浏览。表中保留各信号最近一次采样的时间和质量。"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("打开当前帧")
        buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.seek(self.slider.value())

    def seek(self, index: int):
        self.model.seek(index)
        times = self.model.recording.times
        self.status.setText(
            f"第 {index + 1} / {len(times)} 帧     ·     {times[index]} ns"
            f"     ·     已采集 {len(self.model.latest)} / {self.model.rowCount()} 个信号"
        )
