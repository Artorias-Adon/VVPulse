"""Lifecycle and project grants for explicitly requested in-process panels."""

from threading import get_ident
from types import MappingProxyType

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QInputDialog, QWidget
from shiboken6 import isValid

from . import sdk
from .plugin_lifecycle import Lifetime
from .workspace import Pane

_AREAS = {
    "left": Qt.LeftDockWidgetArea, "right": Qt.RightDockWidgetArea,
    "top": Qt.TopDockWidgetArea, "bottom": Qt.BottomDockWidgetArea,
}


class _Subscription:
    """An optional trailing update, bounded by the number of project signals."""

    def __init__(self, session, callback, interval):
        self.session, self.callback = session, callback
        self.pending = {}
        self.reset_pending = False
        self.sending = False
        self.timer = None
        if interval:
            self.timer = QTimer(session.dock, singleShot=True, interval=interval)
            self.timer.timeout.connect(self.flush)

    def stage(self, changes, reset):
        # Stage every recipient before the first callback can enter a modal loop.
        # Merge by key, never by sample time (legal playback can go backwards).
        if reset:
            self.pending.clear()
            self.reset_pending = True
            if self.timer is not None:
                self.timer.stop()
        self.pending.update(changes)

    def dispatch(self):
        if self.sending or self.callback is None:
            return
        if self.timer is None or self.reset_pending:
            self.flush()
        elif self.pending and not self.timer.isActive():
            self.timer.start()

    def flush(self):
        if self.callback is None or self.sending:
            return
        self.sending = True
        try:
            while self.callback is not None and (self.reset_pending or self.pending):
                if not self.session.active:
                    self.session.close()
                    return
                values, self.pending = self.pending, {}
                reset, self.reset_pending = self.reset_pending, False
                self.callback(MappingProxyType(values), reset=reset)
                if self.timer is not None and self.pending and not self.reset_pending:
                    self.timer.start()
                    break
        except Exception:
            self.session.close(failed=True)
        finally:
            self.sending = False

    def cancel(self):
        self.session.check_thread()
        self.session.subscriptions.discard(self)
        self.pending.clear()
        self.reset_pending = False
        self.callback = None
        if self.timer is not None:
            if isValid(self.timer):
                self.timer.stop()
                self.timer.deleteLater()
            self.timer = None


class _Session:
    def __init__(self, manager, provider, key, dock, epoch):
        self._manager = manager
        self.provider, self.key, self.dock = provider, key, dock
        self._owner = get_ident()
        self._epoch = epoch
        self._generation = manager.generation
        self._life = Lifetime(lambda: self.active)
        self._revision = self._token = None
        self.subscriptions = set()
        self.themes = {}

    def check_thread(self):
        if get_ident() != self._owner:
            raise sdk.PluginError("请在工作台线程访问插件面板")

    @property
    def active(self):
        self.check_thread()
        if (self._manager is None or self._generation is not self._manager.generation
                or not isValid(self.dock)):
            return False
        host = self._manager.host
        return (host._calls.available() and host.runtime is not None
                and host.access.plugin_epoch(self.provider.id) == self._epoch
                and host.access.permits("plugin", self.provider))

    def _require(self):
        if not self.active:
            raise sdk.PluginError("面板授权已失效，请从插件中心重新打开")
        return self._manager.host

    @property
    def generation(self):
        return self._life.generation

    def on_invalidated(self, callback):
        return self._life.on_invalidated(callback)

    @property
    def project(self):
        return self._require().runtime.project

    @property
    def mode(self):
        return self._require().runtime.mode

    @property
    def theme(self):
        return self._require().theme

    @property
    def can_edit(self):
        return self.active and self._manager.host.files.can_edit

    def snapshot(self):
        return MappingProxyType(self._require().runtime.snapshot())

    def subscribe(self, callback, *, interval_ms=0):
        self._require()
        if not callable(callback) or type(interval_ms) is not int or not 0 <= interval_ms <= 60000:
            raise sdk.PluginError("请提供回调及 0 至 60000 的整数毫秒间隔")
        subscription = _Subscription(self, callback, interval_ms)
        self.subscriptions.add(subscription)
        return subscription.cancel

    def on_theme_changed(self, callback):
        self._require()
        if not callable(callback):
            raise sdk.PluginError("请提供有效的主题回调")
        key = object()
        self.themes[key] = callback

        def unsubscribe():
            self.check_thread()
            self.themes.pop(key, None)
        return unsubscribe

    def read_config(self):
        host = self._require()
        token, _, data = host.files.extension_context(self.provider)
        self._revision, self._token = object(), token
        return self._revision, data if data is not None else {}

    def save_config(self, revision, data):
        host = self._require()
        if self._revision is None or self._revision is not revision:
            raise sdk.PluginError("配置已失效，请先重新读取本插件的配置")
        host.files.commit_extension(self.provider, self._token, data)
        return self.read_config()[0]

    def close(self, *, failed=False):
        if self._manager is not None:
            self._manager.drop(self, failed=failed)

    def invalidate(self):
        self._manager = None
        self._revision = self._token = None
        self.themes.clear()
        for item in tuple(self.subscriptions):
            item.cancel()
        self._life._finish()
        self.dock = None


