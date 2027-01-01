"""Offline staging and smoke checks. Requires the documented build environment."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from importlib import metadata
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# Release allowlist shared by the wheel staging, frozen checks and offline ZIPs.
# A stray .py or private data file in a source directory is never packaged.
MODULES = {
    "teaching": {"__init__"},
    "recordings": {"__init__", "recording", "preview"},
    "logic": {"__init__", "__main__", "compiler", "preview", "editor", "diagram"},
    "simulation": {"__init__", "__main__", "model", "preview", "identification",
                   "vvphmi", "circuit", "circuit_io", "circuit_ui", "excitation",
                   "run_config", "schematic", "schematic_model", "vvphmi_ui",
                   "waveform", "binding", "binding_ui", "loop", "loop_io",
                   "loop_workspace", "loop_ui", "loop_editor", "loop_view"},
    "designer": {"__init__", "model", "canvas", "preview"},
    "bridge": {"__init__", "client", "capture", "preview"},
}
# Admitted plugin revisions only. Compare every byte against lock.json at staging.
MODULES['teaching'].update(['buck_ref', 'lc_ref', 'lc_worker', 'reference_ui', 'references', 'step_ref'])
MODULES['recordings'].update(['analysis', 'cadence', 'compare', 'favorites', 'favorites_ui', 'jobs', 'peak_bins', 'review_ui', 'seek_frame'])
MODULES['logic'].update(['delay_trace', 'diagnostics', 'inspection', 'unit_check'])
MODULES['simulation'].update(['analysis', 'analysis_ui', 'convergence', 'error_metrics', 'time_audit'])
MODULES['designer'].update(['check_preview', 'crossings', 'design_checks', 'map_check', 'overlap', 'rename_plan'])
PLUGINS = tuple(MODULES)
HELP_FILES = ("index.json", "overview.png", "intro.mp4")
WHEEL_INFO = ("METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD", "licenses/LICENSE")
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]


def help_files(package, name):
    """Verify the index and copy only the named release assets, never the directory."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from vvpulse.help_catalog import read_guide

    root = package / "help"
    guide = read_guide(root, name)
    media = {b.path.name for t in guide.topics for b in t.blocks if b.path}
    if media != set(HELP_FILES) - {"index.json"}:
        raise ValueError(f"Help media differs from release allowlist: {name}")
    return [root / file for file in HELP_FILES]


def verify_modules(name, folder):
    """Never let staging silently discard a new runtime dependency."""
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*.py")}
    expected = {f"{stem}.py" for stem in MODULES[name]}
    if actual != expected:
        raise ValueError(f"{name}: missing {sorted(expected-actual)}, unexpected {sorted(actual-expected)}")


def verify_installed(name, staged, installed):
    """Compare an independent pip target with the frozen payload, including data."""
    package = f"vvpulse_{name}"
    verify_modules(name, staged / package)
    verify_modules(name, installed / package)
    expected = {p.relative_to(staged) for p in staged.rglob("*") if p.is_file()}
    actual = {p.relative_to(installed) for p in installed.rglob("*") if p.is_file()}
    info = Path(f"{package}-{VERSION}.dist-info")
    generated = {info / f for f in ("INSTALLER", "REQUESTED", "direct_url.json")}
    if actual - generated != expected:
        raise ValueError(f"Independent install differs from staged files for {name}")
    for path in expected - {info / "RECORD"}:
        if (installed / path).read_bytes() != (staged / path).read_bytes():
            raise ValueError(f"Independent install differs at {path}")


