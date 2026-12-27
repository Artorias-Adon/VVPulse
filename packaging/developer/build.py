"""Build the Python plugin kit locally from an explicit set of tracked sources."""

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from vvpulse import __version__
from vvpulse.plugin_dev import scaffold


def write_guides(folder):
    # Ship a small offline set. Give repository paths for references outside it.
    guides = {"CONTRIBUTING.md", "docs/plugin-standard.md", "docs/plugin-development.md",
              "docs/plugin-task-template.md", "docs/plugin-acceptance-template.md",
              "docs/plugin-registry.md", "docs/panels.md", "docs/plugin-tasks/README.md",
              "docs/plugin-tasks/recordings.md"}
    guides.update(subprocess.check_output(
        ["git", "ls-files", "--", "docs/plugin-tasks/*.md"], cwd=ROOT, text=True,
        encoding="utf-8").splitlines())
    for path in sorted(guides):
        source = ROOT / path
        target = folder / path
        target.parent.mkdir(exist_ok=True, parents=True)

        def reference(match):
            title, link = match.groups()
            if link.startswith(("https://", "#")):
                return match.group()
            relative = (source.parent / link).resolve().relative_to(ROOT).as_posix()
            return match.group() if relative in guides else f"{title}（源码仓库 {relative}）"

        content = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", reference, source.read_text("utf-8"))
        target.write_text(content, "utf-8", newline="\n")
    guide = (folder / "docs/plugin-development.md").read_text("utf-8")
    guide = guide.replace("](../CONTRIBUTING.md)", "](CONTRIBUTING.md)")
    guide = re.sub(r"\]\((?=plugin|panels)", "](docs/", guide)
    (folder / "README.md").write_text(guide, "utf-8", newline="\n")


def build():
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise ValueError("Build the developer kit from a clean checkout")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    name = f"VVPulse-{__version__}-plugin-kit"
    dist = ROOT / "dist" / "developer"
    dist.mkdir(parents=True, exist_ok=True)
    archive = dist / f"{name}.zip"
    if archive.exists():
        raise FileExistsError(archive)
    tracked = subprocess.check_output(
        ["git", "ls-files", "--", "vvpulse/*.py"], cwd=ROOT, text=True).splitlines()
    if "vvpulse/plugin_dev.py" not in tracked:
        raise ValueError("Stage the developer module before packaging")
    with TemporaryDirectory(dir=dist) as temp:
        folder = Path(temp) / name
        source = folder / "source"
        for relative in [*tracked, "pyproject.toml", "LICENSE", "THIRD-PARTY-NOTICES.md",
                         "LICENSES/GPL-3.0.txt", "LICENSES/LGPL-3.0-only.txt", "vvpulse/help/index.json",
                         "vvpulse/help/intro.mp4", "vvpulse/help/overview.png"]:
            target = source / relative
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / relative, target)
        with TemporaryDirectory(dir=temp) as work:
            shutil.copytree(source, Path(work) / "host")
            subprocess.run([sys.executable, "-I", "-m", "pip", "wheel", "--no-index", "--no-deps",
                            "--no-cache-dir", "--no-build-isolation", "--wheel-dir", str(folder), "."],
                           cwd=Path(work) / "host", check=True)
        wheel, = folder.glob("vvpulse-*.whl")
        with ZipFile(wheel) as package:
            if not all(f in package.namelist() for f in tracked):
                raise ValueError("Host wheel is missing modules")
        scaffold("lab-meter", folder / "example")
        for item in ("start.py", "check_example.py"):
            shutil.copyfile(HERE / item, folder / item)
        write_guides(folder)
        metadata = {"host": __version__, "commit": commit, "python": platform.python_version(),
                    "platform": sys.platform, "machine": platform.machine(),
                    "build_versions": {name: version(name) for name in
                                       ("PySide6", "setuptools", "wheel", "pip")},
                    "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}
        (folder / "BUILD.json").write_text(json.dumps(metadata, indent=2) + "\n", "utf-8")
        files = sorted(p for p in folder.rglob("*") if p.is_file())
        sums = folder / "SHA256SUMS.txt"
        sums.write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(folder).as_posix()}\n"
                                for p in files), "utf-8", newline="\n")
        staged = Path(temp) / archive.name
        with ZipFile(staged, "x", compression=ZIP_DEFLATED) as bundle:
            for path in [*files, sums]:
                bundle.write(path, path.relative_to(temp).as_posix())
        staged.rename(archive)
    print(archive.name, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    build()
