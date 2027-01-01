"""Offline Teaching laboratory. Qt and the grant stay on the UI thread."""
from concurrent.futures import CancelledError, ThreadPoolExecutor
from math import isclose
from threading import Event
from weakref import ref
from shiboken6 import isValid

from PySide6.QtCore import QLocale, Qt, QTimer, Slot
from PySide6.QtGui import QPalette, QTextOption
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from vvpulse.core import Sample
from . import bench
from .lc_worker import calculate
from .references import (
    LESSONS, MAX_FIELD, InputError, Request, display, example, preview, sample_rows,
)


def _label(text="", name=""):
    label = QLabel()
    label.setObjectName(name)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


def _button(text, callback):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(callback)
    return button


def _edit(name):
    editor = QLineEdit()
    editor.setAccessibleName(name)
    # Keep a sentinel character beyond the actual limit so oversized pastes fail.
    editor.setMaxLength(MAX_FIELD + 1)
    editor.setMinimumWidth(52)
    editor.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    return editor


class _ValueTable(QTableWidget):
    """Keep content widths on narrow views, distribute only unused space."""
    widths = ()

    def fit(self):
        if len(self.widths) != self.columnCount() or not self.widths:
            return
        spare = max(0, self.viewport().width() - sum(self.widths))
        extra, remainder = divmod(spare, len(self.widths))
        for col, width in enumerate(self.widths):
            self.setColumnWidth(col, width + extra + (col < remainder))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


def _table(name):
    table = _ValueTable()
    table.setAccessibleName(name)
    table.setAccessibleDescription("双击单元格或按回车查看完整内容")
    table.setToolTip(table.accessibleDescription())
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(26)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
    table.horizontalScrollBar().setObjectName("labScroll")
    table.verticalScrollBar().setObjectName("labScroll")
    return table


class _TablePages(QStackedWidget):
    """Show even very long values as selectable plain text inside this tab."""
    def __init__(self, table):
        super().__init__()
        self.revision = 0
        self.addWidget(table)
        detail = QWidget()
        detail.setObjectName("labDetail")
        layout = QVBoxLayout(detail)
        layout.setContentsMargins(0, 0, 0, 0)
        self.value = QPlainTextEdit()
        self.value.setReadOnly(True)
        self.value.setTextInteractionFlags(Qt.TextSelectableByKeyboard | Qt.TextSelectableByMouse)
        self.value.setTabChangesFocus(True)
        self.value.setWordWrapMode(QTextOption.WrapAnywhere)
        self.value.verticalScrollBar().setObjectName("labScroll")
        layout.addWidget(self.value)
        bar = QHBoxLayout()
        self.caption = _label()
        self.caption.setWordWrap(False)
        bar.addWidget(self.caption, 1)
        self.back = _button("返回表格", self._back)
        bar.addWidget(self.back)
        layout.addLayout(bar)
        self.addWidget(detail)
        table.itemActivated.connect(self._open)
        table.model().rowsAboutToBeRemoved.connect(self._reset)
        table.model().modelAboutToBeReset.connect(self._reset)

    def _open(self, item):
        self.revision += 1
        rev = self.revision
        header = self.widget(0).horizontalHeaderItem(item.column()).text()
        text = item.text()
        self.caption.setText(f"{header} · 共 {len(text)} 个字符")
        if not isValid(self) or rev != self.revision:
            return
        self.value.setAccessibleName(self.caption.text())
        if not isValid(self) or rev != self.revision:
            return
        self.value.setPlainText(text)
        if not isValid(self) or rev != self.revision:
            return
        self.setCurrentIndex(1)
        if isValid(self) and rev == self.revision:
            self.value.setFocus()

    @Slot()
    def _reset(self):
        # The editor can already hold text while the table is still on top.
        # Invalidate that in-progress open before emitting further signals.
        self.revision += 1
        self.value.setAccessibleName("")
        self.caption.clear()
        self.setCurrentIndex(0)
        if isValid(self) and not self.value.document().isEmpty():
            self.value.clear()

    def _back(self):
        self._reset()
        self.widget(0).setFocus()


