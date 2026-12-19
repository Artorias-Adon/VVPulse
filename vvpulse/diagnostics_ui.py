"""A pull-only Studio diagnostics view. No timer, telemetry or plugin activation."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QGridLayout, QPlainTextEdit, QPushButton, QScrollArea,
    QStackedWidget, QVBoxLayout, QWidget,
)

from .diagnostics import CAPACITY, SUFFIX
from .workspace import label, row, rule
from .workspace_theme import surface


def _ms(ns):
    if ns is None:
        return "—"
    if 0 < ns < 1000:
        return "< 0.001 ms"
    return f"{ns / 1_000_000:.3f} ms"


class _Trend(QWidget):
    def __init__(self, theme):
        super().__init__()
        self.setMinimumHeight(132)
        self.theme = theme
        self.series = ()
        self.setAccessibleName("最近批次处理耗时，按先后顺序排列")

    def paintEvent(self, event):
        t = self.theme
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.fillRect(self.rect(), QColor(t.canvas))
            painter.setPen(QColor(t.muted))
            if not self.series:
                painter.drawText(self.rect(), Qt.AlignCenter,
                                 "本次会话还没有工作台采样批次")
                return
            top = max(1, max(self.series))
            area = QRectF(self.rect()).adjusted(120, 18, -16, -28)
            for fraction in (0, .5, 1):
                y = area.bottom() - area.height() * fraction
                painter.setPen(QColor(t.line))
                painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                painter.setPen(QColor(t.muted))
                painter.drawText(QRectF(4, y - 10, 108, 20), Qt.AlignRight | Qt.AlignVCenter,
                                 _ms(round(top * fraction)))
            painter.drawText(QRectF(area.left(), area.bottom() + 4, area.width(), 20),
                             Qt.AlignRight | Qt.AlignVCenter, "最近一批")
            points = QPolygonF()
            for index, duration in enumerate(self.series):
                offset = (len(self.series) - 1 - index) / max(1, len(self.series) - 1)
                points.append(QPointF(area.right() - area.width() * offset,
                                      area.bottom() - area.height() * duration / top))
            painter.setPen(QPen(QColor(t.accent), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline(points)
            painter.setBrush(QColor(t.accent))
            painter.drawEllipse(points.last(), 3, 3)


class DiagnosticsDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("工作台诊断")
        self.resize(710, 562)
        self.setMinimumSize(540, 368)
        t = host.theme
        self.setStyleSheet(surface(t, host.compact) + f"""
            QDialog, QPlainTextEdit {{ background: {t.paper}; color: {t.text}; }}
            QLabel#number {{ color: {t.ink}; font-size: 17px; font-weight: 600; }}
        """)
        body = QVBoxLayout(self)
        body.setContentsMargins(18, 14, 18, 14)
        head = row()
        head.addWidget(label("工作台诊断", "heading"))
        head.addStretch()
        head.addWidget(label("本次会话   ·   手动刷新", "note"))
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("outline")
        self.refresh_button.clicked.connect(self.refresh)
        head.addWidget(self.refresh_button)
        body.addLayout(head)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("surface")
        scroll.setWidget(content)
        self.stack.addWidget(scroll)
        view = QVBoxLayout(content)
        view.setContentsMargins(0, 2, 0, 2)
        view.setSpacing(10)
        self.structure = label("", "hint")
        self.structure.setWordWrap(True)
        view.addWidget(self.structure)
        view.addWidget(rule())
        grid = QGridLayout()
        grid.setSpacing(6)
        self.values = []
        for col, name in enumerate(("主窗口首帧", "切换节点", "最近一批", "信号变更数")):
            value = label("", "number")
            grid.addWidget(label(name, "note"), 0, col)
            grid.addWidget(value, 1, col)
            grid.setColumnStretch(col, 1)
            self.values.append(value)
        view.addLayout(grid)
        self.summary = label("", "hint")
        self.summary.setWordWrap(True)
        view.addWidget(self.summary)
        self.trend = _Trend(t)
        view.addWidget(self.trend, 1)
        self.counts = label("", "hint")
        self.counts.setWordWrap(True)
        view.addWidget(self.counts)
        note = label("首帧从创建主窗口计时。切换与批次只统计同步处理，不含异步重绘。"
                     "载入已有快照不会生成采样批次。", "note")
        note.setWordWrap(True)
        view.addWidget(note)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setTextInteractionFlags(Qt.NoTextInteraction)
        self.stack.addWidget(self.preview)
        body.addWidget(rule())
        self.notice = label("", "note")
        self.notice.setWordWrap(True)
        body.addWidget(self.notice)
        actions = row()
        self.toggle = QPushButton("预览摘要")
        self.toggle.clicked.connect(self.switch)
        actions.addWidget(self.toggle)
        actions.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        self.export_button = QPushButton("导出新文件…")
        self.export_button.setObjectName("primary")
        self.export_button.clicked.connect(self.export)
        actions.addWidget(self.export_button)
        body.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.refresh()

    def refresh(self):
        snap = self.snapshot = self.host.diagnostics.snapshot(self.host)
        self.structure.setText(f"当前工程    {snap.nodes} 设备    {snap.links} 连线    {snap.signals} 信号"
                               f"        已发现 {snap.components} 个插件")
        durations = snap.recent_batch_ns
        latest = _ms(durations[-1]) if durations else "—"
        changed = str(snap.last_changed_signals) if durations else "—"
        for item, text in zip(self.values, (_ms(snap.first_paint_ns), _ms(snap.last_node_selection_ns),
                                            latest, changed)):
            item.setText(text)
        self.summary.setText(f"最近 {len(durations)} 批耗时   ·   中位 {_ms(snap.median_ns)}"
                             f"   ·   P95  {_ms(snap.p95_ns)}     （最多 {CAPACITY} 批）")
        self.counts.setText(f"已处理 {snap.processed_batches} 批    失败 {snap.rejected_batches} 批"
                            f"    工作台警告 {snap.warnings} 次    最近 {snap.recent_permission_events} "
                            f"条权限记录中拒绝 {snap.recent_denials} 次")
        self.trend.series = durations
        self.trend.update()
        self._page(self.stack.currentIndex() == 1)

    def _page(self, preview):
        allowed = self.host.access.permits("diagnostic_export")
        preview = allowed and preview
        self.toggle.setVisible(allowed)
        self.toggle.setText("返回概览" if preview else "预览摘要")
        self.export_button.setVisible(preview)
        self.stack.setCurrentIndex(int(preview))
        self.preview.setPlainText(self.snapshot.json_text() if preview else "")
        self.notice.setText("摘要只含固定格式标识、计数和纳秒耗时。导出当前预览，不包含工程内容和账号信息。"
                            if allowed else "当前会话仅可查看诊断概览。")

    def switch(self):
        self._page(self.stack.currentIndex() == 0)

    def export(self):
        if not self.host.access.permits("diagnostic_export") or self.stack.currentIndex() != 1:
            self._page(False)
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出脱敏诊断摘要", "studio" + SUFFIX,
                                             f"VVPulse 诊断 (*{SUFFIX})",
                                             options=QFileDialog.DontConfirmOverwrite)
        if not path:
            return
        if not path.lower().endswith(SUFFIX):
            path += SUFFIX
        try:
            self.snapshot.export(path, self.host.access)
        except FileExistsError:
            self.notice.setText("文件已存在，请选择新文件名。")
        except (OSError, ValueError):
            if not self.host.access.permits("diagnostic_export"):
                self._page(False)
            else:
                self.notice.setText("无法导出，请检查本地文件名和目录写入权限。")
        else:
            self.notice.setText("已导出当前预览的脱敏诊断摘要。")
