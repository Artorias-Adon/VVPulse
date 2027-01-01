"""Per-window operator controls. This is not a security boundary for Python code."""

from collections import deque
from dataclasses import dataclass
import re
from threading import RLock
from time import strftime
from types import MappingProxyType

ACCESS = {
    "engineering": "工程模式",
    "offline": "离线分析",
    "view": "只看工程",
}
ROLE_TITLES = {
    "personal": "个人", "admin": "管理员", "engineer": "工程师",
    "analyst": "分析员", "observer": "观察员",
}
ROLE_LIMITS = {
    "personal": "engineering", "admin": "engineering", "engineer": "engineering",
    "analyst": "offline", "observer": "view",
}


def restricted_mode(role, *modes):
    """Intersect the account ceiling and each requested access restriction."""
    if role not in ROLE_LIMITS or any(mode not in ACCESS for mode in modes):
        raise ValueError("不支持的角色或权限模式")
    return max((ROLE_LIMITS[role], *modes), key=tuple(ACCESS).index)


OFFLINE = ("teaching", "recordings", "simulation", "logic")
ACTIONS = {
    "plugin": "打开插件", "install": "安装插件", "new": "新建工程",
    "project_edit": "编辑工程", "project_save": "保存工程",
    "project_export": "导出工程", "project_import": "导入工程",
    "diagnostic_export": "导出诊断", "accounts": "管理用户", "password": "修改口令",
    "plugin_settings": "调整插件状态", "remove": "移除插件", "download": "获取插件",
}
MAX_EVENTS = 80


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    """Trusted, host-defined prompt text and execution policy for one version."""

    title: str
    purpose: str
    editor: bool = False

    def __post_init__(self):
        for value, limit in ((self.title, 64), (self.purpose, 320)):
            if (type(value) is not str or not value.strip() or not value.isprintable()
                    or len(value) > limit or "<" in value or ">" in value):
                raise ValueError("插件功能说明必须是简短的非空纯文本")
        if type(self.editor) is not bool:
            raise ValueError("editor 必须为布尔值")


CAPABILITIES = MappingProxyType({
    ("logic", "compile_graph", 1): CapabilitySpec(
        "编译控制图", "校验离散控制图，并为闭环仿真生成计算指令。"),
    ("logic", "edit_graph", 1): CapabilitySpec(
        "编辑控制图", "在 Logic 中编辑控制图副本。点击「应用到实验」后交回修改结果。", editor=True),
    ("designer", "edit_project", 1): CapabilitySpec(
        "编辑设备图", "在 Designer 中编辑设备图副本，确认后交回修改结果。", editor=True),
})


def _registered(extra):
    if extra is None:
        return CAPABILITIES
    specs = dict(CAPABILITIES)
    for key, spec in extra.items():
        if (type(key) is not tuple or len(key) != 3
                or not all(type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", s)
                           for s in key[:2])
                or type(key[2]) is not int or key[2] <= 0 or key in specs
                or type(spec) is not CapabilitySpec):
            raise ValueError("插件功能注册格式不正确或已存在")
        specs[key] = spec
    return MappingProxyType(specs)


@dataclass(frozen=True, slots=True)
class Event:
    time: str
    action: str
    target: str
    result: str


