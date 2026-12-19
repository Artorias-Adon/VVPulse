"""Machine-local Studio preferences. Importing this module never touches Qt or disk."""

import json
from dataclasses import dataclass, field


def _flag(store, key, default):
    value = store.value(key, default)
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.lower() in ("true", "false", "0", "1"):
        return value.lower() in ("true", "1")
    return default


def _choice(store, key, *choices):
    value = store.value(key, choices[0])
    return value if isinstance(value, str) and value in choices else choices[0]


def _shortcuts(data):
    if not isinstance(data, str) or len(data) > 64 * 1024:
        return {}
    try:
        entries = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    if type(entries) is not dict or len(entries) > 512:
        return {}
    return {
        key: shortcut for key, shortcut in entries.items()
        if 0 < len(key) <= 96 and key.isascii() and isinstance(shortcut, str)
        and len(shortcut) <= 64 and shortcut.isascii() and shortcut.isprintable()
    }


def project_path(value: str) -> str:
    """Only check syntax here. The project opener performs the actual local-file checks."""
    from .project_files import local_file

    if not isinstance(value, str) or len(value) > 32767 or not value.strip():
        raise ValueError("请选择本地工程文件。")
    path = local_file(value)
    if not path.is_absolute() or path.suffix.lower() != ".json" or ".." in path.parts:
        raise ValueError("请使用本地 .vvp.json 或 .json 工程的完整路径。")
    return str(path)


@dataclass(frozen=True, slots=True)
class Preferences:
    remember_recent: bool = True
    prepare_help: bool = True
    mode: str = "home"
    project: str = ""
    animation: str = "first"
    reduce_motion: bool = False
    theme: str = "light"
    density: str = "normal"
    shortcuts: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, store):
        if store is None:
            return cls()
        remember = _flag(store, "projects/rememberRecent", True)
        mode = _choice(store, "startup/mode", "home", "last", "specific")
        project = ""
        if mode == "last" and not remember:
            mode = "home"
        elif mode == "specific":
            try:
                project = project_path(store.value("startup/project", ""))
            except ValueError:
                mode = "home"
        return cls(
            remember_recent=remember,
            prepare_help=_flag(store, "startup/prepareHelp", True),
            mode=mode, project=project,
            animation=_choice(store, "startup/animation", "first", "always", "never"),
            reduce_motion=_flag(store, "appearance/reduceMotion", False),
            theme=_choice(store, "appearance/theme", "light", "dark", "system"),
            density=_choice(store, "appearance/density", "normal", "compact"),
            shortcuts=_shortcuts(store.value("keyboard/shortcuts", "{}")),
        )

    def save(self, store):
        if store is None:
            return
        values = {
            "projects/rememberRecent": self.remember_recent,
            "startup/prepareHelp": self.prepare_help,
            "startup/mode": self.mode,
            "startup/project": self.project if self.mode == "specific" else "",
            "startup/animation": self.animation,
            "appearance/reduceMotion": self.reduce_motion,
            "appearance/theme": self.theme,
            "appearance/density": self.density,
            "keyboard/shortcuts": json.dumps(self.shortcuts, sort_keys=True),
        }
        # Leave other Studio settings (including window geometry and drafts) untouched.
        before = {key: store.value(key) for key in values if store.contains(key)}
        for key, value in values.items():
            store.setValue(key, value)
        store.sync()
        if store.status() != store.Status.NoError:
            for key in values:
                if key in before:
                    store.setValue(key, before[key])
                else:
                    store.remove(key)
            raise OSError("无法写入本机设置。请检查设置目录是否可写。")
