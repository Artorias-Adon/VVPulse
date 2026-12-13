"""Explicit local CSV selection, column preview and conversion for VVPhmi recordings."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from .vvphmi import ConversionError, convert, inspect_columns


class ImportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入 VVPhmi 数据记录")
        self.resize(740, 480)
        self.source = self.preview = self.future = self.destination = self.analysis_path = None
        self.analyze = self.closing = False
        self.cancel = Event()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.poll = QTimer(self)
        self.poll.setInterval(40)
        self.poll.timeout.connect(self.collect)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("只列出标题以（V）结尾的电压列。按原表列号核对，时间为第 1 列。"))
        self.choose = QPushButton("选择数据记录 CSV…")
        self.choose.clicked.connect(self.select_source)
        layout.addWidget(self.choose)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("原表列号", "第 1 个值 / V", "第 2 个值 / V", "第 3 个值 / V"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)
        columns = QHBoxLayout()
        self.drive, self.measured = QComboBox(), QComboBox()
        for title, box in (("输入电压", self.drive), ("实测输出电压", self.measured)):
            columns.addWidget(QLabel(title))
            box.setPlaceholderText("请选择原表列号")
            box.currentIndexChanged.connect(self.controls)
            columns.addWidget(box, 1)
        layout.addLayout(columns)
        self.status = QLabel("先选择本地文件。预览只显示列号和数值，原始名称及日期不会写入结果。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)
        actions = QHBoxLayout()
        self.stop = QPushButton("取消操作")
        self.stop.clicked.connect(self.interrupt)
        self.save = QPushButton("仅转换…")
        self.save.clicked.connect(self.save_only)
        self.run = QPushButton("转换并分析…")
        self.run.clicked.connect(self.save_and_analyze)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        actions.addWidget(self.stop)
        actions.addStretch()
        actions.addWidget(self.save)
        actions.addWidget(self.run)
        layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.controls()

    def controls(self):
        busy = self.future is not None
        self.choose.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.stop.setVisible(busy)
        self.stop.setEnabled(not self.cancel.is_set())
        for box in (self.drive, self.measured):
            box.setEnabled(not busy and self.preview is not None)
        a, b = self.drive.currentData(), self.measured.currentData()
        ready = not busy and self.preview is not None and a is not None and b is not None and a != b
        self.save.setEnabled(ready)
        self.run.setEnabled(ready)

    def submit(self, function, *args, **kwargs):
        self.cancel = Event()
        self.future = self.pool.submit(function, *args, cancel=self.cancel, **kwargs)
        self.controls()
        self.poll.start()

    def select_source(self):
        name, _ = QFileDialog.getOpenFileName(self, "选择 VVPhmi 数据记录", "", "CSV (*.csv)")
        if not name:
            return
        self.source = Path(name)
        self.preview = self.destination = None
        self.drive.clear()
        self.measured.clear()
        self.table.setRowCount(0)
        self.status.setText("正在读取电压列和前三行数据…")
        self.submit(inspect_columns, self.source)

    def populate(self):
        self.table.setRowCount(len(self.preview.columns))
        for i, col in enumerate(self.preview.columns):
            label = f"第 {col} 列（V）"
            for box in (self.drive, self.measured):
                box.addItem(label, col)
            self.table.setItem(i, 0, QTableWidgetItem(label))
            for j, sample in enumerate(self.preview.examples, 1):
                self.table.setItem(i, j, QTableWidgetItem(sample[i]))
        self.drive.setCurrentIndex(-1)
        self.measured.setCurrentIndex(-1)
        self.status.setText("请选择两个不同的电压列。保存前会检查全部数据，仅转换可供电路分析使用。")

    def save_only(self):
        self.convert_to_file(False)

    def save_and_analyze(self):
        self.convert_to_file(True)

    def convert_to_file(self, analyze):
        if not self.save.isEnabled():
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "保存到新的 CSV", "measurements.csv", "CSV (*.csv)",
            options=QFileDialog.DontConfirmOverwrite,
        )
        if not name:
            return
        a, b = self.drive.currentData(), self.measured.currentData()
        suffix = "保存后将打开一阶 RC 分析。" if analyze else "保存后可与电路模型配对使用。"
        if QMessageBox.question(
            self, "确认转换", f"输入取第 {a} 列，实测输出取第 {b} 列。\n"
            f"新文件将包含相对时间和两列电压，不会覆盖已有文件。{suffix}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.destination = Path(name)
        self.analyze = analyze
        self.status.setText("正在检查记录并转换到新文件…")
        self.submit(convert, self.source, self.destination, a, b, preview=self.preview)

    def interrupt(self):
        self.cancel.set()
        self.stop.setEnabled(False)
        self.status.setText("正在取消操作…")

    def collect(self):
        if self.future is None or not self.future.done():
            return
        self.poll.stop()
        future, self.future = self.future, None
        try:
            result = future.result()
        except CancelledError:
            self.status.setText("已取消。")
        except ConversionError as exc:
            self.status.setText(str(exc))
        except Exception:
            self.status.setText("操作失败，请检查数据和目录权限。")
        else:
            if self.destination is None:
                if not self.cancel.is_set():
                    self.preview = result
                    self.populate()
                else:
                    self.status.setText("已取消。")
            elif not self.closing:
                self.status.setText(f"已保存 {result} 行。")
                if self.analyze and not self.cancel.is_set():
                    self.analysis_path = self.destination
                    self.accept()
        self.controls()
        if self.closing:
            self.reject()

    def done(self, result):
        if self.future is not None:
            self.closing = True
            self.interrupt()
            return
        self.shutdown()
        super().done(result)

    def shutdown(self):
        self.cancel.set()
        self.poll.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)


def import_recording(parent) -> Path | None:
    """Return only a successfully created file selected for immediate RC analysis."""
    dialog = ImportDialog(parent)
    try:
        return dialog.analysis_path if dialog.exec() else None
    finally:
        dialog.shutdown()
        dialog.deleteLater()