class AccessSession:
    """Monotone restrictions on future operations. Keep only a bounded in-memory log."""

    def __init__(self, mode="engineering", *, capabilities=None, session=None):
        if mode not in ACCESS:
            raise ValueError("不支持的权限模式")
        self._lock = RLock()
        self._changed = None
        self._session = session
        self._role = session.role if session is not None else "personal"
        self._expired = False
        self._disabled = set()
        self._removed = set()
        self._epochs = {}
        mode = restricted_mode(self._role, mode, session.access if session is not None else mode)
        self._capabilities = _registered(capabilities)
        self._mode = mode
        self._history = deque(maxlen=MAX_EVENTS)
        self._record("启动", ACCESS[mode], "生效")

    @property
    def session(self):
        return self._session

    @property
    def role(self):
        return self._role

    @property
    def role_title(self):
        return ROLE_TITLES[self._role]

    @property
    def active(self):
        with self._lock:
            if not self._expired and self.session is not None and self.session.store is not None:
                if not self.session.store.is_current(self.session):
                    self._expired = True
                    self._mode = "view"
                    self._record("结束会话", "用户状态", "已过期")
            return not self._expired

    @property
    def mode(self):
        with self._lock:
            return self._mode if self.active else "view"

    @property
    def capabilities(self):
        return self._capabilities

    @property
    def history(self):
        with self._lock:
            return tuple(self._history)

    def _record(self, action, target, result):
        with self._lock:
            self._history.append(Event(strftime("%H:%M:%S"), action, target, result))

    def tighten(self, mode):
        with self._lock:
            if (not self.active or mode not in ACCESS
                    or tuple(ACCESS).index(mode) < tuple(ACCESS).index(self._mode)):
                self._record("调整权限", "提高权限", "拒绝")
                raise ValueError("当前会话不能放宽权限，请关闭并重新启动。")
            if mode != self._mode:
                self._mode = mode
                self._record("收紧权限", ACCESS[mode], "生效")
        self._notify()

    def _notify(self):
        # Never enter a modal callback under the access lock.
        changed = self._changed
        if changed is not None:
            changed()

    def permits(self, action, plugin=None):
        if action not in ACTIONS or not self.active:
            return False
        if action == "password":
            return self.role != "personal"
        if action in ("install", "accounts", "remove", "download") and self.role not in ("personal", "admin"):
            return False
        if action == "plugin" and plugin is not None and not self.plugin_enabled(getattr(plugin, "id", None)):
            return False
        if self._mode == "engineering":
            return True
        if self._mode == "offline" and action == "plugin":
            from .sdk import Plugin
            return type(plugin) is Plugin and plugin.id in OFFLINE and plugin.matches_offline_package()
        return False

    @property
    def disabled_plugins(self):
        with self._lock:
            return frozenset(self._disabled)

    def plugin_enabled(self, identifier):
        with self._lock:
            return (isinstance(identifier, str) and identifier not in self._disabled
                    and identifier not in self._removed)

    def plugin_epoch(self, identifier):
        with self._lock:
            return self._epochs.get(identifier, 0)

    def disable_plugins(self, identifiers):
        """Apply the local preference before exposing any discovered metadata."""
        with self._lock:
            for identifier in identifiers:
                self._disabled.add(identifier)
                self._epochs[identifier] = self.plugin_epoch(identifier) + 1
        self._notify()

    def set_plugin_enabled(self, identifier, enabled):
        with self._lock:
            if not self.require("plugin_settings") or identifier in self._removed:
                return False
            if enabled:
                self._disabled.discard(identifier)
            else:
                self._disabled.add(identifier)
            self._epochs[identifier] = self.plugin_epoch(identifier) + 1
        self._notify()
        return True

    def mark_removed(self, identifier):
        with self._lock:
            self._removed.add(identifier)
            self._epochs[identifier] = self.plugin_epoch(identifier) + 1
        self._notify()

    def capability_event(self, key, result):
        """Record a known feature, never a path, graph, argument or exception."""
        if result not in ("授权", "取消", "允许", "拒绝", "失败"):
            raise ValueError("不支持的授权结果")
        if key in self.capabilities:
            self._record(self.capabilities[key].title, key[0], result)
        else:
            self._record("调用插件功能", "未知功能", result)

    def audit(self, action, plugin=None, *, cancelled=False):
        """Check again immediately before an action. Do not store untrusted text."""
        if action not in ACTIONS:
            raise ValueError("不支持的操作")
        allowed = self.permits(action, plugin)
        target = ACCESS[self.mode]
        if action == "plugin":
            name = getattr(plugin, "id", None)
            target = name if type(name) is str and name in (*OFFLINE, "designer", "bridge") else "其他插件"
        self._record(ACTIONS[action], target, "取消" if cancelled else "允许" if allowed else "拒绝")
        return allowed and not cancelled

    def require(self, action, plugin=None):
        """Gate a concrete action and record its decision before any side effect."""
        return self.audit(action, plugin)
