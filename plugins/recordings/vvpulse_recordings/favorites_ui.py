"""One short, ordered watch list per managed workspace session."""
from PySide6.QtCore import Qt, QSortFilterProxyModel
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .favorites import Favorites, MAX_FAVORITES


class FavoritesPanel(QWidget):
    def __init__(self, parent, session):
        super().__init__(parent)
        self.session = session
        self.signals = {s.id: s for s in session.project.signals}
        self.store = Favorites(self.signals)
        self.search = QLineEdit(placeholderText="筛选 ID、名称或节点")
        self.pick = QComboBox()
        self.pick.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.pick.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.pick.setAccessibleName("可收藏的信号")
        nodes = {n.id: n.name for n in session.project.nodes}
        items = QStandardItemModel(self)
        for s in self.signals.values():
            item = QStandardItem(f"{s.id} · {s.name} · {nodes[s.node]} ({s.node})")
            item.setData(s.id, Qt.UserRole)
            items.appendRow(item)
        proxy = QSortFilterProxyModel(self)
        proxy.setSourceModel(items)
        proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.pick.setModel(proxy)
        self.search.textChanged.connect(proxy.setFilterFixedString)
        self.search.textChanged.connect(lambda: self.pick.setCurrentIndex(0))
        self.search.returnPressed.connect(self.add)
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.pick)
        actions = QHBoxLayout()
        for title, action in (("添加", self.add), ("移除", self.remove), ("清空", self.clear)):
            button = QPushButton(title)
            button.clicked.connect(action)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(("信号 ID", "名称", "数值", "单位", "采样时刻 / ns", "质量"))
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        self.table.setColumnWidth(4, 190)
        layout.addWidget(self.table)
        self.apply_theme(session.theme)
        self.refresh()
        self.receive(session.snapshot(), reset=True)
        self.cancel_samples = session.subscribe(self.receive, interval_ms=100)
        self.cancel_theme = session.on_theme_changed(self.apply_theme)
        store = self.store
        def dispose():
            store.update({}, reset=True)
            for key, _ in store.rows():
                store.remove(key)

        self.destroyed.connect(dispose)

    def apply_theme(self, theme):
        if self.session.active:
            self.setStyleSheet(f"QTableWidget, QLineEdit, QComboBox {{background:{theme.paper};"
                               f"color:{theme.text};selection-background-color:{theme.selected};"
                               f"selection-color:{theme.ink}}} QLabel {{color:{theme.muted}}}")

    def receive(self, changes, *, reset):
        if not self.session.active:
            return
        self.store.update({key: (s.value, s.timestamp_ns, s.quality)
                           for key, s in changes.items()}, reset=reset)
        for i, (key, value) in enumerate(self.store.rows()):
            if reset or key in changes:
                self.draw_row(i, key, value)

    def draw_row(self, i, key, value):
        signal = self.signals[key]
        reading, ns, quality = ("未采样", "", "") if value is None else value
        text = str(reading).lower() if isinstance(reading, bool) else str(reading)
        for j, field in enumerate((key, signal.name, text, signal.unit or "无单位", str(ns), quality)):
            cell = self.table.item(i, j)
            if cell is None:
                self.table.setItem(i, j, QTableWidgetItem(field))
            elif cell.text() != field:
                cell.setText(field)

    def refresh(self):
        rows = self.store.rows()
        self.table.setRowCount(len(rows))
        for i, (key, value) in enumerate(rows):
            self.draw_row(i, key, value)
        self.hint.setText(f"已收藏 {len(rows)} / {MAX_FAVORITES}" if rows else "请先选择信号并添加")

    def add(self):
        if not self.session.active:
            return
        key = self.pick.currentData()
        if key is None:
            self.hint.setText("没有匹配信号")
            return
        if self.store.add(key):
            self.refresh()
        for i, (saved, _) in enumerate(self.store.rows()):
            if saved == key:
                self.table.selectRow(i)
                return
        self.hint.setText(f"最多收藏 {MAX_FAVORITES} 路，请先移除一项")

    def remove(self):
        i = self.table.currentRow()
        if self.session.active and i >= 0:
            self.store.remove(self.store.rows()[i][0])
            self.refresh()

    def clear(self):
        if self.session.active:
            for key, _ in self.store.rows():
                self.store.remove(key)
            self.refresh()

    def closeEvent(self, event):
        self.cancel_samples()
        self.cancel_theme()
        self.store = Favorites(())
        self.table.setRowCount(0)
        super().closeEvent(event)
