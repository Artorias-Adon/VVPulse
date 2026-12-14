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


def check_media(app, guides):
    """Bounded offline check of the actual Qt player, including the frozen backend."""
    from time import monotonic, sleep
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QImage
    from vvpulse.help_player import VideoBox

    def report(message):
        # PyInstaller --windowed has no standard streams; its probe uses exit codes.
        if sys.stderr is not None:
            print(f"Help playback [{guide.id}] {message}", file=sys.stderr, flush=True)

    deadline = monotonic() + 25
    for guide in guides:
        media = {block.kind: block.path for topic in guide.topics for block in topic.blocks if block.path}
        if not guide.available or set(media) != {"image", "video"}:
            report(f"invalid guide or missing asset, available={guide.available}, media={sorted(media)}")
            return False
        if QImage(str(media["image"]), "PNG").isNull():
            report("PNG decode failed")
            return False
        box = VideoBox(media["video"], guide.title)
        try:
            box.show()
            box.start.click()
            if box.player is not None:
                box.player.errorOccurred.connect(
                    lambda code, detail: report(f"Qt player error: {code}, {detail}"))
            while box.screen.image.isNull():
                if box.error.text():
                    report(f"before first video frame: {box.error.text()}")
                    return False
                if monotonic() > deadline:
                    status = box.player.mediaStatus() if box.player is not None else "no player"
                    report(f"timed out waiting for the first video frame, status={status}")
                    return False
                app.processEvents()
                sleep(0.02)
            player = box.player
            box.enlarge.click()
            app.processEvents()
            if (not box.viewer or box.viewer.grab().isNull() or box.screen.window() != box.viewer
                    or box.player is not player or box.screen.image.isNull()):
                report(f"expanded player lost its window, player or frame: {box.error.text()}")
                return False
            box.viewer.reject()
            app.processEvents()
            if (box.viewer is not None or box.screen.window() != box
                    or box.player is not player or box.screen.image.isNull()):
                report(f"return to inline player failed: {box.error.text()}")
                return False
            report("PNG, first video frame, expanded view and inline return passed")
        finally:
            box.dispose()
            box.close()
            box.deleteLater()
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
    return True


def check_experiment(providers):
    """Only the explicit build probe can exercise the bundled synthetic lesson."""
    if os.environ.get("VVPULSE_BUILD_CHECK") != "1":
        return None
    from contextlib import nullcontext
    from importlib import import_module
    from tempfile import TemporaryDirectory
    from vvpulse.permissions import AccessSession
    from vvpulse.sdk import CapabilitySession

    simulation, = (item for item in providers if item.id == "simulation")
    # A fresh test-only session. No grants are shared with Studio windows.
    session = CapabilitySession(AccessSession(), providers)

    def capability(provider, feature):
        return session.request(provider, feature, 1, caller=simulation,
                               confirm=lambda key: True, editor_context=nullcontext)

    try:
        compiler = capability("logic", "compile_graph")
        if not callable(capability("logic", "edit_graph")) or not callable(capability("designer", "edit_project")):
            return None
        with TemporaryDirectory() as root:
            folder = Path(root) / "buck-control"
            import_module("vvpulse_teaching").export_control(folder)
            loop = import_module("vvpulse_simulation.loop")
            plan = loop.compile_loop(loop.load_loop(folder / "buck.loop.json"), compiler=compiler)
            result = loop.run_loop(plan)
            if (result.control_times_ns != tuple(range(0, 20_000_001, 50_000))
                    or not result.analysis.record.synthetic or result.analysis.record.origin != "synthetic_loop"
                    or abs(result.inputs["sense"][-1] - 12.0) > 0.001
                    or abs(result.outputs["duty"][-1] - 0.5104) > 0.0001):
                return None
            binding = result.workspace_binding()
            recording = folder / "replay.csv"
            binding.export(recording)
            replay = import_module("vvpulse_recordings").read_recording(binding.project, recording)
            if (len(binding.project.nodes) != 5 or len(binding.project.signals) != 6
                    or binding.sample_count != 32_403 or replay.times != result.analysis.trace.times_ns
                    or replay.frame(1) != binding.runtime_at(1).snapshot()):
                return None
            return binding.project
    finally:
        session.close()


def probe(installed):
    # Only the staged build can execute this check. Hashes are generated from the
    # local wheel contents, never from the installation or working directory.
    from vvpulse.components import COMPONENT_IDS
    if sorted(installed) != sorted(COMPONENT_IDS) or os.environ.get("VVPULSE_BUILD_CHECK") != "1":
        return 2
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
    from importlib import import_module, metadata
    from PySide6.QtWidgets import QApplication
    from vvpulse.help_ui import HelpDialog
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
    help_window = HelpDialog(window, window.providers)
    help_window.show()
    app.processEvents()
    if ({g.id for g in help_window.guides} != {"studio", *COMPONENT_IDS}
            or help_window.grab().isNull() or not check_media(app, help_window.guides)):
        return 7
    help_window.close()
    offline = AccessSession("offline")
    if {p.id for p in window.providers if offline.permits("plugin", p)} != set(OFFLINE):
        return 6
    project = check_experiment(window.providers)
    if project is None:
        return 8
    editor = import_module("vvpulse_designer.preview").Editor(project=project, embedded=True)
    window.show()
    editor.show()
    app.processEvents()
    ok = (len(window.providers) == len(COMPONENT_IDS) and editor.design.project == project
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
        from vvpulse.help_catalog import load_catalog
        from vvpulse.sdk import discover

        providers = discover()
        ids = sorted(plugin.id for plugin in providers)
        guides = load_catalog(providers)
        if ({g.id for g in guides if g.available} != {"studio", *ids}
                or any(b.path is None for g in guides for t in g.topics for b in t.blocks
                       if b.kind in ("image", "video"))):
            return 7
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
