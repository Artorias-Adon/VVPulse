"""Manual inputs and result preview. No automatic execution on edit."""

import json

from shiboken6 import isValid
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from . import runtime_for
from .compiler import Program, parse_json, read_json


class Preview(QDialog):
    def __init__(self, parent, program: Program):
        super().__init__(parent)
        self.program = program
        self.setWindowTitle("逻辑计算图 · 离线求值")
        self.resize(620, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("将 null 替换为数值，或选择已有的输入文件。"))
        load = QPushButton("选择输入 JSON…")
        load.clicked.connect(self.load_inputs)
        layout.addWidget(load)
        self.editor = QPlainTextEdit()
        self.editor.setPlainText(json.dumps(dict.fromkeys(program.inputs), ensure_ascii=False, indent=2))
        layout.addWidget(self.editor)
        calculate = QPushButton("计算并预览")
        calculate.clicked.connect(self.calculate)
        layout.addWidget(calculate)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        layout.addWidget(self.result)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.submit = buttons.button(QDialogButtonBox.Ok)
        self.submit.setText("在工作台查看")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.editor.textChanged.connect(self.invalidate)
        self.invalidate()

    def invalidate(self):
        self.runtime = None
        self.submit.setEnabled(False)
        self.result.clear()

    def discard(self):
        self.program = None
        for picker in self.findChildren(QFileDialog):
            picker.reject()
        self.editor.clear()
        self.invalidate()
        self.reject()

    def load_inputs(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择输入量", "", "JSON (*.json)")
        if path and isValid(self) and self.program is not None:
            self.invalidate()
            try:
                self.editor.setPlainText(json.dumps(read_json(path), indent=2))
            except (ValueError, OSError) as exc:
                self.result.setPlainText(str(exc))

    def calculate(self):
        if self.program is None:
            return
        self.invalidate()
        try:
            self.runtime = runtime_for(self.program, parse_json(self.editor.toPlainText()))
        except ValueError as exc:
            self.result.setPlainText(str(exc))
            return
        values = {s.name: self.runtime.latest(s.id).value for s in self.runtime.signals_for("out")}
        self.result.setPlainText(json.dumps(values, ensure_ascii=False, indent=2))
        self.submit.setEnabled(True)
