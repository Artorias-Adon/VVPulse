"""Manage only the exact component contents registered by this Studio build."""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from . import __version__

COMPONENT_IDS = ("teaching", "recordings", "logic", "simulation", "designer", "bridge")
_MAX_ARCHIVE = 4 * 1024 * 1024
_MAX_CONTENT = 8 * 1024 * 1024
MAX_BUNDLE = 25 * 1024 * 1024
_ZIP_ERRORS = (BadZipFile, zlib.error, RuntimeError, EOFError, OverflowError)


@dataclass(frozen=True, slots=True)
class ComponentPackage:
    name: str
    data: bytes = field(repr=False)

    @property
    def fingerprint(self):
        return hashlib.sha256(self.data).hexdigest()


def _entry(item, key):
    return (item.orig_filename == key and not item.is_dir() and not item.flag_bits & 1
            and item.compress_type in (ZIP_STORED, ZIP_DEFLATED)
            and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
            and not item.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)
            and ":" not in key and "\\" not in key
            and not any(p in ("", ".", "..") for p in key.split("/")))


def _read(path, limit):
    from .project_files import checked_path

    info = _plain(checked_path(path), directory=False)
    if info.st_size > limit or info.st_nlink != 1:
        raise ValueError("插件包大小超限或文件存在链接。")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("插件包已变化，请重新选择。")
        data = stream.read(limit + 1)
    if len(data) != info.st_size:
        raise ValueError("插件包已变化，请重新选择。")
    return data


