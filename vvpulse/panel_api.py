"""Typed, Qt-free declarations for optional trusted Studio panels."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Protocol

from .core import Project, Sample

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from .workspace_theme import Theme

_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")


class Update(Protocol):
    def __call__(self, changes: Mapping[str, Sample], *, reset: bool) -> None:
        """When reset is true, replace all prior readings even if time moved back."""
        ...


class PluginSession(Protocol):
    """UI-thread lifetime only. Capture the generation, never use a grant on workers."""

    @property
    def active(self) -> bool: ...

    @property
    def generation(self) -> object: ...

    def on_invalidated(self, callback: Callable[[], None]) -> Callable[[], None]: ...


class PanelSession(Protocol):
    """A single project grant, callable on the UI thread only."""

    @property
    def active(self) -> bool: ...

    @property
    def project(self) -> Project: ...

    @property
    def mode(self) -> str: ...

    @property
    def theme(self) -> Theme: ...

    @property
    def can_edit(self) -> bool: ...

    def snapshot(self) -> Mapping[str, Sample]: ...

    def subscribe(self, callback: Update, *, interval_ms: int = 0) -> Callable[[], None]: ...

    def on_theme_changed(self, callback: Callable[[Theme], None]) -> Callable[[], None]: ...

    def read_config(self) -> tuple[object, dict]: ...

    def save_config(self, revision: object, data: dict) -> object: ...


class ManagedPanelSession(PanelSession, PluginSession, Protocol):
    """Optional extended panel contract. Existing v1 implementations stay valid."""


@dataclass(frozen=True, slots=True)
class PanelSpec:
    title: str
    create: Callable[[QWidget, PanelSession], QWidget]
    area: str = "right"

    def __post_init__(self):
        if (type(self.title) is not str or not self.title.isprintable() or not self.title.strip()
                or len(self.title) > 48 or not callable(self.create)
                or self.area not in ("left", "right", "top", "bottom")):
            raise ValueError("面板需要简短的纯文本标题、创建函数和可用停靠区域")


def declarations(provider) -> dict[str, PanelSpec]:
    """Filter by known API version only after a trusted provider was loaded."""
    panels = getattr(provider, "panels", None)
    if not isinstance(panels, Mapping) or len(panels) > 32:
        raise ValueError("插件未声明工作区面板，或声明超过数量限制")
    supported = {}
    for key, spec in panels.items():
        if (type(key) is not tuple or len(key) != 2 or type(key[0]) is not str
                or not _NAME.fullmatch(key[0]) or type(key[1]) is not int or key[1] < 1):
            raise ValueError("插件面板标识或版本无效")
        if key[1] == 1:
            if type(spec) is not PanelSpec:
                raise ValueError("插件面板声明无效")
            supported[key[0]] = spec
    if not supported:
        raise ValueError("此插件未提供兼容版本的工作区面板，请使用普通打开方式")
    return supported
