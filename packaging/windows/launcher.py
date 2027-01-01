"""Entry point for the frozen Studio. No current-directory plugin search."""

import os
import sys
from pathlib import Path

BUILD_MANIFEST = {}  # BUILD_MANIFEST


"""Embed in the windowed launcher. Check the private directory on each call."""
LC_FILES = {}  # LC_FILES


def lc_command():
    import hashlib
    import stat
    root = Path(sys.executable).resolve().parent / "VVPulseLC"
    if not LC_FILES or root.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("bad worker directory")
    paths = [root]
    seen = set()
    while paths:
        for f in paths.pop().iterdir():
            if f.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("redirected worker path")
            if f.is_dir():
                paths.append(f)
                continue
            name = f.relative_to(root).as_posix()
            if name not in LC_FILES or hashlib.sha256(f.read_bytes()).hexdigest() != LC_FILES[name]:
                raise ValueError("wrong worker build")
            seen.add(name)
    if seen != LC_FILES.keys() or "VVPulseLC.exe" not in seen:
        raise ValueError("incomplete worker")
    return str(root / "VVPulseLC.exe"), [str(os.getpid())]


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


def check_feature(installed, name):
    """Use only one verified component in a fresh, path-isolated frozen process."""
    if set(installed) != {name} or os.environ.get("VVPULSE_BUILD_CHECK") != "1":
        return False
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from importlib import import_module
    from tempfile import TemporaryDirectory
    from PySide6.QtWidgets import QApplication
    from vvpulse.core import Node, Project, Sample, Signal
    from vvpulse.sdk import discover

    app = QApplication([])
    plugin, = discover()
    package = f"vvpulse_{name}"
    if plugin.id != name or plugin._provider().id != name:
        return False
    for item in BUILD_MANIFEST:
        if item.startswith(package + "/") and item.endswith(".py"):
            import_module(item[:-3].replace("/", "."))
    module = import_module(package)
    project = Project("Synthetic", (Node("n", "N", 0, 0),), (), (Signal("v", "n", "V", "V"),))

    # Exercise deferred features when present. The explicit build allowlist and
    # independent installation comparison decide which modules must be present.
    def included(stem):
        return f"{package}/{stem}.py" in BUILD_MANIFEST

    if name == "teaching":
        if included("references"):
            refs = import_module(package + ".references")
            result = refs.calculate(refs.example("RC"))
            if len(result.times) != 6 or not 2.52 < result.columns[0][3] < 2.54:
                return False
            if included("lc_worker"):
                from threading import Event
                worker = import_module(package + ".lc_worker")
                try:
                    request = refs.example("LC")
                    actual = worker.calculate(request, Event())
                    if actual != refs.calculate(request) or len(actual.times) != 4:
                        return False
                    grid = refs.Request("LC", ("1.0", "1", "2"), grid=("9007199254740993", "1", "3"))
                    if worker.calculate(grid, Event()) != refs.calculate(grid):
                        return False
                except refs.InputError:
                    return False
        return len(module.bench().project.nodes) == 5
    if name == "logic":
        if included("inspection"):
            inspect = import_module(package + ".inspection").inspect_graph
            graph = dict(schema="vvpulse.logic/2", inputs=["u"], input_units={"u": "V"},
                         nodes=[dict(id="y", op="delay", args=["u"], initial=0)],
                         outputs=["y"], output_units={"y": "V"}, sample_ns=10)
            if inspect(graph).delays != {"y": "u"}:
                return False
        program = module.compile_graph(dict(schema="vvpulse.logic/1", inputs=["u"],
                                            nodes=[dict(id="y", op="add", args=["u", "u"])],
                                            outputs=["y"]))
        return program.run({"u": 3})["y"] == 6
    if name == "simulation":
        if included("analysis"):
            from threading import Event
            analysis = import_module(package + ".analysis")
            with TemporaryDirectory() as folder:
                path = Path(folder) / "trace.csv"
                path.write_text("time_s,v\n0,0\n1,1\n", "ascii")
                request = analysis.Request("S01", (analysis.Source(path, "v"),),
                                           ("1000000000", "0", "-1", "2"), "V", "test", True)
                if len(analysis.analyze(request, Event()).series[0].rows) != 2:
                    return False
        model = import_module(package + ".model")
        trace = model.simulate([model.Reading(0, 1), model.Reading(1000000000, 1)], 1)
        return 0.632 < module.runtime_at(trace).latest("model_v").value < 0.633
    if name == "designer":
        from time import monotonic, sleep
        project = Project("Synthetic", (*project.nodes, Node("b", "B", 10, 0)), (), project.signals)
        editor = import_module(package + ".preview").Editor(project=project, embedded=True)
        editor.show()
        app.processEvents()
        ok = editor.design.project == project and not editor.grab().isNull()
        if hasattr(editor, "show_checks") or included("check_preview"):
            editor.show_checks()
            checks = editor.checks
            checks.run.click()
            deadline = monotonic() + 5
            while checks.job and monotonic() < deadline:
                app.processEvents()
                sleep(0.01)
            ok = ok and checks.rows.rowCount() == 1
            if ok:
                checks.locate(checks.rows.index(0, 0))
                ok = bool(checks.lens.boxes)
                checks.back.click()
                ok = ok and not checks.lens.boxes
            checks.reject()
        editor.close()
        return ok
    if name == "recordings":
        with TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.csv"
            path.write_text("time_ns,signal,value,quality\n1,v,0,good\n2,v,3,good\n", "ascii")
            data = module.read_recording(project, path)
            if included("analysis"):
                source = import_module(package + ".recording").load_source(project, path, lambda: None)
                stats = import_module(package + ".analysis").statistics(source, lambda: None)
                if stats[0][2] != "2":
                    return False
            return data.frame(1)["v"].value == 3 and data.frame(0)["v"].value == 0
    if name == "bridge":
        capture = import_module(package + ".capture")
        if hasattr(capture, "snapshot_age"):
            if capture.snapshot_age(15, {"v": 10})["signals"]["v"]["age_ns"] != 5:
                return False
        frame = capture.Frame(b"syn", project, (Sample("v", False, 1),), False, 0, 1)
        session = capture.Session()
        session.append(frame)
        session.append(frame)
        return len(session.history) == 1 and frame.runtime().latest("v").value is False
    return False