def _plain(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    attrs = getattr(info, "st_file_attributes", 0)
    if (not check(info.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.resolve(strict=True) != path.absolute()):
        raise ValueError("请使用普通本地文件和目录，不能使用链接或重定向路径。")
    return info


def _roots(name: str) -> tuple[str, str]:
    package = f"vvpulse_{name}"
    return package, f"{package}-{__version__}.dist-info"


class ComponentInstaller:
    def __init__(self, install_dir: Path, manifest: Mapping[str, str]):
        if not install_dir.is_absolute():
            raise ValueError("安装位置必须为绝对路径。")
        self.install_dir = install_dir
        self.target = install_dir / "user-plugins"
        self._files = {
            name: {key: digest for key, digest in manifest.items()
                   if key.partition("/")[0] in _roots(name)}
            for name in COMPONENT_IDS
        }

    def verified_ids(self) -> tuple[str, ...]:
        """Check the whole optional import root before it can enter sys.path."""
        _plain(self.install_dir, directory=True)
        return self._verified_ids(self.target)

    def _verified_ids(self, target: Path) -> tuple[str, ...]:
        try:
            _plain(target, directory=True)
        except FileNotFoundError:
            return ()
        roots = {root: name for name in COMPONENT_IDS for root in _roots(name)}
        present = set()
        with os.scandir(target) as entries:
            for count, entry in enumerate(entries, 1):
                if count > 128:
                    raise ValueError("插件目录项目过多")
                if entry.name in roots:
                    present.add(roots[entry.name])
                elif entry.name.lower().endswith(".txt"):
                    _plain(Path(entry.path), directory=False)
                else:
                    raise ValueError("插件目录中存在未知文件或组件版本")
        for name in present:
            files = self._files[name]
            dirs = {parent.as_posix() for key in files for parent in Path(key).parents
                    if parent != Path(".")}
            pending = list(_roots(name))
            seen = set()
            size = 0
            while pending:
                relative = pending.pop()
                folder = target / relative
                if relative not in dirs:
                    raise ValueError("插件不在本次构建清单中")
                _plain(folder, directory=True)
                with os.scandir(folder) as entries:
                    for entry in entries:
                        key = relative + "/" + entry.name
                        if key in dirs:
                            pending.append(key)
                            continue
                        if key not in files:
                            raise ValueError("组件含有未登记文件")
                        path = Path(entry.path)
                        info = _plain(path, directory=False)
                        size += info.st_size
                        if info.st_nlink != 1 or size > _MAX_CONTENT:
                            raise ValueError("插件文件链接或大小异常")
                        with path.open("rb") as stream:
                            data = stream.read(info.st_size + 1)
                        if len(data) != info.st_size or hashlib.sha256(data).hexdigest() != files[key]:
                            raise ValueError("组件文件校验失败")
                        seen.add(key)
            if seen != files.keys():
                raise ValueError("组件文件不完整")
        return tuple(sorted(present))

    def _decode(self, data: bytes) -> tuple[str, dict[str, bytes]]:
        if type(data) is not bytes or len(data) > _MAX_ARCHIVE:
            raise ValueError("离线插件包过大。")
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            keys = {entry.filename for entry in entries}
            if not keys or len(keys) != len(entries):
                raise ValueError("插件包为空或含有重复文件。")
            name = next((key for key, files in self._files.items() if keys == files.keys()), None)
            if name is None or {key.partition("/")[0] for key in keys} != set(_roots(name)):
                raise ValueError("插件包须完整对应本次构建中的一个组件。")
            if sum(item.file_size for item in entries) > _MAX_CONTENT:
                raise ValueError("解包后超过 8 MiB 限制。")

            # Derive all output paths from the embedded manifest, never extract ZIP paths.
            payload = {}
            for key, digest in self._files[name].items():
                item = archive.getinfo(key)
                if not _entry(item, key):
                    raise ValueError("插件包包含不支持的文件类型或路径。")
                content = archive.read(item)
                if len(content) != item.file_size or hashlib.sha256(content).hexdigest() != digest:
                    raise ValueError("文件校验失败，请选择与安装程序同一次构建的插件包。")
                payload[key] = content
            return name, payload

    def inspect_bundle(self, source: Path | bytes) -> tuple[ComponentPackage, ...]:
        """Retain verified inner packages in memory. Never extract archive paths."""
        data = _read(source, MAX_BUNDLE) if isinstance(source, Path) else source
        if type(data) is not bytes or len(data) > MAX_BUNDLE:
            raise ValueError("请选择不超过 25 MiB 的离线插件合集。")
        names = {f"VVPulse-{__version__}-{name}.vvpplugin": name for name in COMPONENT_IDS}
        packages = {}
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                items = archive.infolist()
                keys = {entry.filename for entry in items}
                if (len(keys) != len(items) or keys - {"SHA256SUMS.txt"} != names.keys()
                        or any(not _entry(entry, entry.filename) for entry in items)):
                    raise ValueError("请选择同版本官方离线合集，须包含完整的六个插件包。")
                for key, name in names.items():
                    item = archive.getinfo(key)
                    if item.file_size > _MAX_ARCHIVE:
                        raise ValueError("单个插件包超过 4 MiB 限制。")
                    raw = archive.read(item)
                    actual, _ = self._decode(raw)
                    if actual != name:
                        raise ValueError("插件包内容与文件名不一致。")
                    packages[key] = ComponentPackage(name, raw)
                if "SHA256SUMS.txt" in keys:
                    item = archive.getinfo("SHA256SUMS.txt")
                    if item.file_size > 4096:
                        raise ValueError("插件包摘要文件过大。")
                    lines = archive.read(item).decode("utf-8-sig").splitlines()
                    checks = {}
                    for line in lines:
                        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](?:offline/)?([^/]+)", line)
                        if not match or match[2] in checks:
                            raise ValueError("插件包摘要格式不正确。")
                        checks[match[2]] = match[1].lower()
                    if checks != {key: package.fingerprint for key, package in packages.items()}:
                        raise ValueError("插件包摘要与实际内容不符。")
        except _ZIP_ERRORS as exc:
            raise ValueError("无法读取离线插件合集。") from exc
        return tuple(packages.values())

    def _check_target(self, name: str) -> None:
        _plain(self.install_dir, directory=True)
        try:
            _plain(self.target, directory=True)
        except FileNotFoundError:
            return
        package, _ = _roots(name)
        for entry in self.target.iterdir():
            key = entry.name.casefold()
            if key in (package, package + ".py", package + ".egg-info") or key.startswith(package + "-"):
                raise ValueError(f"{name.title()} 已存在或未完整移除。请使用安装程序调整组件。")

    def add(self, path: Path, confirm: Callable[[str], bool]) -> str | None:
        """Verify before asking. Retain those exact bytes through the confirmation dialog."""
        if path.suffix.lower() != ".vvpplugin":
            raise ValueError("请选择 .vvpplugin 文件。")
        try:
            name, payload = self._decode(_read(path, _MAX_ARCHIVE))
        except _ZIP_ERRORS as exc:
            raise ValueError("无法读取离线插件包，请检查文件是否完整。") from exc
        self._check_target(name)
        if not confirm(name):
            return None
        self._install((name,), payload)
        return name

    def add_selected(self, packages, confirm, *, allowed):
        """No publication until the entire selection passes verification and consent."""
        packages = tuple(packages)
        if not allowed():
            return ()
        names, payload = [], {}
        for package in packages:
            if type(package) is not ComponentPackage or package.name in names:
                raise ValueError("请勿重复选择组件。")
            try:
                name, content = self._decode(package.data)
            except _ZIP_ERRORS as exc:
                raise ValueError("无法读取选中的插件包。") from exc
            if name != package.name:
                raise ValueError("组件标识不一致。")
            self._check_target(name)
            names.append(name)
            payload.update(content)
        if not names or not all(allowed() and confirm(package) is True for package in packages):
            return ()
        if not allowed():
            return ()
        self._install(names, payload)
        return tuple(names)

    def _install(self, names, payload):
        for name in names:
            self._check_target(name)
        self.verified_ids()
        with TemporaryDirectory(prefix=".vvpulse-", dir=self.install_dir) as scratch:
            stage = Path(scratch)
            for key, data in payload.items():
                file = stage / key
                file.parent.mkdir(parents=True, exist_ok=True)
                with file.open("xb") as stream:
                    stream.write(data)
            self._publish(names, stage)

    def _publish(self, names, stage: Path) -> None:
        # Publish all package directories before their entry-point metadata.
        for name in names:
            self._check_target(name)
        created = False
        published = []
        staged = {key: _plain(stage / key, directory=False) for name in names for key in self._files[name]}
        try:
            try:
                self.target.mkdir()
                created = True
            except FileExistsError:
                pass
            roots = [_roots(name) for name in names]
            for root in [package for package, _ in roots] + [info for _, info in roots]:
                _plain(self.target, directory=True)
                destination = self.target / root
                if os.path.lexists(destination):
                    raise FileExistsError("组件已存在，未覆盖现有文件。")
                source = stage / root
                identity = _plain(source, directory=True)
                source.rename(destination)
                published.append((destination, identity))
        except (OSError, ValueError):
            # Remove only files we staged. Leave unrelated or replaced entries untouched.
            for destination, identity in reversed(published):
                try:
                    _plain(self.target, directory=True)
                    if not os.path.samestat(identity, _plain(destination, directory=True)):
                        continue
                except (OSError, ValueError):
                    continue
                folders = {destination}
                for key, before in staged.items():
                    if not key.startswith(destination.name + "/"):
                        continue
                    file = self.target / key
                    try:
                        parent = file.parent
                        while parent != destination:
                            _plain(parent, directory=True)
                            folders.add(parent)
                            parent = parent.parent
                        current = _plain(file, directory=False)
                        if os.path.samestat(before, current) and before.st_mtime_ns == current.st_mtime_ns:
                            file.unlink()
                    except (OSError, ValueError):
                        continue
                for folder in sorted(folders, key=lambda path: len(path.parts), reverse=True):
                    try:
                        folder.rmdir()  # Only remove empty directories from the staged tree.
                    except OSError:
                        pass
            if created:
                try:
                    self.target.rmdir()
                except OSError:
                    pass  # Another component may have been installed concurrently.
            raise
