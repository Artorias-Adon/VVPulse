"""Build the Python plugin kit locally from an explicit set of tracked sources."""

import hashlib
from pathlib import Path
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


def build():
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
                         "LICENSES/LGPL-3.0-only.txt", "vvpulse/help/index.json",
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
        shutil.copyfile(ROOT / "docs/plugin-development.md", folder / "README.md")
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