def check_storage(installed):
    """Build check only. No external project or settings arguments are accepted."""
    from vvpulse.components import COMPONENT_IDS
    if (os.environ.get("VVPULSE_BUILD_CHECK") != "1" or sorted(installed) != sorted(COMPONENT_IDS)
            or sys.argv[1:] != ["--check-storage"] or not getattr(sys, "frozen", False)):
        return 2
    import json
    import secrets
    import tempfile
    from vvpulse.project_files import Document, Requirement, checked_path, open_document, save_as
    from vvpulse.core import Project
    from vvpulse.accounts import AccountStore
    from vvpulse.permissions import AccessSession
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtCore import QSettings, QTimer, QEvent
    from vvpulse.studio import MainWindow

    def require(condition):
        if not condition:
            raise ValueError("Storage build check failed")

    root = checked_path(os.environ["TEMP"])
    if len(str(root)) > 40 or not root.is_dir() or any(root.iterdir()):
        return 2
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    require(app.platformName() == "offscreen")
    for size, shared in ((91, False), (92, False), (93, False), (117, True), (124, False)):
        # Use short, fresh, local build folders to isolate only the backup boundary.
        d = Path(tempfile.mkdtemp(prefix="s" * (43 - len(str(root)) - 1), dir=root))
        p = d / "a.vvpack.json"
        require(len(str(p)) == 65)
        log = []
        directory = d / ("x" * (size - len(str(d / "settings.ini")) - 1 - (42 if shared else 0)))
        directory.mkdir()
        store = AccountStore(directory)
        session = store.initial()
        if shared:
            password = secrets.token_hex(18)
            store.enable(AccessSession(session=session), "synthetic", password)
            session = store.authenticate("synthetic", password)
            require(session.directory == directory / "profiles" / session.uid)
        ini = session.directory / "settings.ini"
        cfg = QSettings(str(ini), QSettings.IniFormat)
        cfg.setFallbacksEnabled(False)
        require(Path(cfg.fileName()) == ini and len(str(ini)) == size)
        win = MainWindow(settings=cfg, access=session.access, session=session)
        require(sorted(v.id for v in win.discovered_providers) == sorted(installed))
        f = win.files
        history = f.history
        old = Document.package(Project("合成𠮷", (), (), ()))
        save_as(old, p)
        require(f.open(p) and not f.dirty and f.set_requirements([Requirement("designer")]))
        changed = f.document
        require(f.dirty and not f.limited and changed != old)
        draft, = history.root.rglob("*.vvautosave")
        require(draft.read_bytes() == changed.encode())

        def respond(title, button, action, expected):
            events = []

            def choose():
                box = app.activeModalWidget()
                if isinstance(box, QMessageBox):
                    events.append((box.windowTitle(), box.text()))
                    control = box.button(button)
                    if control and box.windowTitle() == title:
                        control.click()
                    else:
                        box.reject()
                elif box:
                    box.reject()

            timer = QTimer(interval=15)
            timer.timeout.connect(choose)
            timer.start()
            try:
                result = action()
            finally:
                timer.stop()
            require(result is expected and len(events) == 1 and events[0][0] == title)
            log.append(title)
            return events[0][1]

        with p.open("rb"):
            error = respond("保存失败，原文件未替换", QMessageBox.Ok, f.save, False)
            require("WinError 5" in error)
        require(f.dirty and p.read_bytes() == old.encode() and draft.read_bytes() == changed.encode())
        require(not history.versions(p))
        respond("另存失败", QMessageBox.Ok, lambda: f.save_as(p), False)
        require(p.read_bytes() == old.encode() and f.dirty and f.path == p)
        win.show()
        app.processEvents()
        button = win.save_button
        require(button.isVisible() and button.isEnabled() and button.action is win.actions_by_id["project.save"])
        fired = []
        button.action.triggered.connect(lambda checked=False: fired.append(button.action.objectName()))
        button.click()
        require(fired == ["project.save"] and not f.dirty and not draft.exists() and p.read_bytes() == changed.encode())
        row, = history.versions(p)
        require(history.version(p, row) == old)
        respond("恢复工程", QMessageBox.No, lambda: f.restore_item(row, backup=True), False)
        require(not f.dirty and f.path == p and f.document == changed)
        respond("恢复工程", QMessageBox.Yes, lambda: f.restore_item(row, backup=True), True)
        require(f.dirty and f.path is None and f.document == old and open_document(p)[0] == changed)
        copy = d / "copy.vvpack.json"
        require(f.save_as(copy) and not f.dirty and copy.read_bytes() == old.encode())
        require(f.open(p) and f.document == changed and f.set_requirements([]) and f.dirty)
        require(f.document == old and f.save() and not f.dirty and p.read_bytes() == old.encode())
        require([history.version(p, k) for k in history.versions(p)] == [changed, old])
        require(f.set_requirements([Requirement("designer")]) and f.save_as(d / "new.vvpack.json"))
        require(p.read_bytes() == old.encode() and not f.dirty and not history.drafts())
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        cfg.sync()
        require(cfg.status() == QSettings.NoError)
        with (d / "check.json").open("x", encoding="utf8") as stream:
            json.dump(dict(size=size, shared=shared, dialogs=log, providers=sorted(installed),
                           actions=fired, settings=str(ini.relative_to(d)), platform=app.platformName()), stream)
    return 0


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
    if "teaching" in installed:
        sys._vvpulse_lc_command = lc_command
    if sys.argv[1:2] == ["--check-feature"] and len(sys.argv) == 3:
        try:
            return 0 if check_feature(installed, sys.argv[2]) else 6
        except Exception:
            return 5
    if sys.argv[1:2] == ["--check-storage"]:
        try:
            return check_storage(installed)
        except Exception:
            return 5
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
