"""Explicit, in-process providers. Discovery never imports provider modules."""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from importlib.util import find_spec
from pathlib import Path
from threading import get_ident
from typing import Protocol

from . import __version__
from .core import Runtime
from .panel_api import PanelSession, PanelSpec, declarations
from .permissions import OFFLINE, AccessSession, CapabilitySpec

GROUP = "vvpulse.providers"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class PluginError(ValueError):
    """The requested provider could not be discovered, loaded or opened."""


class _ExpiredCall(PluginError):
    """Studio cancelled a stale UI call before it could return a result."""


class Provider(Protocol):
    """The contract for a trusted provider instance."""

    id: str
    title: str
    description: str

    def open(self, parent: object) -> Runtime | None:
        """Open the selected workspace, returning None on cancellation."""
        ...


_Loader = Callable[[], Provider | type[Provider]]


@dataclass(frozen=True, slots=True)
class Plugin:
    """Metadata for a selectable provider, with deferred loading."""

    id: str
    title: str
    _load: _Loader = field(repr=False)
    _entry: EntryPoint | None = field(default=None, repr=False)

    def metadata(self):
        """Entry-point declarations from the environment, never a trust decision."""
        entry = self._entry
        result = {"id": self.id, "distribution": None, "version": None, "entry": None}
        if entry is not None:
            try:
                result["entry"] = entry.value
                result["distribution"] = entry.dist.name
                result["version"] = entry.dist.version
            except (AttributeError, OSError, ValueError, KeyError):
                pass
        return result

    def matches_offline_package(self):
        """Recognize the expected local wheel, not merely an entry-point spelling."""
        entry = self._entry
        if self.id not in OFFLINE or entry is None or entry.dist is None:
            return False
        module = f"vvpulse_{self.id}"
        try:
            if (entry.group != GROUP or entry.name != self.id or entry.value != f"{module}:provider"
                    or entry.dist.name != f"vvpulse-{self.id}" or entry.dist.version != __version__):
                return False
            # Top-level module lookup only. Never import the package for identification.
            source = Path(entry.dist.locate_file(f"{module}/__init__.py")).resolve(strict=True)
            spec = find_spec(module)
            return bool(spec and spec.origin and Path(spec.origin).resolve(strict=True) == source)
        except (AttributeError, OSError, ImportError, TypeError, ValueError, RuntimeError):
            return False

    def _provider(self):
        if self._entry is not None and (
                self._entry.name != self.id or self._entry.group != GROUP):
            raise PluginError("插件入口身份不一致")
        loaded = self._load()
        provider = loaded() if isinstance(loaded, type) else loaded
        identifier = getattr(provider, "id", None)
        if type(identifier) is not str or identifier != self.id:
            raise PluginError(f"插件 ID 与入口 {self.id!r} 不一致")
        title = getattr(provider, "title", None)
        if (
            not isinstance(title, str)
            or not title.strip()
            or not isinstance(getattr(provider, "description", None), str)
            or not callable(getattr(provider, "open", None))
        ):
            raise PluginError(f"插件 {self.id!r} 未实现 Provider 接口")
        return provider

    def _panel_specs(self, access: AccessSession) -> dict[str, PanelSpec]:
        """Resolve only after Studio has obtained explicit panel consent."""
        if not access.audit("plugin", self):
            raise PluginError("当前会话不能打开插件面板")
        try:
            provider = self._provider()
            if not access.permits("plugin", self):
                raise PluginError("当前会话不能读取面板声明")
            specs = declarations(provider)
            if not access.permits("plugin", self):
                raise PluginError("当前会话不能打开此面板")
            return specs
        except ValueError as exc:
            raise PluginError(str(exc)) from exc
        except Exception as exc:
            raise PluginError("读取插件面板声明失败，请核对插件版本") from exc

    def _resolve(self, feature, version):
        # A feature name never becomes a module or attribute lookup.
        table = getattr(self._provider(), "capabilities", None)
        if isinstance(table, Mapping):
            for key, callback in table.items():
                if (type(key) is tuple and len(key) == 2 and type(key[0]) is str
                        and type(key[1]) is int and key == (feature, version) and callable(callback)):
                    return callback
        raise PluginError("未声明可调用的插件功能或版本。")

    def open(self, parent: object) -> Runtime | None:
        """Import and run only this provider, after explicit user selection."""
        try:
            access = getattr(parent, "access", None)
            if isinstance(access, AccessSession) and not access.audit("plugin", self):
                raise PluginError("当前会话禁止加载此插件。")
            provider = self._provider()
            if isinstance(access, AccessSession) and not access.permits("plugin", self):
                raise PluginError("当前会话禁止打开此插件。")
            result = provider.open(parent)
            if result is not None and not isinstance(result, Runtime):
                raise PluginError(f"插件 {self.id!r} 应返回 Runtime 或 None")
            return result
        except PluginError:
            raise
        except Exception as exc:
            raise PluginError(f"无法打开插件 {self.id!r}，{exc}") from exc


