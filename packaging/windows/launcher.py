"""Entry point for the frozen Studio. No current-directory plugin search."""

import hashlib
import os
import sys
from pathlib import Path

BUILD_MANIFEST = {}  # BUILD_MANIFEST


def search_paths(executable, bundled, paths):
    internals = Path(bundled).resolve()
    allowed = [
        path for path in paths
        if Path(path).is_absolute() and Path(path).resolve().is_relative_to(internals)
    ]
    install = Path(executable).resolve().parent
    plugins = install / "user-plugins"
    # Reject redirected roots. Never use site.addsitedir, which runs .pth code.
    if plugins.is_dir() and plugins.resolve() == plugins:
        allowed.append(str(plugins))
    return allowed


def probe():
    # Only the staged build can execute this check. Hashes are generated from the
    # four local wheel contents, never from the installation or working directory.
    expected = BUILD_MANIFEST
    plugins = Path(sys.executable).resolve().parent / "user-plugins"
    files = {p.relative_to(plugins).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in plugins.rglob("*") if p.is_file()}
    if not expected or files != expected or os.environ.get("VVPULSE_BUILD_CHECK") != "1":
        return 2
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from importlib import import_module, metadata
    from PySide6.QtWidgets import QApplication
    from vvpulse.studio import MainWindow

    app = QApplication([])
    for entry in metadata.entry_points(group="vvpulse.providers"):
        if entry.load().id != entry.name:
            return 3
    for path in files:
        if path.endswith("/preview.py"):
            import_module(path.split("/")[0] + ".preview")
    window = MainWindow(import_module("vvpulse_teaching").bench())
    window.show()
    app.processEvents()
    ok = len(window.providers) == 4 and not window.grab().isNull()
    window.close()
    return 0 if ok else 4


def launch():
    sys.dont_write_bytecode = True
    sys.path[:] = search_paths(sys.executable, sys._MEIPASS, sys.path)
    if sys.argv[1:] == ["--check-preview"]:
        try:
            return probe()
        except Exception:
            return 5
    if sys.argv[1:2] == ["--check-components"]:
        # Build-time smoke test: read metadata without importing providers.
        from vvpulse.sdk import discover

        ids = sorted(plugin.id for plugin in discover())
        unloaded = not any(name.startswith("vvpulse_") for name in sys.modules)
        return 0 if ids == sorted(sys.argv[2:]) and unloaded else 1

    from vvpulse.components import ComponentInstaller
    from vvpulse.studio import run

    installer = ComponentInstaller(Path(sys.executable).parent, BUILD_MANIFEST) if BUILD_MANIFEST else None
    return run(sys.argv[1] if len(sys.argv) > 1 else None, installer=installer)


if __name__ == "__main__":
    raise SystemExit(launch())
