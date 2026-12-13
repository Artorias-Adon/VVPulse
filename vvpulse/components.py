"""Install one offline component matching the manifest embedded in this Studio build."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import zlib
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from . import __version__

COMPONENT_IDS = ("teaching", "recordings", "logic", "simulation", "designer", "bridge")
_MAX_ARCHIVE = 4 * 1024 * 1024
_MAX_CONTENT = 8 * 1024 * 1024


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
        try:
            _plain(self.target, directory=True)
        except FileNotFoundError:
            return ()
        roots = {root: name for name in COMPONENT_IDS for root in _roots(name)}
        present = set()
        with os.scandir(self.target) as entries:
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
                folder = self.target / relative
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

    def _verify(self, path: Path) -> tuple[str, dict[str, bytes]]:
        if path.suffix.lower() != ".vvpplugin" or _plain(path, directory=False).st_size > _MAX_ARCHIVE:
            raise ValueError("请选择不超过 4 MiB 的 .vvpplugin 文件。")
        with path.open("rb") as stream:
            data = stream.read(_MAX_ARCHIVE + 1)
        if len(data) > _MAX_ARCHIVE:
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
                if (item.orig_filename != key or item.is_dir() or item.flag_bits & 1
                        or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                        or item.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)
                        or ":" in key or "\\" in key or any(p in ("", ".", "..") for p in key.split("/"))):
                    raise ValueError("插件包包含不支持的文件类型或路径。")
                content = archive.read(item)
                if len(content) != item.file_size or hashlib.sha256(content).hexdigest() != digest:
                    raise ValueError("文件校验失败，请选择与安装程序同一次构建的插件包。")
                payload[key] = content
            return name, payload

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
        try:
            name, payload = self._verify(path)
        except (BadZipFile, zlib.error, RuntimeError, EOFError) as exc:
            raise ValueError("无法读取离线插件包，请检查文件是否完整。") from exc
        self._check_target(name)
        if not confirm(name):
            return None
        self._check_target(name)
        with TemporaryDirectory(prefix=".vvpulse-", dir=self.install_dir) as scratch:
            stage = Path(scratch)
            for key, data in payload.items():
                file = stage / key
                file.parent.mkdir(parents=True, exist_ok=True)
                with file.open("xb") as stream:
                    stream.write(data)
            self._publish(name, stage)
        return name

    def _publish(self, name: str, stage: Path) -> None:
        # Publish entry-point metadata last. Until then the new component is undiscoverable.
        self._check_target(name)
        created = False
        published = []
        staged = {key: _plain(stage / key, directory=False) for key in self._files[name]}
        try:
            try:
                self.target.mkdir()
                created = True
            except FileExistsError:
                pass
            for root in _roots(name):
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
                if not os.path.samestat(identity, _plain(destination, directory=True)):
                    continue
                for key, before in staged.items():
                    if not key.startswith(destination.name + "/"):
                        continue
                    file = self.target / key
                    try:
                        current = _plain(file, directory=False)
                        if os.path.samestat(before, current) and before.st_mtime_ns == current.st_mtime_ns:
                            file.unlink()
                    except (OSError, ValueError):
                        continue
                try:
                    destination.rmdir()
                except OSError:
                    pass
            if created:
                try:
                    self.target.rmdir()
                except OSError:
                    pass  # Another component may have been installed concurrently.
            raise
