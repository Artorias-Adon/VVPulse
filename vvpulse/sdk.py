"""Explicit, in-process providers. Discovery never imports provider modules."""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from importlib.util import find_spec
from pathlib import Path
from typing import Protocol

from . import __version__
from .core import Runtime
from .permissions import OFFLINE, AccessSession

GROUP = "vvpulse.providers"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class PluginError(ValueError):
    """The requested provider could not be discovered, loaded or opened."""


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

    def open(self, parent: object) -> Runtime | None:
        """Import and run only this provider, after explicit user selection."""
        try:
            access = getattr(parent, "access", None)
            if isinstance(access, AccessSession) and not access.audit("plugin", self):
                raise PluginError("当前会话禁止加载此插件。")
            loaded = self._load()
            provider = loaded() if isinstance(loaded, type) else loaded
            if getattr(provider, "id", None) != self.id:
                raise PluginError(f"插件 ID 与入口 {self.id!r} 不一致")
            title = getattr(provider, "title", None)
            if (
                not isinstance(title, str)
                or not title.strip()
                or not isinstance(getattr(provider, "description", None), str)
                or not callable(getattr(provider, "open", None))
            ):
                raise PluginError(f"插件 {self.id!r} 未实现 Provider 接口")
            result = provider.open(parent)
            if result is not None and not isinstance(result, Runtime):
                raise PluginError(f"插件 {self.id!r} 应返回 Runtime 或 None")
            return result
        except PluginError:
            raise
        except Exception as exc:
            raise PluginError(f"无法打开插件 {self.id!r}，{exc}") from exc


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