def stage_plugins(dest, work):
    """Build fresh wheels from explicit source files. No developer caches or recordings."""
    sources = []
    for name in PLUGINS:
        source = ROOT / "plugins" / name
        package = f"vvpulse_{name}"
        verify_modules(name, source / package)
        project = tomllib.loads((source / "pyproject.toml").read_text("utf-8"))["project"]
        if (project["name"] != f"vvpulse-{name}" or project["version"] != VERSION
                or project["dependencies"] != [f"vvpulse=={VERSION}"]
                or project["license"] != "MIT"
                or (source / "LICENSE").read_bytes() != (ROOT / "LICENSE").read_bytes()):
            raise ValueError(f"Unexpected release metadata or license for {name}")
        target = work / name
        (target / package / "help").mkdir(parents=True)
        for file in [source / "pyproject.toml", source / "LICENSE",
                     *help_files(source / package, name),
                     *(source / package / f"{stem}.py" for stem in sorted(MODULES[name]))]:
            if not file.is_file() or file.resolve() != file:
                raise ValueError("Component sources must be regular, local files")
            shutil.copyfile(file, target / file.relative_to(source))
        sources.append(target)
    wheels = work / "wheels"
    subprocess.run([
        sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check",
        "--no-cache-dir", "--no-deps", "--no-index", "--no-build-isolation",
        "--wheel-dir", wheels, *sources,
    ], check=True)
    for name in PLUGINS:
        package = f"vvpulse_{name}"
        wheel, = wheels.glob(f"{package}-{VERSION}-*.whl")
        plugin = dest / name
        with ZipFile(wheel) as archive:
            info = f"{package}-{VERSION}.dist-info"
            expected = {f"{package}/{stem}.py" for stem in MODULES[name]}
            expected.update(f"{package}/help/{file}" for file in HELP_FILES)
            expected.update(f"{info}/{file}" for file in WHEEL_INFO)
            if sorted(archive.namelist()) != sorted(expected):
                raise ValueError(f"Unexpected wheel contents for {name}")
            if archive.read(f"{info}/licenses/LICENSE") != (ROOT / "LICENSE").read_bytes():
                raise ValueError(f"Missing or changed license in {name}")
            for member in sorted(expected):
                archive.extract(member, plugin)
        distribution, = metadata.distributions(path=[str(plugin)])
        help_files(plugin / package, name)
        entry, = distribution.entry_points
        if (entry.name, entry.group, entry.value) != (
            name, "vvpulse.providers", f"{package}:provider"
        ) or not (plugin / package / "__init__.py").is_file():
            raise ValueError(f"Invalid provider {package}")
        # Build a second time without filtering the package through MODULES.
        independent = work / "independent" / name
        independent.mkdir(parents=True)
        for file in ("pyproject.toml", "LICENSE"):
            shutil.copyfile(ROOT / "plugins" / name / file, independent / file)
        original = ROOT / "plugins" / name / package
        for file in original.rglob("*"):
            if file.resolve() != file:
                raise ValueError("Redirected component source")
        shutil.copytree(original, independent / package, ignore=shutil.ignore_patterns("__pycache__"))
        installed = work / "installed" / name
        subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--disable-pip-version-check",
                        "--no-index", "--no-cache-dir", "--no-deps", "--no-build-isolation",
                        "--no-compile", "--target", installed, independent], check=True, cwd=work)
        verify_installed(name, plugin, installed)
        print(f"Independent installation matches: {name}", flush=True)
    write_removal_list(dest)


def write_removal_list(dest):
    upgrade = []
    deselected = []
    uninstall = []
    for name in PLUGINS:
        # Pin the known older wheel paths independently of future wheel layouts.
        for version in ("2.0.0.dev1", "2.0.0.dev2", "2.0.0.dev3", "2.0.0rc1"):
            previous = rf"{{app}}\user-plugins\vvpulse_{name}-{version}.dist-info"
            for file in ("METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD", r"licenses\LICENSE"):
                upgrade.append(f'Type: files; Name: "{previous}\\{file}"')
            upgrade.append(f'Type: dirifempty; Name: "{previous}\\licenses"')
            upgrade.append(f'Type: dirifempty; Name: "{previous}"')
        root = dest / name
        for file in sorted(root.rglob("*"), reverse=True):
            kind = "files" if file.is_file() else "dirifempty"
            relative = file.relative_to(root).as_posix().replace("/", "\\")
            if any(char in relative for char in '*?{}";'):
                raise ValueError("Unsafe character in component cleanup path")
            entry = f'Type: {kind}; Name: "{{app}}\\user-plugins\\{relative}"'
            deselected.append(f"{entry}; Components: not {name}")
            uninstall.append(entry)
    for filename, rows in (("upgrade-components.iss", upgrade),
                           ("remove-components.iss", deselected),
                           ("uninstall-components.iss", uninstall)):
        (dest.parent / filename).write_text("\n".join(rows) + "\n", "ascii")


