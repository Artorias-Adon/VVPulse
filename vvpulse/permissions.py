"""Per-window operator controls. This is not a security boundary for Python code."""

from collections import deque
from dataclasses import dataclass
from time import strftime

ACCESS = {
    "engineering": "工程模式",
    "offline": "离线分析",
    "view": "只看工程",
}
OFFLINE = ("teaching", "recordings", "simulation", "logic")
ACTIONS = {"plugin": "打开插件", "install": "安装插件", "new": "新建工程"}
MAX_EVENTS = 80


@dataclass(frozen=True, slots=True)
class Event:
    time: str
    action: str
    target: str
    result: str


class AccessSession:
    """Monotone restrictions on future operations. Keep only a bounded in-memory log."""

    def __init__(self, mode="engineering"):
        if mode not in ACCESS:
            raise ValueError("不支持的权限模式")
        self._mode = mode
        self._history = deque(maxlen=MAX_EVENTS)
        self._record("启动", ACCESS[mode], "生效")

    @property
    def mode(self):
        return self._mode

    @property
    def history(self):
        return tuple(self._history)

    def _record(self, action, target, result):
        self._history.append(Event(strftime("%H:%M:%S"), action, target, result))

    def tighten(self, mode):
        if mode not in ACCESS or tuple(ACCESS).index(mode) < tuple(ACCESS).index(self.mode):
            self._record("调整权限", "提高权限", "拒绝")
            raise ValueError("当前会话不能放宽权限，请关闭并重新启动。")
        if mode != self.mode:
            self._mode = mode
            self._record("收紧权限", ACCESS[mode], "生效")

    def permits(self, action, plugin=None):
        if action not in ACTIONS:
            return False
        if self.mode == "engineering":
            return True
        if self.mode == "offline" and action == "plugin":
            from .sdk import Plugin
            return type(plugin) is Plugin and plugin.matches_offline_package()
        return False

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