class CapabilitySession:
    """One host's discovered plugins and explicitly approved entry points.

    Resolve on the owner thread. A returned compiler holds no Qt callback and
    can run on a worker. Never hold a lock over a provider call or modal loop.
    """

    def __init__(self, access: AccessSession, providers: Iterable[Plugin]):
        self.access = access
        self.providers = tuple(providers)
        self._owner = get_ident()
        self._grants = {}
        self._pending = set()
        self._closed = False

    def close(self):
        self._closed = True
        self._grants.clear()

    def revoke(self, identifier):
        """Drop grants both to and from a disabled provider, without resolving code."""
        for grant, (provider, caller, _) in tuple(self._grants.items()):
            if provider.id == identifier or getattr(caller, "id", None) == identifier:
                del self._grants[grant]

    def _epochs(self, key, caller):
        return (self.access.plugin_epoch(key[0]),
                self.access.plugin_epoch(caller.id) if caller is not None else 0)

    def _deny(self, key, message):
        self.access.capability_event(key, "拒绝")
        raise PluginError(message)

    def _check(self, key, plugin, caller, epochs):
        if (self._closed or type(plugin) is not Plugin or type(plugin.id) is not str or plugin.id != key[0]
                or not any(item is plugin for item in self.providers)
                or not self.access.permits("plugin", plugin)
                or (caller is not None and not self.access.permits("plugin", caller))
                or epochs != self._epochs(key, caller)):
            self._deny(key, "该插件功能在当前会话中不可用，请核对权限与组件来源。")

    def request(self, provider_id, feature, version, *, confirm, editor_context, caller=None):
        key = (provider_id, feature, version)
        if (type(provider_id) is not str or type(feature) is not str or type(version) is not int
                or key not in self.access.capabilities):
            self._deny(None, "不支持所请求的插件功能或版本。")
        if get_ident() != self._owner:
            self._deny(key, "请在工作台线程请求插件功能。")
        if self._closed or self.access.mode == "view":
            self._deny(key, "当前会话禁止使用插件。")
        spec = self.access.capabilities[key]
        if spec.editor and not callable(editor_context):
            self._deny(key, "当前宿主没有提供编辑器调用环境。")
        matches = [p for p in self.providers if type(p) is Plugin and p.id == provider_id]
        if len(matches) != 1:
            self._deny(key, f"未找到唯一可用的 {provider_id.title()} 插件，请检查安装和入口。")
        plugin = matches[0]
        if caller is not None and not isinstance(getattr(caller, "id", None), str):
            self._deny(key, "调用方没有有效的插件标识。")
        epochs = self._epochs(key, caller)
        self._check(key, plugin, caller, epochs)
        grant = id(caller), key, epochs
        if grant in self._grants:
            granted, source, handle = self._grants[grant]
            if granted is not plugin or source is not caller:
                self._deny(key, "插件入口已变化，请重新启动工作台。")
            return handle
        if key in self._pending:
            self._deny(key, "该插件功能正在等待确认。")

        self._pending.add(key)
        try:
            try:
                consent = confirm(key)
            except Exception as exc:
                self.access.capability_event(key, "失败")
                raise PluginError("无法确认插件功能授权。") from exc
            if consent is not True:
                self.access.capability_event(key, "取消")
                return None
            self._check(key, plugin, caller, epochs)
            try:
                callback = plugin._resolve(feature, version)
            except Exception as exc:
                self.access.capability_event(key, "失败")
                raise PluginError(f"{provider_id.title()} 无法提供「{spec.title}」，"
                                  "请核对插件版本和安装。") from exc
            self._check(key, plugin, caller, epochs)
            handle = self._guarded(key, plugin, caller, epochs, callback, editor_context if spec.editor else None)
            self._grants[grant] = (plugin, caller, handle)
            self.access.capability_event(key, "授权")
            return handle
        finally:
            self._pending.discard(key)

    def _guarded(self, key, plugin, caller, epochs, callback, context):
        def invoke(*args, **kwargs):
            if context is not None and get_ident() != self._owner:
                self._deny(key, "请在工作台线程打开编辑器。")
            self._check(key, plugin, caller, epochs)
            try:
                if context is None:
                    result = callback(*args, **kwargs)
                else:
                    with context(plugin):
                        result = callback(*args, **kwargs)
            except _ExpiredCall:
                self._deny(key, "工程或授权已变化，已丢弃编辑结果")
            except ValueError:
                self.access.capability_event(key, "失败")
                raise
            except Exception as exc:
                self.access.capability_event(key, "失败")
                title = self.access.capabilities[key].title
                raise PluginError(f"{plugin.id.title()} 的「{title}」执行失败。") from exc
            self._check(key, plugin, caller, epochs)
            if context is None and result is None:
                self.access.capability_event(key, "失败")
                raise PluginError("该插件功能未返回计算结果。")
            self.access.capability_event(key, "取消" if result is None else "允许")
            return result

        return invoke


def _title(identifier: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_.]+", identifier) if part)


def discover(*, providers: Iterable[Provider] = ()) -> tuple[Plugin, ...]:
    """Read entry point metadata and merge explicitly trusted provider instances.

    Conflicting IDs disable all contenders, independent of discovery order.
    """
    try:
        installed = tuple(entry_points(group=GROUP))
    except Exception as exc:
        raise PluginError(f"读取已安装的插件列表失败，{exc}") from exc

    candidates: dict[str, Plugin | None] = {}

    def register(identifier: str, title: str, load: _Loader, entry=None) -> None:
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            warnings.warn(f"忽略无效插件 ID {identifier!r}", stacklevel=3)
            return
        key = re.sub(r"[-_.]+", "-", identifier.lower())
        if key in candidates:
            candidates[key] = None
            warnings.warn(f"插件 ID 冲突，已停用全部同名入口 {identifier!r}", stacklevel=3)
            return
        if not isinstance(title, str) or not title.strip():
            raise PluginError(f"插件 {identifier!r} 缺少有效标题")
        candidates[key] = Plugin(identifier, title, load, entry)

    for entry in installed:
        register(entry.name, _title(entry.name), entry.load, entry)
    for provider in providers:
        try:
            register(provider.id, provider.title, lambda obj=provider: obj)
        except AttributeError as exc:
            raise PluginError("提供方缺少 id 或 title 属性") from exc
    return tuple(plugin for key in sorted(candidates) if (plugin := candidates[key]) is not None)