def make_icon(path):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(ROOT))
    from PySide6.QtGui import QGuiApplication
    from vvpulse.brand import logo

    app = QGuiApplication([])
    if not logo(128).save(str(path), "ICO"):
        raise RuntimeError("Cannot generate VVPulse.ico")
    app.quit()


def isolate_build_metadata(internal, work):
    """Studio runs from source modules, not a pip install of the host.

    PyInstaller may collect a different installed host's metadata, including
    its local wheel URL and RECORD. Keep it outside the release tree. Studio's
    licenses are staged separately by notices(); provider metadata stays intact.
    """
    for info in internal.glob("vvpulse-*.dist-info"):
        if info.is_symlink() or not info.is_dir() or info.resolve() != info:
            raise ValueError("Unexpected host metadata path")
        info.rename(work / info.name)
    if any(internal.rglob("direct_url.json")):
        raise ValueError("Unexpected installation source in frozen runtime")


def freeze_environment():
    """Keep PyInstaller from picking up unrelated tools' runtime DLLs via PATH."""
    env = {key: value for key, value in os.environ.items() if key.upper() != "PATH"}
    windows = Path(os.environ["SystemRoot"])
    if not windows.is_absolute():
        raise ValueError("SystemRoot must be an absolute path")
    env["PATH"] = os.pathsep.join(map(str, (Path(sys.executable).parent,
                                          windows / "System32", windows)))
    return env


"""Build with the same pinned PyInstaller and CPython as the Windows host."""
def make_lc(dist, work, component, env):
    import hashlib
    from pathlib import Path
    import subprocess
    import sys
    names = ("buck_ref", "lc_ref", "step_ref", "references", "lc_worker")
    hashes = {n: hashlib.sha256((component / (n + ".py")).read_bytes()).hexdigest() for n in names}
    script = work / "lc_entry.py"
    script.write_text(Path(__file__).with_name("lc_entry.py").read_text("utf8").replace(
        "{}  # LC_INPUTS", repr(hashes)), "utf8")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
        "--log-level", "WARN", "--name", "VVPulseLC", "--distpath", work / "private",
        "--workpath", work / "helper-build", "--specpath", work,
        "--hidden-import", "decimal", "--hidden-import", "concurrent.futures",
        "--hidden-import", "dataclasses", "--hidden-import", "math", "--hidden-import", "json",
        "--hidden-import", "fractions", "--hidden-import", "typing", "--hidden-import", "__future__",
        "--exclude-module", "PySide6", script,
    ], cwd=work, env=env, check=True)
    root = work / "private" / "VVPulseLC"
    return root, {f.relative_to(root).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                  for f in sorted(root.rglob("*")) if f.is_file()}