def _fill(table, headers, rows, current=lambda: True):
    table.widths = ()
    table.setRowCount(0)
    if not current():
        return
    table.setColumnCount(len(headers))
    if not current():
        return
    table.setHorizontalHeaderLabels(headers)
    if not current():
        return
    rows = tuple(rows)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if not current():
                return
            table.setItem(r, c, QTableWidgetItem(text))
    if not current():
        return
    # Native Windows paints wider item insets than sizeHintForColumn reports.
    # Keep room on both sides of the actual glyphs, including the last column.
    fm = table.fontMetrics()
    padding = 2 * max(12, fm.height() * 3 // 4)
    limit = 48 * fm.horizontalAdvance("0")
    table.widths = [
        max(table.horizontalHeader().sectionSizeHint(c), fm.horizontalAdvance(header) + padding,
            min(limit, max((fm.horizontalAdvance(row[c]) for row in rows), default=0) + padding))
        for c, header in enumerate(headers)
    ]
    table.fit()


class _Jobs:
    """Own worker resources independently of the lifetime of C++ widgets."""
    def __init__(self):
        # A replacement may start while the old worker reaps its child.
        # Only the current future is polled. Cancellation events are never reused.
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Teaching")
        self.task = None
        self.unsubscribers = []
        self.closed = False

    def start(self, request):
        self.stop = Event()
        self.task = self.pool.submit(calculate, request, self.stop)

    def cancel(self):
        if self.task is not None:
            self.stop.set()
            self.task.cancel()
            self.task = None

    def close(self):
        if not self.closed:
            self.closed = True
            self.cancel()
            self.pool.shutdown(wait=False, cancel_futures=True)
            for unsubscribe in self.unsubscribers:
                unsubscribe()
            self.unsubscribers.clear()


def _self_check(result):
    # Hand-calculated checkpoints only for the unedited lesson fixtures.
    expected = {
        "RC": (1.0, 0.0, 2.5284822353142307),
        "RL": (1.0, 0.0, 1.2642411176571153),
        "LC": (2.0, 0.0, 2.0, 2.0, 0.0),
        "BUCK": (6.0, 0.0005, 3.0),
    }
    actual = result.constants
    if result.mode in ("RC", "RL"):
        actual += (result.columns[0][0], result.columns[0][3])
    elif result.mode == "LC":
        v, i = result.columns
        actual += (v[1], i[1], v[3], i[3])
    if not all(isclose(x, y, rel_tol=1e-14, abs_tol=1e-15)
               for x, y in zip(actual, expected[result.mode], strict=True)):
        raise InputError("示例自检未通过，请停止使用本次结果并核对候选版本。")


class ReferenceLab(QScrollArea):
    def __init__(self, parent, session=None, *, modal=None):
        super().__init__(parent)
        self.session = session if session is not None else modal
        self.revision = 0
        self.jobs = _Jobs()
        # A dock can be destroyed directly, without sending its child closeEvent.
        owner, jobs = ref(self), self.jobs

        def release():
            jobs.close()
            lab = owner()
            if lab is not None:
                lab.result = lab.request = lab.session = None

        self.destroyed.connect(release)
        self.result = None
        self.poll = QTimer(self, interval=25)
        self.poll.timeout.connect(self._finish)
        self.setObjectName("teachingLab")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.body = QWidget()
        self.body.setObjectName("labBody")
        self.body.setMinimumWidth(424)
        self.setWidget(self.body)
        top = QVBoxLayout(self.body)
        top.setContentsMargins(12, 8, 12, 8)
        top.setSpacing(6)

        head = QHBoxLayout()
        head.addWidget(_label("解析参考", "labTitle"))
        self.lesson = QComboBox()
        self.lesson.setAccessibleName("选择课程")
        for key, course in LESSONS.items():
            self.lesson.addItem(course.name, key)
        head.addWidget(self.lesson, 1)
        self.restore = _button("恢复示例", self.load)
        head.addWidget(self.restore)
        top.addLayout(head)
        self.guide = _label(name="labGuide")
        top.addWidget(self.guide)
        self.form = QWidget()
        inputs = QVBoxLayout(self.form)
        inputs.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setVerticalSpacing(3)
        self.labels, self.fields = [], []
        for i in range(4):
            label, edit = _label(), _edit("")
            self.labels.append(label)
            self.fields.append(edit)
            grid.addWidget(label, 0, i)
            grid.addWidget(edit, 1, i)
            label.setBuddy(edit)
            edit.textChanged.connect(self._edited)
        inputs.addLayout(grid)

        self.time_box = QWidget()
        timing = QHBoxLayout(self.time_box)
        timing.setContentsMargins(0, 0, 0, 0)
        self.basis = QComboBox()
        self.basis.setAccessibleName("时间输入方式")
        self.basis.addItems(["手输秒数", "纳秒网格"])
        timing.addWidget(self.basis)
        self.seconds = _edit("相对秒数，逗号分隔，空序列用 []")
        self.seconds.setToolTip("相对秒数，逗号分隔。保留顺序和重复，[] 表示空序列。整数请直接写数字。")
        self.seconds.setPlaceholderText("逗号分隔，空序列请填 []")
        timing.addWidget(self.seconds, 1)
        self.grid_box = QWidget()
        sampling = QHBoxLayout(self.grid_box)
        sampling.setContentsMargins(0, 0, 0, 0)
        self.grid = []
        for label in ("原点 ns", "间隔 ns", "点数"):
            edit = _edit(label)
            sampling.addWidget(_label(label))
            sampling.addWidget(edit, 1)
            self.grid.append(edit)
            edit.textChanged.connect(self._edited)
        timing.addWidget(self.grid_box, 1)
        inputs.addWidget(self.time_box)
        top.addWidget(self.form)
        self.seconds.textChanged.connect(self._edited)
        self.basis.currentIndexChanged.connect(self._basis_changed)

        actions = QHBoxLayout()
        self.run = _button("计算参考值", self.start)
        self.run.setObjectName("labRun")
        self.cancel = _button("取消计算", self.abort)
        self.cancel.setEnabled(False)
        actions.addWidget(self.run)
        actions.addWidget(self.cancel)
        self.status = _label()
        self.status.setAccessibleName("计算状态")
        actions.addWidget(self.status, 1)
        top.addLayout(actions)

        self.tabs = QTabWidget()
        self.tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.tabs.setMinimumHeight(154)
        self.table = _table("解析结果")
        self.tabs.addTab(_TablePages(self.table), "参考值")
        self.json = QPlainTextEdit()
        self.json.setReadOnly(True)
        self.json.setAccessibleName("本页 JSON 导出预览，仅预览")
        self.json.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.tabs.addTab(self.json, "导出预览")
        frame = QWidget()
        frame.setObjectName("sampleFrame")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(4, 4, 4, 4)
        self.fixture = QComboBox()
        self.fixture.setAccessibleName("独立的合成快照，不参与计算")
        self.fixture.addItems(["查看独立合成快照（不参与计算）", "教学台 · 10 ms", "零值、关闭与缺样 · 0 ns"])
        self.fixture.currentIndexChanged.connect(self._snapshot)
        layout.addWidget(self.fixture)
        self.samples = _table("独立合成信号")
        layout.addWidget(_TablePages(self.samples))
        self.tabs.addTab(frame, "合成快照")
        top.addWidget(self.tabs, 1)

        nav = QHBoxLayout()
        self.summary = _label(name="labSummary")
        nav.addWidget(self.summary, 1)
        self.page = QSpinBox()
        self.page.setLocale(QLocale.c())
        self.page.setAccessibleName("结果和预览页码")
        self.page.setPrefix("第 ")
        self.page.setMinimum(1)
        self.page.setKeyboardTracking(False)
        self.page.valueChanged.connect(self._page)
        nav.addWidget(self.page)
        top.addLayout(nav)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setFocusProxy(self.lesson)
        self.lesson.currentIndexChanged.connect(self.load)
        self.load()
        self._snapshot()
        if session is not None:
            self._theme(session.theme.dark)
            # Changes themselves are deliberately ignored. Never fetch project values.
            self.jobs.unsubscribers.append(session.on_theme_changed(self._theme_changed))
            self.jobs.unsubscribers.append(session.subscribe(self._reset))
        else:
            self._theme(self.palette().color(QPalette.Window).lightness() < 128)
        invalidate = getattr(self.session, "on_invalidated", None)
        if invalidate is not None:
            if self.session.active:
                self.jobs.unsubscribers.append(invalidate(self.shutdown))
            else:
                self.shutdown()

    def _theme_changed(self, theme):
        if self._active():
            self._theme(theme.dark)

    def _theme(self, dark):
        paper, ink, muted, inset, edge, accent, soft = (
            ("#19293b", "#edf5fc", "#b8cbdc", "#112032", "#49627b", "#65e1cd", "#19434a") if dark else
            ("#ffffff", "#163451", "#455f76", "#f2f6fa", "#b7cad8", "#006860", "#e3f5f1"))
        self.setStyleSheet(f"""
            QScrollArea#teachingLab, QWidget#labBody, QWidget#sampleFrame, QWidget#labDetail,
            QTabWidget::pane {{background: {paper};}}
            QLabel {{color: {ink}; background: transparent; font-size: 13px;}}
            QLabel#labTitle {{color: {ink}; font-size: 17px; font-weight: 600;}}
            QLabel#labGuide {{background: {soft}; color: {accent}; padding: 6px; border-radius: 4px;}}
            QLabel#labSummary {{color: {muted};}}
            QComboBox, QSpinBox, QLineEdit, QPushButton, QTabBar::tab {{
                color: {ink}; background: {inset}; border: 1px solid {edge}; padding: 4px 6px;
                border-radius: 4px; min-height: 19px; font-size: 13px; }}
            QComboBox, QSpinBox {{padding-right: 18px;}}
            QSpinBox QLineEdit {{padding: 0; border: none; min-height: 0;}}
            QLineEdit:focus, QPushButton:focus, QComboBox:focus, QSpinBox:focus {{border-color: {accent};}}
            QPushButton#labRun {{background: #00756b; color: white; font-weight: 600;}}
            QPushButton:hover, QTabBar::tab:selected {{background: {soft}; color: {accent}; border-color: {accent};}}
            QPushButton:disabled, QPushButton#labRun:disabled {{background: {inset}; color: {muted};}}
            QTableWidget, QPlainTextEdit, QComboBox QAbstractItemView {{
                background: {paper}; color: {ink}; alternate-background-color: {inset}; gridline-color: {edge};
                selection-background-color: #00756b; selection-color: white; border: 1px solid {edge}; }}
            QTableWidget {{font-size: 12px;}}
            QScrollBar#labScroll {{background: {inset}; border: none;}}
            QScrollBar#labScroll:horizontal {{height: 14px;}}
            QScrollBar#labScroll:vertical {{width: 14px;}}
            QScrollBar#labScroll::handle {{background: {muted}; margin: 3px; border-radius: 4px;}}
            QScrollBar#labScroll::handle:horizontal {{min-width: 26px;}}
            QScrollBar#labScroll::handle:vertical {{min-height: 26px;}}
            QScrollBar#labScroll::handle:hover {{background: {accent};}}
            QScrollBar#labScroll::add-line, QScrollBar#labScroll::sub-line {{width: 0; height: 0;}}
            QScrollBar#labScroll::add-page, QScrollBar#labScroll::sub-page {{background: transparent;}}
            QHeaderView::section {{color: {muted}; background: {inset}; padding: 3px; border: none;}}
        """)

    def _active(self):
        if self.jobs.closed or not isValid(self):
            return False
        if self.session is not None and not self.session.active:
            self.shutdown()
            return False
        return True

    def _reset(self, _changes, *, reset):
        if reset and self._active():
            self.load()
            if self._active():
                self.status.setText("工作台已重置，请重新计算。")

    def _snapshot(self):
        self.samples.setRowCount(0)
        index = self.fixture.currentIndex()
        if index and self._active():
            runtime = bench()
            snapshot = runtime.snapshot() if index == 1 else {
                "input_v": Sample("input_v", 0, 0, "simulation_synthetic"),
                "triggered": Sample("triggered", False, 0, "合成 · 待核对"),
            }
            rows = tuple(sample_rows(runtime.project.signals, snapshot))
            _fill(self.samples, ("原始 ID", "节点", "单位", "值", "时刻 ns", "质量"), rows, self._active)

    def _basis_changed(self):
        grid = self.basis.currentIndex() == 1
        self.seconds.setVisible(not grid)
        self.grid_box.setVisible(grid)
        self._edited()

    def _edited(self):
        if self.result is not None:
            self.status.setText("输入已变，仍显示上次成功结果。请重新计算。")

    def _clear(self):
        self.result = None
        rev = self.revision
        self.table.clear()
        if rev != self.revision or not isValid(self):
            return
        self.table.setColumnCount(0)
        self.table.setRowCount(0)
        self.json.clear()
        if rev != self.revision or not isValid(self):
            return
        self.page.hide()
        self._tab_changed()

    def _tab_changed(self):
        result = self.result
        snapshot = self.tabs.currentIndex() == 2
        self.page.setVisible(not snapshot and result is not None and result.pages > 1)
        if snapshot:
            text = "独立合成示例 · 快照不参与解析计算和导出预览"
        elif result is None:
            text = "仅用教学合成信号 · JSON 仅预览，不写文件"
        elif result.mode == "BUCK":
            text = "连续导通稳态 · 仅预览，不推断实际工作模式"
        else:
            _, name, unit = LESSONS[result.mode].constants[0]
            count = f"{len(result.times)} 点" if result.times else "空序列 · 无时刻"
            text = f"{name} = {display(result.constants[0])} {unit}   ·   {count}   ·   仅预览"
        if snapshot or (result is not None and self.tabs.currentIndex() == 0):
            text += " · 双击或按回车查看全文"
        self.summary.setText(text)

    def load(self):
        if not self._active():
            return
        self.revision += 1
        self.abort()
        rev = self.revision

        def current():
            return rev == self.revision and self._active()

        if not current():
            return
        self._clear()
        if not current():
            return
        self.tabs.setCurrentIndex(0)
        if not current():
            return
        self.fixture.setCurrentIndex(0)
        if not current():
            return
        item = LESSONS[self.lesson.currentData()]
        self.guide.setText(item.guide)
        for i, (label, edit) in enumerate(zip(self.labels, self.fields, strict=True)):
            if not current():
                return
            used = i < len(item.fields)
            label.setVisible(used)
            edit.setVisible(used)
            label.setText(item.fields[i] if used else "")
            edit.setAccessibleName(label.text())
            if not current():
                return
            edit.setText(item.defaults[i] if used else "")
        if not current():
            return
        self.time_box.setVisible(bool(item.signals))
        self.basis.setCurrentIndex(0)
        if not current():
            return
        self._basis_changed()
        self.seconds.setText(item.times)
        if not current():
            return
        self.seconds.home(False)
        for edit, value in zip(self.grid, ("0", "1000000", "101"), strict=True):
            if not current():
                return
            edit.setText(value)
        if current():
            self.status.setText("计算示例可自检，也可修改参数。")

    def _busy(self, busy):
        for widget in (self.form, self.run, self.restore, self.lesson):
            widget.setEnabled(not busy and not self.jobs.closed)
        self.cancel.setEnabled(busy)
        if busy:
            self.poll.start()
        else:
            self.poll.stop()

    def start(self):
        if self.jobs.task is not None or not self._active():
            return
        self.revision += 1
        rev = self.revision
        mode = self.lesson.currentData()
        n = len(LESSONS[mode].fields)
        grid = tuple(edit.text() for edit in self.grid) if self.basis.currentIndex() else None
        self.request = Request(mode, tuple(e.text() for e in self.fields[:n]),
                               "" if grid else self.seconds.text(), grid)
        self.status.setText("计算中，保留上次成功结果…" if self.result else "正在计算…")
        if rev == self.revision and self._active():
            self.jobs.start(self.request)
            self._busy(True)

    def abort(self):
        if self.jobs.task is not None:
            self.revision += 1
            self.jobs.cancel()
            self.request = None
            self._busy(False)
            self.status.setText("已取消，保留上次成功结果。" if self.result else "已取消计算。")

    def _finish(self):
        if not self._active():
            return
        task = self.jobs.task
        if task is None or not task.done():
            return
        self.jobs.task = None
        request, self.request = self.request, None
        rev = self.revision
        self._busy(False)
        if rev != self.revision or not self._active():
            return
        try:
            result = task.result()
            checked = request == example(request.mode)
            if checked:
                _self_check(result)
            if rev != self.revision or not self._active():
                return
            self.result = result
            self.page.blockSignals(True)
            self.page.setRange(1, result.pages)
            self.page.setSuffix(f" / {result.pages} 页")
            self.page.setValue(1)
            self.page.blockSignals(False)
            self.tabs.setCurrentIndex(0)
            if rev != self.revision or not self._active():
                return
            self._tab_changed()
            self._page()
            if rev == self.revision and self._active():
                self.status.setText("示例自检通过" if checked else "已完成 · 解析参考")
        except CancelledError:
            if rev == self.revision and self._active():
                self.status.setText("已取消计算。")
        except InputError as error:
            if rev != self.revision or not self._active():
                return
            self._clear()
            self.status.setText(str(error))
        except Exception:
            if rev != self.revision or not self._active():
                return
            self._clear()
            self.status.setText("计算失败，请核对参数或恢复示例后重试。")

    def _page(self):
        result = self.result
        if result is None or not self._active():
            return
        lesson = LESSONS[result.mode]
        page = self.page.value() - 1
        rev = self.revision

        def current():
            return (rev == self.revision and self.result is result and
                    self._active() and self.page.value() == page + 1)
        if lesson.signals:
            stamped = result.clock is not None
            labels = ["序号", *(["原始 ns"] if stamped else []), "相对时间 (s)"]
            labels.extend(f"{name} ({unit})" for _, name, unit in lesson.signals)
            rows = ((str(i+1), *([display(result.stamp(i))] if stamped else []), display(result.times[i]),
                     *(display(col[i]) for col in result.columns)) for i in result.indices(page))
            _fill(self.table, labels, rows, current)
        else:
            rows = ((key, name, display(value), unit)
                    for (key, name, unit), value in zip(lesson.constants, result.constants, strict=True))
            _fill(self.table, ("原始 ID", "参考量", "数值", "单位"), rows, current)
        if current():
            self.json.setPlainText(preview(result, page))

    def shutdown(self):
        if self.jobs.closed:
            return
        self.revision += 1
        self.jobs.close()
        self.session = None
        self.result = self.request = None
        if not isValid(self):
            return
        self._busy(False)
        self._clear()
        self.fixture.setCurrentIndex(0)
        self.samples.setRowCount(0)
        for editor in (*self.fields, self.seconds, *self.grid):
            editor.clear()
        self.status.setText("会话已结束。")
        self.setEnabled(False)

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)


def show_reference(parent, grant=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("教学实验台 · 合成信号与解析参考")
    space = dialog.screen().availableGeometry()
    dialog.resize(min(770, space.width() - 48), min(520, space.height() - 64))
    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(0, 0, 0, 0)
    lab = ReferenceLab(dialog, modal=grant)
    outer.addWidget(lab)
    try:
        if lab._active():
            dialog.exec()
    finally:
        lab.shutdown()
        if isValid(dialog):
            dialog.deleteLater()
