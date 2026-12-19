"""Studio launch, non-blocking brand animation and built-in help preflight."""

from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPointF, QRectF, QSettings, QStandardPaths,
    Qt, QThreadPool, QTimer, QVariantAnimation, Signal, Slot,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QMessageBox, QPushButton, QWidget

from .accounts import AccountError, AccountStore, LocalSession
from .preferences import project_path
from .project_files import checked_path


def system_reduced_motion():
    # QAccessibilityHints was introduced after our minimum supported Qt.
    hints = QApplication.styleHints()
    if not hasattr(hints, "accessibility"):
        return False
    accessibility = hints.accessibility()
    return (hasattr(accessibility, "motionPreference")
            and accessibility.motionPreference().name == "ReducedMotion")


class PulseIntro(QWidget):
    """Small child overlay. Skip on first interaction without consuming it."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("studioIntro")
        self.setAccessibleName("VVPulse 启动动画")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.status = "工作台已就绪"
        self.skip = QPushButton("跳过", self)
        self.skip.setFocusPolicy(Qt.NoFocus)
        self.skip.setStyleSheet("QPushButton{color:#d0e0ed;background:#254763;border:none;"
                                "padding:4px 12px;border-radius:6px;} QPushButton:hover{background:#345b75;}")
        self.skip.clicked.connect(self.close)
        self.animation = QVariantAnimation(self)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setDuration(1560)
        self.animation.setEasingCurve(QEasingCurve.OutCubic)
        self.animation.valueChanged.connect(self.update_frame)
        self.animation.finished.connect(self.close)
        self.progress = 0.0
        self.place()
        QApplication.instance().installEventFilter(self)
        self.show()
        self.raise_()
        self.animation.start()

    def place(self):
        parent = self.parentWidget()
        w, h = min(402, parent.width()), min(164, parent.height())
        self.setGeometry((parent.width() - w) // 2, (parent.height() - h) // 2, w, h)
        self.skip.adjustSize()
        self.skip.move(w - self.skip.width() - 16, h - self.skip.height() - 14)

    def eventFilter(self, watched, event):
        parent = self.parentWidget()
        kind = event.type()
        if watched is parent and kind == QEvent.Resize:
            self.place()
        elif watched is parent and kind in (QEvent.Hide, QEvent.Close):
            self.close()
        elif (kind in (QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel)
              and isinstance(watched, QWidget) and watched.window() is parent.window()
              and watched is not self.skip):
            self.close()
            return kind == QEvent.KeyPress and event.key() == Qt.Key_Escape
        return False

    def closeEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.animation.stop()
        super().closeEvent(event)

    def update_frame(self, progress):
        self.progress = progress
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#142c47"))
            p.drawRoundedRect(QRectF(self.rect()), 16, 16)
            p.setPen(QPen(QColor("#254763"), 1))
            p.drawLine(24, 110, self.width() - 24, 110)
            # Trace the two Vs in order. The warm point rises from the baseline.
            p.save()
            p.translate(23, 19)
            p.scale(1.76, 1.76)
            center = QPointF(29.5, 17 - 9 * self.progress)
            radius = 8 * self.progress
            halo = QRadialGradient(center, radius * 2 + 1)
            halo.setColorAt(0, QColor(255, 177, 80, 144))
            halo.setColorAt(1, QColor(255, 177, 80, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(halo)
            p.drawEllipse(center, 2 * radius, 2 * radius)
            p.setBrush(QColor("#ffab49"))
            p.drawEllipse(center, radius, radius)
            p.setBrush(Qt.NoBrush)
            p.setClipRect(QRectF(0, 0, 50 * min(1, self.progress * 1.2), 48))
            for color, points in (("#5bdace", [(3, 18), (7, 18), (15, 39), (23, 18)]),
                                  ("#f7faff", [(23, 18), (31, 39), (39, 18), (45, 18)])):
                path = QPainterPath()
                path.moveTo(*points[0])
                for point in points[1:]:
                    path.lineTo(*point)
                p.setPen(QPen(QColor(color), 4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(path)
            p.restore()
            font = QFont(self.font())
            font.setPixelSize(33)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor("#f7faff"))
            p.drawText(127, 61, "VVPulse")
            font.setPixelSize(14)
            font.setBold(False)
            font.setLetterSpacing(QFont.AbsoluteSpacing, 4)
            p.setFont(font)
            p.setPen(QColor("#5bdace"))
            p.drawText(130, 85, "STUDIO")
            p.setFont(self.font())
            p.setPen(QColor("#d0e0ed"))
            p.drawText(QRectF(24, 110, self.width() - 140, 54),
                       Qt.AlignLeft | Qt.AlignVCenter, self.status)


def show_intro(parent, *, reduced=False):
    for old in parent.findChildren(PulseIntro, options=Qt.FindDirectChildrenOnly):
        old.close()
    if not reduced and not system_reduced_motion():
        return PulseIntro(parent)
    return None


def check_help():
    from .help_catalog import load_catalog
    guide, = load_catalog()
    return guide.available and all(
        block.path is not None for topic in guide.topics for block in topic.blocks
        if block.kind in ("image", "video")
    )


class _HelpCheck(QObject):
    checked = Signal(bool)

    def run(self):
        try:
            ready = check_help()
        except (OSError, ValueError, RuntimeError):
            ready = False
        try:
            self.checked.emit(ready)
        except RuntimeError:
            # QApplication may already have released Qt objects during shutdown.
            pass


class Startup(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.help_ready = None
        self.monitor = QTimer(self)
        self.monitor.setInterval(1000)
        self.monitor.timeout.connect(self.check_session)

    def check_session(self):
        if self.window.access.active:
            return True
        self.monitor.stop()
        self.hide_session()
        self.window.close()
        QMessageBox.information(None, "请重新登录", "账户状态已更改或账户配置不可用。请重新启动工作台。")
        if not any(isinstance(widget, QMainWindow) and widget.isVisible()
                   for widget in QApplication.topLevelWidgets()):
            QApplication.exit(0)
        return False

    def hide_session(self):
        # QWidget.isAncestorOf stops at top-level boundaries (including docks
        # and modal editors). Follow QObject ownership across those boundaries.
        dialogs = []
        for widget in QApplication.topLevelWidgets():
            owner = widget
            while owner is not None and owner is not self.window:
                owner = owner.parent()
            if owner is self.window:
                widget.hide()
                if isinstance(widget, QDialog):
                    dialogs.append(widget)
        # Hide every surface before callbacks can spin another modal event loop.
        for dialog in dialogs:
            QDialog.done(dialog, QDialog.Rejected)

    def start(self, *, path=None, warning=""):
        window = self.window
        if window.access.session and window.access.session.store is not None:
            if not self.check_session():
                return
            self.monitor.start()
        values = window.preferences.values
        store = window.settings
        first = store is None or not store.contains("startup/introSeen")
        if first and store is not None:
            store.setValue("startup/introSeen", True)
        if values.prepare_help:
            check = _HelpCheck()
            check.checked.connect(self._checked, Qt.QueuedConnection)
            QThreadPool.globalInstance().start(check.run)
        window.show()
        if warning:
            window._warning("离线插件已停用", warning)
        elif values.animation == "always" or (values.animation == "first" and first):
            intro = show_intro(window, reduced=values.reduce_motion)
            if intro and values.prepare_help:
                intro.status = "正在检查内置帮助"
        if path is not None:
            window.files.open(path)
            return
        if window.access.mode != "engineering" or window.files.recovery_count:
            return
        target = values.project if values.mode == "specific" else ""
        if values.mode == "last" and values.remember_recent:
            target = next(iter(window.files.recent()), "")
        if target:
            try:
                target = project_path(target)
            except ValueError:
                return
            window.files.open(target)

    @Slot(bool)
    def _checked(self, ready):
        self.help_ready = ready
        for intro in self.window.findChildren(PulseIntro, options=Qt.FindDirectChildrenOnly):
            intro.status = "内置帮助已就绪" if ready else "内置帮助不完整"
            intro.update()


def resolve_session(app, access) -> LocalSession | None:
    app.setApplicationName("VVPulse")
    directory = QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation)
    if not directory:
        raise OSError("无法定位本机设置目录。")
    store = AccountStore(Path(directory))
    personal = store.initial(access)
    if personal is not None:
        return personal
    from .accounts_ui import LoginDialog
    dialog = LoginDialog(store, access)
    return dialog.session if dialog.exec() else None


def launch(app, window_cls, *, path=None, installer=None, access="engineering", startup_warning=""):
    # Resolve identity before reading preferences, constructing the main window
    # (including plugin discovery) or inspecting any recent projects.
    try:
        session = resolve_session(app, access)
        if session is None:
            return 0
        if session.store is not None and not session.store.is_current(session):
            raise AccountError("会话已失效。")
        settings_path = checked_path(session.directory / "settings.ini")
    except (OSError, ValueError):
        QMessageBox.critical(None, "无法启动工作台", "本机账户或配置目录不可用。请联系管理员检查配置。")
        return 1
    store = QSettings(str(settings_path), QSettings.IniFormat)
    store.setFallbacksEnabled(False)
    window = window_cls(providers=[] if startup_warning else None, installer=installer,
                        access=session.access, settings=store, session=session)
    window.startup = Startup(window)
    window.startup.start(path=path, warning=startup_warning)
    if not window.access.active:
        return 1
    return app.exec()