class WorkspacePanels:
    """The host owns every dock. Layouts cannot instantiate or authorize one."""

    def __init__(self, host):
        self.host = host
        self.generation = object()
        self._publication = None
        self.sessions = {}
        self._opening = False
        self._owner = get_ident()
        host.destroyed.connect(self._destroyed)

    def _destroyed(self):
        self.host._calls.shutdown()
        self.generation = object()
        self._publication = None
        for session in tuple(self.sessions.values()):
            session.invalidate()
        self.sessions.clear()
        self.host = None

    def open(self, provider):
        """Called only on acceptance of the explicit trust-and-open-panel action."""
        if self._owner != get_ident() or self._opening:
            raise sdk.PluginError("请在工作台线程完成当前面板操作后重试")
        host = self.host
        if not host._calls.available() or host.runtime is None:
            raise sdk.PluginError("请先打开工程，再选择插件面板")
        if type(provider) is not sdk.Plugin:
            raise sdk.PluginError("此入口不支持插件面板")
        matching = [p for p in host.providers if p.id == provider.id]
        if len(matching) != 1 or matching[0] is not provider:
            raise sdk.PluginError("未找到唯一的当前插件入口")
        self._opening = True
        generation, epoch = self.generation, host.access.plugin_epoch(provider.id)
        try:
            specs = provider._panel_specs(host.access)
            name = next(iter(specs))
            if len(specs) > 1:
                choices = {f"{spec.title}  ·  {name}": name for name, spec in specs.items()}
                item, ok = QInputDialog.getItem(host, "工作区面板", "选择面板", list(choices), 0, False)
                if not ok:
                    return
                name = choices[item]
            if (generation is not self.generation or host.access.plugin_epoch(provider.id) != epoch
                    or not host.access.permits("plugin", provider)):
                raise sdk.PluginError("工程或面板权限已变化，请重新打开")
            self.prune()
            host.layouts.set_focus(False)
            key = (provider.id, name)
            if key in self.sessions:
                self.reveal(key)
                return
            self._create(provider, key, specs[name], epoch)
        finally:
            self._opening = False

    def _create(self, provider, key, spec, epoch):
        host = self.host
        dock = Pane(spec.title, f"plugin/{key[0]}/{key[1]}", "plugins", host)
        dock.dismiss.setToolTip("关闭面板并停止订阅，可从插件中心重新打开")
        dock.dismiss.setAccessibleName("关闭" + spec.title)
        dock.theme = host.theme
        dock.setStyleSheet(host._sheet)
        dock.update_icons()
        session = _Session(self, provider, key, dock, epoch)
        dock.destroyed.connect(lambda *_: self._pane_destroyed(session))
        try:
            content = spec.create(dock, session)
            if not session.active:
                raise sdk.PluginError("当前工程或面板授权已变化")
            if not isinstance(content, QWidget) or content.parentWidget() is not dock or content.isWindow():
                raise sdk.PluginError("面板应返回以提供的容器为父对象的控件")
            dock.setWidget(content)
        except Exception:
            session.invalidate()
            if isValid(dock):
                dock.deleteLater()
            raise
        self.sessions[key] = session
        dock.closed.connect(session.close)
        dock.topLevelChanged.connect(host._layout_changed)
        dock.visibilityChanged.connect(host._layout_changed)
        host.layouts.attach(dock, _AREAS[spec.area])
        self.reveal(key)
        self._refresh_menu()

    def _refresh_menu(self):
        menu = self.host.panels_menu
        menu.clear()
        menu.setEnabled(bool(self.sessions))
        for key, session in self.sessions.items():
            title = session.dock.windowTitle().replace("&", "&&")
            action = menu.addAction(f"{title}  ·  {key[0]}")
            action.triggered.connect(lambda checked=False, name=key: self.reveal(name))

    def reveal(self, key):
        if self.host is None:
            return
        self.prune()
        if key in self.sessions:
            self.host.layouts.set_focus(False)
            dock = self.sessions[key].dock
            dock.show()
            dock.raise_()
            if dock.isFloating():
                dock.activateWindow()
            dock.widget().setFocus()

    def _pane_destroyed(self, session):
        if self.sessions.get(session.key) is not session:
            return
        self.sessions.pop(session.key)
        self.host.layouts.forget(session.dock)
        session.invalidate()
        if self.host is not None and isValid(self.host):
            self._refresh_menu()

    def drop(self, session, *, failed=False):
        dock = session.dock
        if self.sessions.get(session.key) is not session:
            return
        self.sessions.pop(session.key)
        self.host.layouts.forget(dock)
        session.invalidate()
        if self.host is None or not isValid(self.host) or not isValid(dock):
            return
        self.host.layouts.detach(dock)
        dock.deleteLater()
        self._refresh_menu()
        if failed:
            self.host.diagnostics.warnings += 1
            self.host.statusBar().showMessage("一个插件面板更新失败，已关闭该面板", 6500)

    def prune(self, plugin_id=None):
        for session in tuple(self.sessions.values()):
            if session.provider.id == plugin_id or not session.active:
                session.close()

    def close_all(self):
        self._publication = None
        self.generation = object()
        for session in tuple(self.sessions.values()):
            session.close()

    def help_key(self, widget):
        for session in self.sessions.values():
            if widget is not None and session.dock.isAncestorOf(widget) and session.active:
                return session.provider.id
        return "studio"

    def set_theme(self):
        self.prune()
        for session in tuple(self.sessions.values()):
            if not session.active:
                continue
            dock = session.dock
            dock.theme = self.host.theme
            dock.setStyleSheet(self.host._sheet)
            dock.update_icons()
            try:
                for key, callback in tuple(session.themes.items()):
                    if session.active and key in session.themes:
                        callback(self.host.theme)
            except Exception:
                session.close(failed=True)

    def publish(self, changed=None, *, reset=False):
        """A nested publication supersedes the older dispatch, including resets."""
        revision = self._publication = object()
        runtime = self.host.runtime
        values = None
        recipients = []
        for session in tuple(self.sessions.values()):
            if not session.subscriptions or not session.active:
                continue
            if values is None:
                samples = runtime.snapshot() if reset else {key: runtime.latest(key) for key in changed}
                values = MappingProxyType(samples)
            for item in session.subscriptions:
                item.stage(values, reset)
                recipients.append(item)
        # Closing an unauthorized panel can also enter another event loop.
        self.prune()
        for item in recipients:
            if self._publication is not revision:
                break
            item.dispatch()
