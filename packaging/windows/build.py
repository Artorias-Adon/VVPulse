"""Offline staging and smoke checks. Requires the documented build environment."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from importlib import metadata
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLUGINS = ("teaching", "simulation", "recordings", "logic")
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]


def stage_plugins(dest, work):
    """Build fresh wheels from explicit source files. No developer caches or recordings."""
    sources = []
    for name in PLUGINS:
        source = ROOT / "plugins" / name
        package = f"vvpulse_{name}"
        target = work / name
        (target / package).mkdir(parents=True)
        for file in [source / "pyproject.toml", source / "LICENSE",
                     *(source / package).glob("*.py")]:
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
            for member in archive.namelist():
                path = Path(member)
                code = path.parent == Path(package) and path.suffix == ".py"
                info = (path.parts[0] == f"{package}-{VERSION}.dist-info"
                        and path.name in {"METADATA", "WHEEL", "entry_points.txt",
                                          "top_level.txt", "LICENSE", "RECORD"})
                if not (code or info) or ".." in path.parts:
                    raise ValueError(f"Unexpected wheel member {member}")
                archive.extract(member, plugin)
        distribution, = metadata.distributions(path=[str(plugin)])
        entry, = distribution.entry_points
        if (entry.name, entry.group, entry.value) != (
            name, "vvpulse.providers", f"{package}:provider"
        ) or not (plugin / package / "__init__.py").is_file():
            raise ValueError(f"Invalid provider {package}")
    write_removal_list(dest)


def write_removal_list(dest):
    rows = []
    for name in PLUGINS:
        root = dest / name
        for file in sorted(root.rglob("*"), reverse=True):
            kind = "files" if file.is_file() else "dirifempty"
            relative = file.relative_to(root).as_posix().replace("/", "\\")
            rows.append(f'Type: {kind}; Name: "{{app}}\\user-plugins\\{relative}"; '
                        f'Components: not {name}')
    (dest.parent / "remove-components.iss").write_text("\n".join(rows) + "\n", "ascii")


def make_icon(path):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(ROOT))
    from PySide6.QtGui import QGuiApplication
    from vvpulse.brand import logo

    app = QGuiApplication([])
    if not logo(128).save(str(path), "ICO"):
        raise RuntimeError("Cannot generate VVPulse.ico")
    app.quit()


def freeze(dist, work):
    plugins = dist / "components"
    manifest = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for root in sorted(plugins.iterdir()) for p in sorted(root.rglob("*")) if p.is_file()}
    launcher = work / "launcher.py"
    launcher.write_text((HERE / "launcher.py").read_text("utf-8").replace(
        "{}  # BUILD_MANIFEST", repr(manifest)), "utf-8")
    icon = work / "VVPulse.ico"
    make_icon(icon)
    options = []
    for name in PLUGINS:
        options += ["--exclude-module", f"vvpulse_{name}"]
    # Provider code stays outside the executable. Include its shared runtime dependencies.
    for name in ("csv", "decimal", "bisect", "operator", "concurrent.futures.thread",
                 "argparse", "json", "math", "threading"):
        options += ["--hidden-import", name]
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
        "--log-level", "INFO", "--name", "VVPulse", "--icon", icon,
        "--paths", ROOT, "--distpath", dist, "--workpath", work, "--specpath", work,
        *options, launcher,
    ], cwd=ROOT, check=True)


def notices(host):
    folder = host / "licenses"
    folder.mkdir()
    shutil.copyfile(ROOT / "LICENSE", folder / "VVPulse.txt")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", folder / "Python.txt")
    versions = [f"Python {sys.version.split()[0]}", f"VVPulse {VERSION} GPL-3.0-or-later"]
    for name in ("PySide6-Essentials", "shiboken6", "PyInstaller"):
        package = metadata.distribution(name)
        versions.append(f"{name} {package.version}")
        for file in package.files or []:
            if ".dist-info/licenses/" in str(file):
                shutil.copyfile(file.locate(), folder / f"{name}-{file.name}")
    (folder / "components.txt").write_text("\n".join(versions) + "\n", "utf-8")
    shutil.copyfile(ROOT / "docs" / "installation.md", folder / "installation.md")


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
            shutil.copytree(plugins / name, staged, dirs_exist_ok=True)
            staged.rename(added)
            try:
                check(*PLUGINS[:PLUGINS.index(name) + 1])
                if name == PLUGINS[-1]:
                    subprocess.run([exe, "--check-preview"], check=True, timeout=45,
                                   env={**os.environ, "VVPULSE_BUILD_CHECK": "1"})
            finally:
                added.rename(staged)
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
