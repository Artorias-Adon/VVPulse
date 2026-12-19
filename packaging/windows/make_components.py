"""Package the exact staged plugin bytes, without importing or executing plugins."""

import base64
import csv
import hashlib
import io
import runpy
import stat
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

BUILD = runpy.run_path(str(Path(__file__).with_name("build.py")))
STAGE = BUILD["ROOT"] / "dist" / "windows"
VERSION = BUILD["VERSION"]
MODULES = BUILD["MODULES"]
HELP_FILES = set(BUILD["HELP_FILES"])
METADATA = set(BUILD["WHEEL_INFO"])


def _check_path(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    redirected = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    regular = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if (redirected or not (stat.S_ISDIR(info.st_mode) if directory else regular)
            or path.resolve(strict=True) != path.absolute()):
        raise ValueError("Redirected or non-regular component path")


def _directory(root: Path, expected: set[str]) -> None:
    _check_path(root, directory=True)
    if {child.name for child in root.iterdir()} != expected:
        raise ValueError("Staged files differ from the release allowlist")


def _read(path: Path) -> bytes:
    _check_path(path, directory=False)
    return path.read_bytes()


def _component(root: Path, name: str) -> dict[str, bytes]:
    package = f"vvpulse_{name}"
    info = f"{package}-{VERSION}.dist-info"
    modules = {f"{module}.py" for module in MODULES[name]}
    _directory(root, {package, info})
    _directory(root / package, modules | {"help"})
    _directory(root / package / "help", HELP_FILES)
    _directory(root / info, {item.split("/")[0] for item in METADATA})
    _directory(root / info / "licenses", {"LICENSE"})
    keys = {f"{package}/{file}" for file in modules} | {f"{info}/{file}" for file in METADATA}
    keys.update(f"{package}/help/{file}" for file in HELP_FILES)
    files = {key: _read(root / key) for key in sorted(keys)}

    metadata = BytesParser().parsebytes(files[f"{info}/METADATA"])
    if (metadata.get_all("Name") != [f"vvpulse-{name}"]
            or metadata.get_all("Version") != [VERSION]
            or files[f"{info}/top_level.txt"].strip() != package.encode()
            or files[f"{info}/entry_points.txt"].decode().strip().splitlines()
            != ["[vvpulse.providers]", f"{name} = {package}:provider"]):
        raise ValueError("Unexpected component identity")

    # Never use RECORD text as a filesystem path. Compare to the fixed names above.
    record = f"{info}/RECORD"
    rows = list(csv.reader(io.StringIO(files[record].decode()), strict=True))
    expected = [[record, "", ""]]
    for key, data in files.items():
        if key != record:
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
            expected.append([key, f"sha256={digest.decode()}", str(len(data))])
    if sorted(rows) != sorted(expected):
        raise ValueError("Staged content differs from wheel RECORD")
    return files


def _archive(files: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for key, data in files.items():
            entry = ZipInfo(key)  # Fixed timestamp, no host paths or comments.
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


def _checksum(path: Path, stage: Path) -> str:
    _check_path(path, directory=False)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return f"{digest}  {path.relative_to(stage).as_posix()}\n"


def make_components(stage: Path = STAGE) -> None:
    _check_path(stage, directory=True)
    root = stage / "components"
    _directory(root, set(BUILD["PLUGINS"]))
    bundles = {}
    expected = {}
    for name in sorted(MODULES):
        files = _component(root / name, name)
        bundles[name] = _archive(files)
        if sum(map(len, files.values())) > 8 * 1024**2 or len(bundles[name]) > 4 * 1024**2:
            raise ValueError(f"Offline component exceeds installer limits: {name}")
        expected.update({key: hashlib.sha256(data).hexdigest() for key, data in files.items()})

    checksums = []
    installer = stage / "installer"
    if installer.exists() or installer.is_symlink():
        _check_path(installer, directory=True)
        exe = installer / f"VVPulse-{VERSION}-win-x64-setup.exe"
        checksums.append(_checksum(exe, stage))

    output = stage / "offline"
    sums = stage / "SHA256SUMS.txt"
    collection = stage / f"VVPulse-{VERSION}-offline-plugins.zip"
    for target in (sums, collection):
        if target.exists() or target.is_symlink():
            raise FileExistsError(target.name + " already exists")
    output.mkdir()
    actual = {}
    for name, data in bundles.items():
        path = output / f"VVPulse-{VERSION}-{name}.vvpplugin"
        with path.open("xb") as stream:
            stream.write(data)
        with ZipFile(path) as archive:
            for item in archive.infolist():
                if item.filename in actual:
                    raise ValueError("Overlapping offline components")
                actual[item.filename] = hashlib.sha256(archive.read(item)).hexdigest()
        checksums.append(_checksum(path, stage))
    if actual != expected:
        raise ValueError("Offline files differ from the staged launcher manifest")
    members = {f"VVPulse-{VERSION}-{name}.vvpplugin": data for name, data in bundles.items()}
    members["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {filename}\n" for filename, data in members.items()
    ).encode("ascii")
    with collection.open("xb") as stream:
        stream.write(_archive(members))
    checksums.append(_checksum(collection, stage))
    with sums.open("x", encoding="ascii", newline="\n") as stream:
        stream.writelines(checksums)


if __name__ == "__main__":
    make_components()
