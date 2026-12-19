"""Per-user Studio layouts, dock visibility and screen reachability.

Only geometry and Qt dock state belong here. No project, device or sample data.
"""

import base64
import binascii
import json

from PySide6.QtCore import QByteArray, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
    QMessageBox, QPushButton, QVBoxLayout,
)

KEY = "workspace/v1"
VERSION = 1
MAX_LAYOUTS = 24
MAX_ENCODED = 32768


def _encode(data):
    return bytes(data.toBase64()).decode("ascii")


def _decode(text):
    if not isinstance(text, str) or not text or len(text) > MAX_ENCODED:
        return None
    try:
        return QByteArray(base64.b64decode(text, validate=True))
    except (ValueError, binascii.Error):
        return None


def _valid_name(name):
    return isinstance(name, str) and 0 < len(name) <= 48 and name.isprintable() and name == name.strip()


def _target(rect, screens, preferred, *, force=False):
    """Keep usable secondary screens, including those left of the primary.

    A window can straddle a display boundary. To drag it back manually at least
    a short piece of its title bar must remain on a connected display.
    """
    if not screens:
        return QRect(rect)
    available = screens[preferred]
    if not force:
        strip = QRect(rect.x(), rect.y(), rect.width(), min(32, rect.height()))
        for screen in screens:
            visible = strip.intersected(screen)
            if visible.width() >= min(rect.width(), 100) and visible.height() >= 12:
                return QRect(rect)
    size = rect.size().boundedTo(available.size())
    point = available.center() - QPoint(size.width() // 2, size.height() // 2)
    return QRect(point, size)


def _place(window, screens, primary, *, force=False, shift=0):
    if window.isMaximized() or window.isFullScreen():
        return
    frame = window.frameGeometry()
    dest = _target(frame, screens, primary, force=force)
    if dest == frame and not force:
        return
    if shift:
        area = screens[primary]
        dest.translate(min(shift, area.right() - dest.right()), min(shift, area.bottom() - dest.bottom()))
    chrome = frame.size() - window.size()
    window.resize(dest.size() - chrome)
    window.move(dest.topLeft())


class WorkspaceLayouts(QObject):
    changed = Signal()

    def __init__(self, host, docks):
        super().__init__(host)
        self.host, self.docks = host, tuple(docks)
        self._panels = {}
        self.settings = host.settings
        self.named = {}
        self.active = False
        self.focus = False
        self._before_focus = None
        self._last = None
        self._before_full = None
        self.problem = ""
        self._load()
        self._timer = QTimer(self, singleShot=True, interval=140)
        self._timer.timeout.connect(self.recover)
        app = QApplication.instance()
        app.screenAdded.connect(self._watch)
        app.screenRemoved.connect(self._schedule)
        for screen in app.screens():
            screen.availableGeometryChanged.connect(self._schedule)

    def _schedule(self, *_):
        self._timer.start()

    def attach(self, dock, area):
        self._panels[dock] = area
        if not self.host.restoreDockWidget(dock):
            self.host.addDockWidget(area, dock)
        dock.show()
        self.recover()
        self.changed.emit()

    def detach(self, dock):
        self._panels.pop(dock, None)
        self.host.removeDockWidget(dock)
        self.changed.emit()

    def _watch(self, screen):
        screen.availableGeometryChanged.connect(self._schedule)
        self._schedule()

    def _load(self):
        if self.settings is None:
            return
        raw = self.settings.value(KEY, "")
        if not raw:
            return
        try:
            if not isinstance(raw, str) or len(raw) > (MAX_LAYOUTS + 2) * MAX_ENCODED * 2:
                raise ValueError
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("layouts"), dict):
                raise ValueError
            records = data["layouts"]
            if len(records) > MAX_LAYOUTS:
                raise ValueError
            for name, pair in records.items():
                if (_valid_name(name) and isinstance(pair, list) and len(pair) == 2
                        and all(_decode(value) for value in pair)):
                    self.named[name] = pair
                else:
                    self.problem = "已跳过无效的工作区布局"
            self._last = _decode(data.get("last"))
            geometry = _decode(data.get("geometry"))
            if geometry:
                self.host.restoreGeometry(geometry)
        except (ValueError, RecursionError):
            self.problem = "工作区配置无法读取，使用默认布局"

    def _geometry(self):
        return self._before_full or self.host.saveGeometry()

    def _state(self):
        if self.focus:
            return self._before_focus
        return self.host.saveState(VERSION) if self.active else self._last

    def persist(self):
        if self.settings is None or not self.host.access.active:
            return
        state = self._state()
        data = dict(layouts=self.named, geometry=_encode(self._geometry()),
                    last=_encode(state) if state else "")
        self.settings.setValue(KEY, json.dumps(data, ensure_ascii=False))
        self.settings.sync()
        if self.settings.status() != self.settings.Status.NoError:
            self.host.statusBar().showMessage("无法写入个人设置，工作区布局仅在本次会话有效", 5000)

    def activate(self, active):
        if self.active == active:
            return
        if not active:
            self._last = self._state()
            self.set_focus(False)
        self.active = active
        if not active:
            for dock in self.docks:
                dock.hide()
        elif not self._last or not self.host.restoreState(self._last, VERSION):
            self.reset()
        else:
            self.recover()
        self.changed.emit()

    def reset(self):
        if not self.active:
            return
        self.set_focus(False)
        side = (Qt.LeftDockWidgetArea, Qt.RightDockWidgetArea)
        for dock, area in zip(self.docks, side, strict=True):
            dock.setFloating(False)
            self.host.removeDockWidget(dock)
            self.host.addDockWidget(area, dock)
            dock.show()
        for dock, area in self._panels.items():
            dock.setFloating(False)
            self.host.removeDockWidget(dock)
            self.host.addDockWidget(area, dock)
            dock.show()
        self.host.resizeDocks(self.docks, self._default_widths(self.host.width()), Qt.Horizontal)
        self.changed.emit()

    @staticmethod
    def _default_widths(width):
        return [max(160, min(240, width // 5)), max(172, min(320, width // 4))]

    def resize_default(self, old_width):
        """Scale untouched sidebars. Never re-layout a manual split or a floating pane."""
        if not self.active or self.focus or old_width <= 0:
            return
        areas = [Qt.LeftDockWidgetArea, Qt.RightDockWidgetArea]
        if [self.host.dockWidgetArea(dock) for dock in self.docks] != areas:
            return
        # When the new window can't fit its old panes, Qt has already reduced
        # the pair by the time resizeEvent runs. Keep the map at least 300 px wide.
        cramped = self.host.width() - sum(dock.width() for dock in self.docks) < 300
        for dock, previous in zip(self.docks, self._default_widths(old_width)):
            if dock.isHidden() or dock.isFloating() or (not cramped and abs(dock.width() - previous) > 2):
                return
        self.host.resizeDocks(self.docks, self._default_widths(self.host.width()), Qt.Horizontal)

    def save(self, name):
        if not self.active or self.focus:
            raise ValueError("请在工作区退出专注模式后保存布局")
        if not _valid_name(name):
            raise ValueError("请使用 1 至 48 个可显示的字符作为布局名称")
        if name not in self.named and len(self.named) >= MAX_LAYOUTS:
            raise ValueError(f"最多保存 {MAX_LAYOUTS} 个布局，请先移除一个旧布局")
        pair = [_encode(self._geometry()), _encode(self._state())]
        if any(len(item) > MAX_ENCODED for item in pair):
            raise ValueError("布局过大，无法保存")
        self.named[name] = pair
        self.persist()
        self.changed.emit()

    def prompt_save(self):
        name, accepted = QInputDialog.getText(self.host, "保存工作区布局", "布局名称")
        if not accepted:
            return
        name = name.strip()
        if name in self.named and QMessageBox.question(
                self.host, "替换布局", "已有同名布局。确定替换？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            self.save(name)
        except ValueError as exc:
            self.host._warning("无法保存布局", exc)

    def restore(self, name):
        if not self.active or name not in self.named:
            return False
        self.set_focus(False)
        geometry, state = map(_decode, self.named[name])
        prior = self.host.saveState(VERSION)
        if not state or not self.host.restoreState(state, VERSION):
            self.host.restoreState(prior, VERSION)
            return False
        if geometry and not self.host.isFullScreen():
            self.host.restoreGeometry(geometry)
        self.recover()
        self.changed.emit()
        return True

    def manage(self):
        dialog = QDialog(self.host)
        dialog.setWindowTitle("工作区布局")
        dialog.resize(420, 300)
        column = QVBoxLayout(dialog)
        column.addWidget(QLabel("选择已保存的窗口位置与面板排列。"))
        items = QListWidget()
        items.addItems(sorted(self.named))
        items.setCurrentRow(0)
        column.addWidget(items)
        row = QHBoxLayout()
        remove = QPushButton("移除")
        close = QPushButton("取消")
        apply = QPushButton("应用布局")
        apply.setDefault(True)
        row.addWidget(remove)
        row.addStretch()
        row.addWidget(close)
        row.addWidget(apply)
        column.addLayout(row)

        def delete():
            if items.currentItem() and QMessageBox.question(
                    dialog, "移除布局", "移除选中的布局？当前工作区不受影响。",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                del self.named[items.takeItem(items.currentRow()).text()]
                self.persist()
                self.changed.emit()
                if not self.named:
                    dialog.reject()

        remove.clicked.connect(delete)
        close.clicked.connect(dialog.reject)
        apply.clicked.connect(dialog.accept)
        items.itemActivated.connect(dialog.accept)
        if dialog.exec() and items.currentItem() and not self.restore(items.currentItem().text()):
            self.host._warning("无法应用布局", "布局损坏或不兼容，请移除并重新保存。")
        dialog.deleteLater()

    def set_focus(self, enabled):
        if not self.active or self.focus == enabled:
            return
        self.focus = enabled
        if enabled:
            self._before_focus = self.host.saveState(VERSION)
            for dock in (*self.docks, *self._panels):
                dock.hide()
        else:
            self.host.restoreState(self._before_focus, VERSION)
            self._before_focus = None
            self.recover()
        self.changed.emit()

    def set_fullscreen(self, enabled):
        if enabled:
            self._before_full = self.host.saveGeometry()
            self.host.showFullScreen()
        else:
            self.host.showNormal()
            if self._before_full:
                self.host.restoreGeometry(self._before_full)
                self._before_full = None
            self.recover()
        self.changed.emit()

    def floating(self):
        return [dock for dock in (*self.docks, *self._panels)
                if dock.isFloating() and not dock.isHidden()]

    def recover(self, *, force=False):
        screens = QApplication.screens()
        if not screens:
            return
        rects = [s.availableGeometry() for s in screens]
        preferred = screens.index(self.host.screen()) if self.host.screen() in screens else 0
        _place(self.host, rects, preferred)
        for i, dock in enumerate(self.floating()):
            _place(dock, rects, preferred, force=force, shift=i * 46)
            if force:
                dock.raise_()
