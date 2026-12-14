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
OFFLINE = ("teaching", "recordings", "simulation", "logic")
ACTIONS = {"plugin": "打开插件", "install": "安装插件", "new": "新建工程"}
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

    def __init__(self, mode="engineering", *, capabilities=None):
        if mode not in ACCESS:
            raise ValueError("不支持的权限模式")
        self._lock = RLock()
        self._capabilities = _registered(capabilities)
        self._mode = mode
        self._history = deque(maxlen=MAX_EVENTS)
        self._record("启动", ACCESS[mode], "生效")

    @property
    def mode(self):
        with self._lock:
            return self._mode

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
            if mode not in ACCESS or tuple(ACCESS).index(mode) < tuple(ACCESS).index(self._mode):
                self._record("调整权限", "提高权限", "拒绝")
                raise ValueError("当前会话不能放宽权限，请关闭并重新启动。")
            if mode != self._mode:
                self._mode = mode
                self._record("收紧权限", ACCESS[mode], "生效")

    def permits(self, action, plugin=None):
        if action not in ACTIONS:
            return False
        if self.mode == "engineering":
            return True
        if self.mode == "offline" and action == "plugin":
            from .sdk import Plugin
            return type(plugin) is Plugin and plugin.id in OFFLINE and plugin.matches_offline_package()
        return False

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
