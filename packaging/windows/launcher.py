"""Entry point for the frozen Studio. No current-directory plugin search."""

import os
import sys
from pathlib import Path

BUILD_MANIFEST = {}  # BUILD_MANIFEST


def search_paths(executable, bundled, paths, *, verified=False):
    internals = Path(bundled).resolve()
    allowed = [
        path for path in paths
        if Path(path).is_absolute() and Path(path).resolve().is_relative_to(internals)
    ]
    install = Path(executable).resolve().parent
    plugins = install / "user-plugins"
    # Reject redirected roots. Never use site.addsitedir, which runs .pth code.
    if verified and plugins.is_dir() and plugins.resolve() == plugins:
        allowed.append(str(plugins))
    return allowed


def probe(installed):
    # Only the staged build can execute this check. Hashes are generated from the
    # local wheel contents, never from the installation or working directory.
    from vvpulse.components import COMPONENT_IDS
    if sorted(installed) != sorted(COMPONENT_IDS) or os.environ.get("VVPULSE_BUILD_CHECK") != "1":
        return 2
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from importlib import import_module, metadata
    from PySide6.QtWidgets import QApplication
    from vvpulse.permissions import AccessSession, OFFLINE
    from vvpulse.studio import MainWindow

    app = QApplication([])
    entries = metadata.entry_points(group="vvpulse.providers")
    if sorted(e.name for e in entries) != sorted(COMPONENT_IDS):
        return 3
    for entry in entries:
        if entry.load().id != entry.name:
            return 3
    for path in BUILD_MANIFEST:
        if path.endswith(".py") and not path.endswith("/__init__.py"):
            import_module(path[:-3].replace("/", "."))
    window = MainWindow(import_module("vvpulse_teaching").bench())
    offline = AccessSession("offline")
    if {p.id for p in window.providers if offline.permits("plugin", p)} != set(OFFLINE):
        return 6
    editor = import_module("vvpulse_designer.preview").Editor()
    window.show()
    editor.show()
    app.processEvents()
    ok = (len(window.providers) == len(COMPONENT_IDS)
          and not editor.grab().isNull() and not window.grab().isNull())
    editor.close()
    window.close()
    return 0 if ok else 4


def launch():
    sys.dont_write_bytecode = True
    sys.path[:] = search_paths(sys.executable, sys._MEIPASS, sys.path)
    from vvpulse.components import ComponentInstaller

    installer = ComponentInstaller(Path(sys.executable).resolve().parent, BUILD_MANIFEST)
    warning = ""
    try:
        installed = installer.verified_ids()
        if installed:
            sys.path[:] = search_paths(sys.executable, sys._MEIPASS, sys.path, verified=True)
    except (OSError, RuntimeError, ValueError):
        installed = ()
        installer = None
        warning = ("离线插件文件不完整、版本不符或含有未知文件，已停用全部插件。"
                   "请关闭 Studio，备份并移出 user-plugins 目录，再用同一构建的安装程序重新安装组件。")
    if sys.argv[1:] == ["--check-preview"]:
        try:
            return probe(installed)
        except Exception:
            return 5
    if sys.argv[1:2] == ["--check-components"]:
        # Build-time smoke test: read metadata without importing providers.
        from vvpulse.sdk import discover

        ids = sorted(plugin.id for plugin in discover())
        unloaded = not any(name.startswith("vvpulse_") for name in sys.modules)
        return 0 if not warning and ids == sorted(sys.argv[2:]) and unloaded else 1

    from vvpulse.__main__ import parse_open_args
    from vvpulse.studio import run

    try:
        options = parse_open_args(sys.argv[1:])
    except ValueError:
        return 2
    return run(options.path, installer=installer, access=options.access, startup_warning=warning)


if __name__ == "__main__":
    raise SystemExit(launch())
