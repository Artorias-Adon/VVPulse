"""Window-modal read-only lens over the Designer scene and frozen projects."""

from concurrent.futures import CancelledError, Future
from json import dumps
from threading import Event, Thread

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGraphicsView, QHBoxLayout, QHeaderView, QLabel,
    QPlainTextEdit, QPushButton, QSizePolicy, QTableView, QVBoxLayout,
)

from .design_checks import Advice, CheckError, Crossing, RouteIssue, TEXT_LIMIT, inspect_design

MODES = ("图面检查", "映射预检", "改名建议")
CODES = {
    "unknown_source": "未知源", "unknown_target": "未知目标", "unit_mismatch": "单位不符",
    "duplicate_source": "重复源", "duplicate_target": "重复目标", "ok": "通过",
    "keep": "保留", "review": "待核对", "suggest": "建议",
    "same_id_same_attrs": "同 ID 同属性", "unique_manual_match": "人工指定且属性一致",
    "same_id_changed": "同 ID 属性已变", "manual_missing": "未指定目标",
    "target_missing": "目标不存在", "target_locked": "目标已锁定",
    "attr_mismatch": "设备或单位不符", "target_contention": "目标有争用",
}


def quote(key):
    # Qt renders these as space/line breaks. Show JSON escapes to keep
    # otherwise indistinguishable IDs distinct and reusable as input.
    return (dumps(key, ensure_ascii=False).replace("\xa0", "\\u00a0")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def title(row):
    if isinstance(row, RouteIssue):
        return "未检查 · " + row.message()
    if isinstance(row, Crossing):
        a, i = row.horizontal
        b, j = row.vertical
        return f"交叉 · 横线 {a+1} 段 {i+1} × 竖线 {b+1} 段 {j+1}"
    if isinstance(row, Advice):
        target = quote(row.target) if row.target is not None else "未指定"
        return f"{CODES[row.status]} · {quote(row.source)} → {target}"
    return f"重叠 · {quote(row[0])} / {quote(row[1])}"


def signal_text(index, key):
    if key is None:
        return "未指定"
    if key not in index:
        return f"{quote(key)} 不存在"
    i, s = index[key]
    unit = quote(s.unit) if s.unit else "未填"
    return f"信号 {i+1}  {quote(s.id)}  设备 {quote(s.node)}  单位 {unit}  {quote(s.name)}"


class Rows(QAbstractListModel):
    report = None

    def replace(self, report):
        self.beginResetModel()
        self.report = report
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or self.report is None else len(self.report.rows)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role == Qt.DisplayRole:
            return title(self.report.rows[index.row()])


class Lens(QGraphicsView):
    """Highlight originals without modifying the scene, editor selection or undo."""

    def __init__(self, canvas):
        super().__init__(canvas.scene())
        self.canvas = canvas
        self.original_transform = canvas.transform()
        self.original_center = canvas.mapToScene(canvas.viewport().rect().center())
        self.original_rect = canvas.sceneRect()
        self.setInteractive(False)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setRenderHint(QPainter.Antialiasing)
        self.setAccessibleName("原图定位预览")
        self.setMinimumSize(100, 80)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.reset_view()

    def reset_view(self):
        self.boxes, self.paths, self.hit = [], [], None
        self.setTransform(self.original_transform)
        self._restore_center()
        self.viewport().update()

    def _restore_center(self):
        # A view has its own scrolling extent. Include the whole lens viewport
        # at the saved scene centre even when it is larger than the editor.
        extent = self.mapToScene(self.viewport().rect()).boundingRect()
        extent.moveCenter(self.original_center)
        self.setSceneRect(self.original_rect.united(extent))
        self.centerOn(self.original_center)
        # centerOn uses a floating viewport centre and integral scroll bars.
        # Align the actual viewport pixels, including odd/even size changes.
        error = self.mapFromScene(self.original_center) - self.viewport().rect().center()
        for bar, delta in ((self.horizontalScrollBar(), error.x()),
                           (self.verticalScrollBar(), error.y())):
            bar.setValue(bar.value() + delta)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.canvas is not None and not (self.boxes or self.paths or self.hit):
            self._restore_center()

    def locate(self, keys=(), wires=(), point=None):
        self.reset_view()
        for key in keys:
            card = self.canvas.cards[key]
            self.boxes.append(card.sceneBoundingRect())
        self.paths = [self.canvas.wires[i].path.path() for i in wires]
        if point is not None:
            x, y = point
            self.hit = QRectF(x-9, y-9, 18, 18)
            area = self.hit.adjusted(-85, -52, 85, 52)
        elif self.boxes:
            area = self.boxes[0]
            for rect in self.boxes[1:]:
                area = area.united(rect)
        else:
            return
        self.fitInView(area.adjusted(-16, -16, 16, 16), Qt.KeepAspectRatio)

    def drawForeground(self, painter, rect):
        painter.save()
        painter.setBrush(Qt.NoBrush)
        for i, item in enumerate(self.paths or self.boxes):
            pen = QPen(QColor("#f68535" if i == 0 else "#4096ff"), 3)
            pen.setCosmetic(True)
            painter.setPen(pen)
            if self.paths:
                painter.drawPath(item)
            else:
                painter.drawRect(item.adjusted(-4*i, -4*i, 4*i, 4*i))
        if self.hit:
            painter.setPen(QPen(QColor("#db385c"), 2))
            painter.drawEllipse(self.hit)
        painter.restore()


def _compute(future, stop, *args):
    # Worker owns no Qt references. The GUI polls the Future while visible.
    try:
        future.set_result(inspect_design(*args, stop=stop))
    except CancelledError:
        future.cancel()
    except CheckError as exc:
        future.set_exception(CheckError(str(exc)))
    except Exception:
        future.set_exception(CheckError("检查失败，请核对图面与输入后重试。"))


def _label(text):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


class CheckPreview(QDialog):
    def __init__(self, editor, original):
        super().__init__(editor)
        self.setWindowTitle("设计检查 · 只读预览")
        self.setWindowModality(Qt.WindowModal)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(860, 540)
        self.setMinimumSize(560, 360)
        self.original = original
        self.project = editor.design.project
        self.job = None
        self.timer = QTimer(self, interval=25)
        self.timer.timeout.connect(self.poll)
        box = QVBoxLayout(self)
        bar = QHBoxLayout()
        box.addLayout(bar)
        self.mode = QComboBox()
        self.mode.setAccessibleName("检查类型")
        self.mode.addItems(MODES)
        bar.addWidget(self.mode)
        self.run = QPushButton("开始检查")
        self.run.clicked.connect(self.start)
        bar.addWidget(self.run)
        self.cancel = QPushButton("取消计算")
        self.cancel.clicked.connect(self.stop)
        bar.addWidget(self.cancel)
        bar.addStretch()
        self.dark = QCheckBox("深色")
        self.dark.setChecked(self.palette().window().color().lightness() < 128)
        self.dark.toggled.connect(self.theme)
        bar.addWidget(self.dark)
        close = QPushButton("返回编辑")
        close.clicked.connect(self.reject)
        bar.addWidget(close)
        self.note = _label("")
        box.addWidget(self.note)
        self.input = QPlainTextEdit()
        self.input.setAccessibleName("人工候选，每行一对原始 ID")
        self.input.setTabChangesFocus(True)
        self.input.setFixedHeight(62)
        self.input.setPlaceholderText('每行一个 JSON 数组，例如 ["原始 ID","当前 ID"]')
        box.addWidget(self.input)
        body = QHBoxLayout()
        box.addLayout(body, 1)
        self.rows = Rows(self)
        # A fixed-height table has no per-item layout pass. Keep all source
        # indexes addressable, but only format rows requested by the viewport.
        self.list = QTableView()
        self.list.setAccessibleName("上次成功报告")
        self.list.setShowGrid(False)
        self.list.setWordWrap(False)
        self.list.setSelectionMode(QTableView.SingleSelection)
        self.list.horizontalHeader().hide()
        self.list.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        header = self.list.verticalHeader()
        header.hide()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setDefaultSectionSize(max(28, self.list.fontMetrics().height()+10))
        self.list.setMinimumWidth(100)
        self.list.setModel(self.rows)
        self.list.selectionModel().currentChanged.connect(self.locate)
        body.addWidget(self.list, 5)
        self.lens = Lens(editor.canvas)
        body.addWidget(self.lens, 6)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("原对象与检查原因")
        self.detail.setFixedHeight(78)
        box.addWidget(self.detail)
        bottom = QHBoxLayout()
        box.addLayout(bottom)
        self.status = _label("")
        bottom.addWidget(self.status, 1)
        self.back = QPushButton("回退定位")
        self.back.clicked.connect(self.reset_view)
        bottom.addWidget(self.back)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.input.textChanged.connect(self.edited)
        self.theme()
        self.mode_changed()
        self.start()

    def theme(self):
        dark = self.dark.isChecked()
        paper, ink, line, selected = (
            ("#19293b", "#edf5fc", "#405973", "#175957") if dark else
            ("#ffffff", "#163451", "#bccddb", "#d7f3ee"))
        self.lens.setBackgroundBrush(QColor("#101c2b" if dark else "#f4f8fb"))
        self.setStyleSheet(f"""
            QDialog, QLabel, QCheckBox, QComboBox, QAbstractItemView, QPlainTextEdit,
            QPushButton {{background: {paper}; color: {ink}; font-size: 13px;}}
            QAbstractItemView, QPlainTextEdit, QPushButton, QComboBox {{
                border: 1px solid {line}; border-radius: 4px; padding: 4px;
                selection-background-color: {selected}; selection-color: {ink}; }}
            QTableView::item {{ padding: 4px; }}
            QPushButton:hover, QPushButton:focus {{background: {selected};}}
            QPushButton:disabled {{color: #8396a8; background: {paper};}}
        """)

    def edited(self):
        if self.rows.report is not None:
            self.message("输入已变，仍显示上次报告")

    def message(self, text):
        self.status.setText(text)
        self.status.setToolTip(text)

    def mode_changed(self):
        self.input.clear()
        self.rows.replace(None)
        self.reset_view()
        mode = self.mode.currentIndex()
        self.input.setVisible(mode != 0)
        self.note.setText((
            "卡片正面积重叠与正交中心线内部交叉 · 选择报告行定位原图",
            "打开时 → 当前草稿 · 每行一对 ID，仅预检，不写入映射",
            "打开时 → 当前草稿 · 仅人工指定，留空查看未指定项，不会自动改名",
        )[mode])
        self.message("等待检查")

    def reset_view(self):
        self.list.setCurrentIndex(QModelIndex())
        self.detail.clear()
        self.lens.reset_view()
        self.back.setEnabled(False)

    def locate(self, index):
        if not index.isValid() or not self._current():
            return
        report = self.rows.report
        row = report.rows[index.row()]
        lines = [title(row)]
        if isinstance(row, Crossing):
            lines[0] += f"  {row.point}"
            wires = [row.horizontal[0], row.vertical[0]]
            for i in wires:
                link = self.project.links[i]
                lines.append(f"连线 {i+1}  {quote(link.source)} → {quote(link.target)}  {quote(link.label)}")
                if i in report.omitted:
                    nums = "、".join(str(j+1) for j in report.omitted[i])
                    lines.append(f"仅略过重合端点的第 {nums} 段，段号按原路径。")
            self.lens.locate(wires=wires, point=row.point)
        elif isinstance(row, RouteIssue):
            link = self.project.links[row.wire]
            lines.append(f"{quote(link.source)} → {quote(link.target)}  {quote(link.label)}")
            lines.append("请核对该连线的路径。其余有效连线已继续检查。")
            self.lens.locate((link.source, link.target))
        elif isinstance(row, Advice):
            if row.line:
                lines[0] = f"第 {row.line} 行  " + lines[0]
            lines[0] += "  " + "、".join(CODES[r] for r in row.reasons)
            lines.append("打开时  " + signal_text(report.old, row.source))
            lines.append("当前目标  " + signal_text(report.new, row.target))
            if row.status == "review" and row.source in report.new:
                lines.append("当前同 ID  " + signal_text(report.new, row.source))
            target = report.new.get(row.target)
            if target is None and row.status == "review":
                target = report.new.get(row.source)
            if target is None:
                lines.append("当前图没有对应对象，请核对上方原始记录。")
            self.lens.locate([target[1].node] if target else [])
        else:
            for key in row:
                node = report.nodes[key]
                lines.append(f"设备 {quote(key)}  {quote(node.name)}  {(node.x, node.y)}")
            self.lens.locate(row)
        self.detail.setPlainText("\n".join(lines))
        self.back.setEnabled(True)

    def busy(self, active):
        self.mode.setEnabled(not active)
        self.run.setEnabled(not active)
        self.cancel.setEnabled(active)
        self.input.setReadOnly(active)

    def _current(self):
        if self.project is None:
            return False
        editor = self.parent()
        if not editor.session_valid():
            return False
        if editor.design.project is not self.project:
            self.reject()
            return False
        return True

    def start(self):
        if self.job or not self._current():
            return
        if self.input.document().characterCount() > TEXT_LIMIT + 1:
            self.message("输入超过 4 MiB，请缩小候选表。")
            return
        future, stop = Future(), Event()
        self.job = (future, stop)
        self.destroyed.connect(stop.set)
        self.message("正在后台检查…")
        self.busy(True)
        # toPlainText converts non-breaking spaces to ASCII spaces.
        raw = self.input.document().toRawText().replace("\u2029", "\n")
        args = (future, stop, self.original, self.project, self.mode.currentIndex(), raw)
        try:
            Thread(target=_compute, args=args, daemon=True, name="DesignerChecks").start()
        except RuntimeError:
            self.finish()
            self.message("无法启动后台检查，请稍后重试。")
            return
        self.timer.start()

    def poll(self):
        if self.job is None or not self._current() or not self.job[0].done():
            return
        future, stop = self.job
        self.finish()
        if stop.is_set() or not self._current() or self.job is not None:
            return
        try:
            report = future.result()
        except CheckError as exc:
            self.message(str(exc) + ("  仍显示上次报告" if self.rows.report else ""))
            return
        self.reset_view()
        self.rows.replace(report)
        count = len(report.rows)
        if report.invalid:
            self.message(f"检查不完整 · {report.invalid} 条路径无效，见报告末尾 · 共 {count} 项")
        elif report.omitted:
            self.message(f"图面检查 · {count} 项 · {len(report.omitted)} 条线略过重复端点，保留原段号")
        elif count:
            self.message(f"{MODES[report.mode]} · 共 {count} 项，选择行查看原对象")
        else:
            self.message(("未发现重叠或交叉", "没有候选行", "打开时没有信号")[report.mode])
        if count:
            self.list.setCurrentIndex(self.rows.index(0))

    def finish(self):
        self.timer.stop()
        self.destroyed.disconnect(self.job[1].set)
        self.job = None
        self.busy(False)

    def stop(self):
        if self.job:
            self.job[1].set()
            self.finish()
            self.message("已取消，保留上次报告" if self.rows.report else "已取消")

    def done(self, result):
        if self.project is None:
            return
        self.project = self.original = None
        self.stop()
        self.run.setEnabled(False)
        self.setEnabled(False)
        self.rows.replace(None)
        self.input.clear()
        self.detail.clear()
        self.message("")
        self.lens.boxes, self.lens.paths, self.lens.hit = [], [], None
        self.lens.setScene(None)
        self.lens.canvas = None
        super().done(result)