def freeze(dist, work):
    plugins = dist / "components"
    manifest = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for root in sorted(plugins.iterdir()) for p in sorted(root.rglob("*")) if p.is_file()}
    helper, lc_files = make_lc(dist, work, plugins / "teaching" / "vvpulse_teaching", freeze_environment())
    check_runtime_files(helper / "_internal")
    launcher = work / "launcher.py"
    launcher.write_text((HERE / "launcher.py").read_text("utf-8").replace(
        "{}  # BUILD_MANIFEST", repr(manifest)).replace(
        "{}  # LC_FILES", repr(lc_files)), "utf-8")
    # Reuse the generated artwork for Inno after the scratch directory is gone.
    icon = dist / "VVPulse.ico"
    make_icon(icon)
    options = []
    for file in help_files(ROOT / "vvpulse", "studio"):
        options += ["--add-data", f"{file}{os.pathsep}vvpulse/help"]
    for name in PLUGINS:
        options += ["--exclude-module", f"vvpulse_{name}"]
    # Provider code stays outside the executable. Include its shared runtime dependencies.
    for name in ("csv", "decimal", "bisect", "operator", "concurrent.futures.thread",
                 "argparse", "json", "math", "threading", "datetime", "functools",
                 "collections.abc", "contextlib", "copy", "html", "ntpath", "types",
                 "typing", "unicodedata", "vvpulse.routing",
                 "PySide6.QtNetwork", "PySide6.QtMultimedia", "ctypes.wintypes", "uuid",
                 "time", "stat", "fractions"):
        options += ["--hidden-import", name]
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
        "--log-level", "INFO", "--name", "VVPulse", "--icon", icon,
        "--paths", ROOT, "--distpath", dist, "--workpath", work, "--specpath", work,
        *options, launcher,
    ], cwd=ROOT, env=freeze_environment(), check=True)
    helper.rename(dist / "VVPulse" / "VVPulseLC")
    internal = dist / "VVPulse" / "_internal"
    isolate_build_metadata(internal, work)
    check_runtime_files(internal)
    help_files(internal / "vvpulse", "studio")


def check_runtime_files(internal):
    """A new bundled UCRT must be reviewed before distribution."""
    for path in internal.rglob("*"):
        name = path.name.lower()
        if name == "ucrtbase.dll" or (name.startswith("api-ms-win-") and name.endswith(".dll")):
            raise ValueError(f"Review unexpected bundled Windows runtime: {name}")


def multimedia_notices(host):
    """Query the trusted Qt runtime, never load a DLL from the output directory."""
    import ctypes
    import PySide6

    internal = host / "_internal"
    if not any(internal.rglob("Qt6Multimedia.dll")):
        return []
    if not any(internal.rglob("ffmpegmediaplugin.dll")):
        raise ValueError("Qt FFmpeg media backend missing")
    root = Path(PySide6.__file__).resolve().parent
    runtime, = root.glob("avutil-*.dll")
    packaged, = internal.rglob(runtime.name)
    if runtime.read_bytes() != packaged.read_bytes():
        raise ValueError("Unexpected FFmpeg runtime")
    library = ctypes.CDLL(str(runtime))
    library.av_version_info.restype = library.avutil_license.restype = ctypes.c_char_p
    version = library.av_version_info().decode("ascii")
    license_name = library.avutil_license().decode("ascii")
    return ["Qt Multimedia: FFmpeg backend", f"FFmpeg {version} ({license_name})",
            "https://ffmpeg.org/releases/", "https://ffmpeg.org/legal.html"]


