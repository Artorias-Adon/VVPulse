"""Window-local scopes for trusted, synchronous Studio UI calls."""
from contextlib import contextmanager
from threading import get_ident
from weakref import ref

from PySide6.QtCore import QEvent, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox
from shiboken6 import isValid

from .sdk import PluginError


class Lifetime:
    """UI-only cancellation notification. No data or authority is conveyed."""

    def __init__(self, valid):
        self._owner = get_ident()
        self._valid = valid
        self._generation = object()
        self._listeners = {}

    def _check(self):
        if get_ident() != self._owner:
            raise PluginError("请在工作台线程访问插件会话")

    @property
    def active(self):
        self._check()
        return self._valid is not None and self._valid()

    @property
    def generation(self):
        self._check()
        return self._generation

    def on_invalidated(self, callback):
        if not self.active or not callable(callback):
            raise PluginError("订阅无效或插件会话已结束")
        key = object()
        self._listeners[key] = callback

        def unsubscribe():
            self._check()
            self._listeners.pop(key, None)
        return unsubscribe

    def _finish(self):
        self._check()
        self._valid = None
        for key in reversed(tuple(self._listeners)):
            callback = self._listeners.pop(key, None)
            if callback is not None:
                try:
                    callback()
                except Exception:
                    # One broken cleanup must not prevent other windows clearing.
                    continue


class StudioCalls(QObject):
    changed = Signal()

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self._owner = get_ident()
        self._open = {}
        self._stack = []
        self._closed = False
        self.document_generation = object()
        self._switching = False
        self.changed.connect(self.refresh)
        host.access._changed = self.changed.emit
        host.destroyed.connect(self.shutdown)
        if host.access.session is not None:
            # Account changes outside this window have no local mutation event.
            self._timer = QTimer(self, interval=500)
            self._timer.timeout.connect(self.refresh)
            self._timer.start()

    def current(self):
        if get_ident() != self._owner or not self._stack:
            raise PluginError("请在当前工作台的插件调用内取得会话")
        return self._stack[-1]

    def refresh(self):
        if not self._closed:
            self._expire(lambda call: not call.active)
            self.host.panels.prune()

    def available(self):
        return not self._closed and not self._switching and isValid(self.host)

    def _expire(self, predicate):
        stale = [c for c in reversed(tuple(self._open)) if predicate(c)]
        for call in stale:
            call._valid = None
        for call in stale:
            call._finish()

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.document_generation = None
        self.host.access._changed = None
        if hasattr(self, "_timer") and isValid(self._timer):
            self._timer.stop()
        self._expire(lambda call: True)

    def replace(self):
        if not self.available():
            raise PluginError("工作台已关闭或正在切换工程")
        self._switching = True
        self.document_generation = object()
        try:
            self._expire(lambda call: True)
            self.host.panels.close_all()
        finally:
            self._switching = False
        if not self.available():
            raise PluginError("工作台已关闭")

    @contextmanager
    def guard(self, provider, caller=None):
        access = self.host.access
        actors = [provider] if caller is None else [provider, caller]
        epochs = [(p, access.plugin_epoch(p.id)) for p in actors]

        def valid():
            return (self.available() and
                    all(access.plugin_epoch(p.id) == epoch and access.permits("plugin", p)
                        for p, epoch in epochs))

        call = Lifetime(valid)
        if not call.active:
            raise PluginError("插件会话不可用")
        self._open[call] = None
        try:
            yield call
        finally:
            self._open.pop(call, None)
            call._finish()

    @contextmanager
    def expose(self, call):
        if not self._stack:
            QApplication.instance().installEventFilter(self)
        self._stack.append(call)
        try:
            yield
        finally:
            self._stack.pop()
            if not self._stack and isValid(self) and QApplication.instance() is not None:
                QApplication.instance().removeEventFilter(self)

    def eventFilter(self, obj, event):
        # Compatibility fallback for existing Studio-parented modal providers.
        # Never search or close arbitrary top-level windows.
        if (self._closed or event.type() != QEvent.Show or not self._stack or not isinstance(obj, QDialog)
                or isinstance(obj, (QMessageBox, QFileDialog)) or not obj.isModal()):
            return False
        parent = obj.parentWidget()
        while parent is not None and parent is not self.host:
            parent = parent.parentWidget()
        if parent is None:
            return False
        call = self.current()
        dialog = ref(obj)

        def reject():
            window = dialog()
            if window is not None and isValid(window) and isValid(self.host) and window.isVisible():
                window.reject()

        if call.active:
            unsubscribe = call.on_invalidated(reject)
            obj.finished.connect(lambda *_: unsubscribe())
        else:
            QTimer.singleShot(0, obj, reject)
        return False
