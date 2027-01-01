"""Per-user Studio layouts, dock visibility and screen reachability.

Only geometry and Qt dock state belong here. No project, device or sample data.
"""

import base64
import binascii
import json

from PySide6.QtCore import QByteArray, QEvent, QObject, QPoint, QRect, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
    QMessageBox, QPushButton, QTabBar, QVBoxLayout,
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


def _place(window, screens, primary, *, force=False):
    if window.isMaximized() or window.isFullScreen():
        return
    frame = window.frameGeometry()
    dest = _target(frame, screens, primary, force=force)
    if dest == frame and not force:
        return
    chrome = frame.size() - window.size()
    window.resize(dest.size() - chrome)
    window.move(dest.topLeft())


def _free_frame(frame, screen, occupied, host):
    """Prefer a free rectangle. On crowded screens protect title bars first."""
    width, height = frame.width(), frame.height()
    xs = {screen.left(), screen.right() + 1 - width, frame.x()}
    ys = {screen.top(), screen.bottom() + 1 - height, frame.y()}
    for r in [host, *occupied]:
        xs.update((r.left() - width, r.right() + 1))
        ys.update((r.top() - height, r.bottom() + 1, r.top() + 36))

    def score(r):
        blocked = 0
        overlap = 0
        for other in occupied:
            common = r.intersected(other)
            if not common.isEmpty():
                blocked += int(common.top() < r.y() + 34) + int(common.top() < other.y() + 34)
                overlap += common.width() * common.height()
        return blocked, overlap, r.intersects(host), (r.topLeft() - frame.topLeft()).manhattanLength()

    options = (QRect(x, y, width, height) for y in sorted(ys) for x in sorted(xs))
    return min((r for r in options if screen.contains(r)), key=score, default=frame)


def _flex_rows(sizes, screen):
    """Find rows that respect individual minima when equal columns fail."""
    width, height = screen.width(), screen.height()
    ranked = sorted(range(len(sizes)), key=lambda i: (-sizes[i].height(), -sizes[i].width()))
    if any(s.width() > width or s.height() > height for s in sizes):
        return []
    # Tallest first: an existing row never grows in height. Try first fit
    # before searching other partitions. Bound search for large workspaces.
    def fit(pending, rows, room):
        if not pending:
            return rows
        i, *rest = pending
        for j, row in enumerate(rows):
            if sizes[i].width() + sum(sizes[k].width() for k in row) <= width:
                trial = rows[:j] + [row + [i]] + rows[j + 1:]
                result = fit(rest, trial, room)
                if result:
                    return result
        if room >= sizes[i].height():
            return fit(rest, rows + [[i]], room - sizes[i].height())
        return []

    if len(ranked) <= 8:
        return fit(ranked, [], height)
    rows, space = [], []
    for i in ranked:
        for j, left in enumerate(space):
            if left >= sizes[i].width():
                break
        else:
            height -= sizes[i].height()
            if height < 0:
                return []
            j = len(rows)
            rows.append([])
            space.append(width)
        rows[j].append(i)
        space[j] -= sizes[i].width()
    return rows