def notices(host):
    from PySide6.QtCore import qVersion

    folder = host / "licenses"
    folder.mkdir()
    for source, target, checksum in (
        (ROOT / "LICENSE", "VVPulse.txt", "6819c1840c41049d706abd0e1fa6c3b9d282ca0d773c66e5c9bb93bcb1532844"),
        (ROOT / "LICENSES" / "GPL-3.0.txt", "GPL-3.0.txt",
         "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"),
        (ROOT / "LICENSES" / "LGPL-3.0-only.txt", "LGPL-3.0-only.txt",
         "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768"),
    ):
        # Standard license copies are in the repository, independent of wheel metadata.
        normalized = source.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(normalized).hexdigest() != checksum:
            raise ValueError(f"Unexpected standard license text: {source.name}")
        (folder / target).write_bytes(normalized)
    shutil.copyfile(ROOT / "THIRD-PARTY-NOTICES.md", folder / "THIRD-PARTY-NOTICES.md")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", folder / "Python.txt")
    qt = qVersion()
    versions = [f"VVPulse {VERSION} MIT", f"Python {sys.version.split()[0]}",
                f"Qt {qt}", f"https://code.qt.io/cgit/qt/qt5.git/tree/?h=v{qt}"]
    versions.extend(multimedia_notices(host))
    pdf = list((host / "_internal").rglob("Qt6Pdf.dll"))
    if pdf:
        package = metadata.distribution("PySide6-Pdf")
        dll, = pdf
        if dll.read_bytes() != package.locate_file("PySide6/Qt6Pdf.dll").read_bytes():
            raise ValueError("Unrecognized Qt PDF runtime")
        versions.append(f"Qt PDF supplied by PySide6-Pdf {package.version}")
        versions.append("https://doc.qt.io/qt-6/qtpdf-index.html")
    for name in ("PySide6-Essentials", "PySide6-Addons", "shiboken6", "PyInstaller"):
        try:
            package = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if name == "PySide6-Addons":
                continue
            raise
        versions.append(f"{name} {package.version}")
        if name != "PyInstaller":
            versions.append(f"https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v{package.version}")
        for file in package.files or []:
            if ".dist-info/licenses/" in str(file) or (
                name == "PyInstaller" and file.name == "COPYING.txt"
            ):
                shutil.copyfile(file.locate(), folder / f"{name}-{file.name}")
    if not (folder / "PyInstaller-COPYING.txt").is_file():
        raise ValueError("Missing PyInstaller license and bootloader exception")
    versions.append("\nBundled DLL and extension inventory (paths relative to Studio)")
    for file in sorted((host / "_internal").rglob("*")):
        if file.suffix.lower() in {".dll", ".pyd"} and file.is_file():
            versions.append(file.relative_to(host).as_posix())
    (folder / "components.txt").write_text("\n".join(versions) + "\n", "utf-8")
    shutil.copyfile(ROOT / "docs" / "installation.md", folder / "installation.md")


def _move_probe(source, target):
    """Only for freshly created smoke directories after the child has exited."""
    for attempt in range(6):
        try:
            source.rename(target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 5 or target.exists():
                raise
            time.sleep(0.05 * (attempt + 1))


def smoke(host, plugins):
    """Probe standalone, all together, and after removal. Never import an external provider."""
    exe = host / "VVPulse.exe"

    def check(*names):
        # Deliberately launch from a directory containing an uninstalled provider.
        subprocess.run([exe, "--check-components", *names], cwd=plugins / "teaching",
                       check=True, timeout=45)

    check()
    added = host / "user-plugins"
    if added.exists():
        raise ValueError("Expected a fresh, standalone host")
    with tempfile.TemporaryDirectory(dir=host) as scratch:
        staged = Path(scratch) / "user-plugins"
        for name in PLUGINS:
            shutil.copytree(plugins / name, added)
            try:
                check(name)
                subprocess.run([exe, "--check-feature", name], cwd=scratch, check=True, timeout=45,
                               env={**os.environ, "VVPULSE_BUILD_CHECK": "1"})
                print(f"Standalone frozen feature passed: {name}", flush=True)
            finally:
                _move_probe(added, Path(scratch) / name)
            check()
        for name in PLUGINS:
            shutil.copytree(plugins / name, staged, dirs_exist_ok=True)
            _move_probe(staged, added)
            try:
                check(*PLUGINS[:PLUGINS.index(name) + 1])
                if name == PLUGINS[-1]:
                    subprocess.run([exe, "--check-preview"], check=True, timeout=45,
                                   env={**os.environ, "VVPULSE_BUILD_CHECK": "1"})
            finally:
                _move_probe(added, staged)
    check()


def main():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("Use 64-bit Windows Python to build VVPulse")
    dist = ROOT / "dist" / "windows"
    if dist.exists():
        raise SystemExit("dist/windows already exists. Use a clean checkout or move it first.")
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as scratch:
        work = Path(scratch)
        output = work / "staged"
        plugins = output / "components"
        host = output / "VVPulse"
        stage_plugins(plugins, work)
        freeze(output, work)
        notices(host)
        smoke(host, plugins)
        dist.parent.mkdir(exist_ok=True)
        output.rename(dist)
    print("Ready for Inno Setup: dist/windows")


if __name__ == "__main__":
    main()