def _shares(floors, total):
    """Split integer pixels fairly, reserving larger minima first."""
    result = list(floors)
    for remaining, index in enumerate(sorted(range(len(result)), key=result.__getitem__, reverse=True)):
        result[index] = max(result[index], total // (len(result) - remaining))
        total -= result[index]
    return result


def _tile_floating(docks, screen):
    """Last resort for a crowded screen. Respect every window's minimum."""
    sizes = [d.minimumSizeHint().expandedTo(d.minimumSize()) + (d.frameSize() - d.size())
             for d in docks]
    options = []
    for columns in range(1, len(docks) + 1):
        rows = (len(docks) + columns - 1) // columns
        width, height = screen.width() // columns, screen.height() // rows
        if any(s.width() > width or s.height() > height for s in sizes):
            continue
        # A taller grid may fit the minimum but unnecessarily shrink windows.
        retained = sum(min(d.frameSize().width(), width) * min(d.frameSize().height(), height)
                       for d in docks)
        options.append((retained, columns, width, height))
    if not options:
        # A tall panel need not set the height of every row. Group the
        # tallest panels first so each row's required height is minimal.
        ranked = sorted(range(len(docks)), key=lambda i: -sizes[i].height())
        for columns in range(1, len(docks) + 1):
            width = screen.width() // columns
            if any(s.width() > width for s in sizes):
                continue
            groups = [ranked[i:i + columns] for i in range(0, len(docks), columns)]
            minimum = [sizes[group[0]].height() for group in groups]
            if screen.height() < sum(minimum):
                continue
            # Water-fill short rows up to the remaining share before adding
            # space to tall rows. Avoid empty bands beside clipped controls.
            heights = _shares(minimum, screen.height())
            retained = sum(min(docks[i].frameSize().width(), width)
                           * min(docks[i].frameSize().height(), h)
                           for group, h in zip(groups, heights) for i in group)
            options.append((retained, columns, width, groups, heights))
        if options:
            _, _, width, groups, heights = max(options)
            widths = [[width] * len(group) for group in groups]
        else:
            groups = _flex_rows(sizes, screen)
            if not groups:
                return
            heights = _shares([sizes[g[0]].height() for g in groups], screen.height())
            widths = [_shares([sizes[i].width() for i in g], screen.width()) for g in groups]
        y = screen.y()
        for group, height, row in zip(groups, heights, widths):
            x = screen.x()
            for index, width in zip(group, row):
                dock = docks[index]
                chrome = dock.frameSize() - dock.size()
                dock.resize(min(width - chrome.width(), dock.width()),
                            min(height - chrome.height(), dock.height()))
                dock.move(x, y)
                x += width
            y += height
        return
    _, columns, width, height = max(options)
    for i, dock in enumerate(docks):
        chrome = dock.frameSize() - dock.size()
        dock.resize(min(width - chrome.width(), dock.width()),
                    min(height - chrome.height(), dock.height()))
        dock.move(screen.x() + i % columns * width, screen.y() + i // columns * height)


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
        self._fit = QTimer(self, singleShot=True, interval=0)
        self._fit.timeout.connect(self._fit_panels)
        self._requested = None
        self._last_merge = {}
        host.installEventFilter(self)
        for dock in self.docks:
            dock.installEventFilter(self)
        host.tabifiedDockWidgetActivated.connect(self._queue_fit)
        app = QApplication.instance()
        app.focusChanged.connect(self._check_tab_focus)
        app.screenAdded.connect(self._watch)
        app.screenRemoved.connect(self._schedule)
        for screen in app.screens():
            screen.availableGeometryChanged.connect(self._schedule)

    def _schedule(self, *_):
        self._timer.start()

    def eventFilter(self, obj, event):
        if obj == self.host and event.type() in (QEvent.Show, QEvent.WindowStateChange):
            # Native frame margins are only reliable after the window is shown.
            QTimer.singleShot(80 if event.type() == QEvent.WindowStateChange else 0,
                              self, self._fit_host)
        # Inspect the assigned rectangles after Qt has applied its layout.
        if (obj != self.host and event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show)
                and obj.isFloating()):
            self._schedule()
        if self._panels and event.type() in (QEvent.Resize, QEvent.LayoutRequest, QEvent.Show):
            self._fit.start()
        return False

    def _fit_host(self):
        host = self.host
        if not host.isVisible() or host.isMaximized() or host.isFullScreen() or host.isMinimized():
            return
        # DWM's visible border and fractional rounding can extend one to
        # two device pixels beyond Qt's reported normal frame.
        work = host.screen().availableGeometry().adjusted(2, 2, -2, -2)
        frame = host.frameGeometry()
        if work.contains(frame):
            return
        chrome = frame.size() - host.size()
        host.resize(host.size().boundedTo(work.size() - chrome))
        frame = host.frameGeometry()
        x = max(work.left(), min(frame.left(), work.right() + 1 - frame.width()))
        y = max(work.top(), min(frame.top(), work.bottom() + 1 - frame.height()))
        host.move(x, y)

    def _queue_fit(self, *_):
        self._fit.start()

    def _check_tab_focus(self, previous, current):
        # Qt keeps the children of background docks in the Tab chain.
        # Never leave keyboard input in a page parked outside the window.
        if not self._panels or not current or current.window() != self.host or self.focus:
            return
        for dock in (*self._panels, *self.docks):
            if dock.isAncestorOf(current) and not self.host.rect().intersects(dock.geometry()):
                peers = [p for p in self.host.tabifiedDockWidgets(dock)
                         if self.host.rect().intersects(p.geometry())]
                for bar in self.host.findChildren(QTabBar, options=Qt.FindDirectChildrenOnly):
                    if (bar.isVisible() and self.host.rect().intersects(bar.geometry())
                            and any(p.windowTitle() == bar.tabText(bar.currentIndex())
                                    for p in peers)):
                        if previous == bar:
                            peers[0].dismiss.setFocus()
                        else:
                            bar.setFocus()
                        return

    def _fit_panels(self):
        requested, self._requested = self._requested, None
        host = self.host
        if not self.active or self.focus or not host.isVisible() or host.isMinimized():
            return
        host.layout().activate()
        if requested and not requested.isFloating() and host.tabifiedDockWidgets(requested):
            requested.raise_()
        areas = {}
        for dock in (*self._panels, *self.docks):
            if dock.isVisible() and not dock.isFloating():
                areas.setdefault(host.dockWidgetArea(dock), []).append(dock)
        bounds = host.rect()
        if host.statusBar().isVisible():
            bounds.setBottom(host.statusBar().y() - 1)
        bars = host.findChildren(QTabBar, options=Qt.FindDirectChildrenOnly)
        previous, self._last_merge = self._last_merge, {}
        for area, group in areas.items():
            # Qt parks inactive tabs outside the window. Only the current
            # page of each tab stack consumes space.
            slots = [d for d in group if host.rect().intersects(d.geometry())
                     or not host.tabifiedDockWidgets(d)]
            panels = [d for d in slots if d in self._panels or any(
                p in self._panels for p in host.tabifiedDockWidgets(d))]
            if not panels:
                continue
            rects = [d.geometry() for d in slots]
            rects.extend(b.geometry() for b in bars if b.isVisible()
                         and host.rect().intersects(b.geometry())
                         and any(d.windowTitle() == b.tabText(b.currentIndex()) for d in slots))
            if len(slots) == 1:
                # All pages share one column. Keep even an oversized page
                # docked, with the title and tab bar outside its scroll area.
                height = bounds.bottom() + 1 - slots[0].y() - sum(r.height() for r in rects[1:])
                for page in group:
                    if page in self._panels:
                        page.fit_column(height)
                continue
            if all(bounds.contains(r) and not any(r.intersects(other) for other in rects[:i])
                   for i, r in enumerate(rects)):
                continue
            # Keep the built-in sidebar separate unless even one panel
            # alongside it overflows at the current window size.
            merge = panels if len(panels) > 1 else slots
            # Do not spin on a layout Qt refuses to change.
            state = tuple((d.objectName(), d.geometry().getRect()) for d in slots)
            self._last_merge[area] = state
            if previous.get(area) == state:
                continue
            focused = QApplication.focusWidget()
            current = next((d for d in panels if focused and d.isAncestorOf(focused)), None)
            target = requested if requested in merge else current or panels[-1]
            anchor = max(merge, key=lambda d: len(host.tabifiedDockWidgets(d)))
            moving = [page for dock in merge if dock != anchor
                      for page in (dock, *host.tabifiedDockWidgets(dock))
                      if page in group]
            for dock in moving:
                host.tabifyDockWidget(anchor, dock)
            target.raise_()
            if current == target and focused:
                focused.setFocus()
            self._requested = target
            self._fit.start()
        for bar in bars:
            if not bar.isVisible():
                continue
            bar.setFocusPolicy(Qt.StrongFocus if host.rect().intersects(bar.geometry())
                               else Qt.NoFocus)
            if bar.elideMode() != Qt.ElideNone:
                bar.setAccessibleName("停靠面板")
                bar.setElideMode(Qt.ElideNone)
                bar.setUsesScrollButtons(True)
            # Re-docking can preserve an obsolete scroll offset. Ask Qt
            # to reveal the selected tab without switching the dock page.
            index = bar.currentIndex()
            if (bar.count() > 1 and bar.tabRect(index).width() <= bar.width()
                    and not bar.rect().contains(bar.tabRect(index))):
                with QSignalBlocker(bar):
                    bar.setCurrentIndex(0 if index else 1)
                    bar.setCurrentIndex(index)

    def attach(self, dock, area):
        self._panels[dock] = area
        dock.installEventFilter(self)
        if not self.host.restoreDockWidget(dock):
            self.host.addDockWidget(area, dock)
        dock.show()
        dock.dockLocationChanged.connect(self._queue_fit)
        self._requested = dock
        self._fit.start()
        self.recover()
        self.changed.emit()

    def forget(self, dock):
        """Remove Python references even if Qt already destroyed the dock."""
        if self._requested is dock:
            self._requested = None
        self._panels.pop(dock, None)

    def detach(self, dock):
        self.forget(dock)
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
        self._fit.start()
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
            QTimer.singleShot(0, self, self._fit_host)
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
        if self._panels:
            self._fit.start()
        screens = QApplication.screens()
        if not screens:
            return
        rects = [s.availableGeometry() for s in screens]
        preferred = screens.index(self.host.screen()) if self.host.screen() in screens else 0
        _place(self.host, rects, preferred)
        occupied = []
        windows = self.floating()
        crowded = set()
        for dock in windows:
            _place(dock, rects, preferred, force=force)
            frame = dock.frameGeometry()
            screen = rects[preferred] if force else dock.screen().availableGeometry()
            if force or not screen.contains(frame) or any(frame.intersects(r) for r in occupied):
                dest = _free_frame(frame, screen, occupied, self.host.frameGeometry())
                if dest != frame:
                    dock.move(dest.topLeft())
                if any(dest.intersects(r) for r in occupied):
                    crowded.add(dock.screen())
            occupied.append(dock.frameGeometry())
            if force:
                dock.raise_()
        for screen in crowded:
            _tile_floating([d for d in windows if d.screen() == screen], screen.availableGeometry())
