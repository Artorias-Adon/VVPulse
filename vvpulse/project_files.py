"""Bounded Studio documents. No Qt, plugin discovery or provider imports."""

from __future__ import annotations

import json
import math
import ntpath
import os
import re
import stat
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from .core import SCHEMA, Project, ProjectError

PACKAGE = "vvpulse.package/1"
MANIFEST = "vvpulse.manifest/1"
PROJECT_SUFFIX = ".vvp.json"
PACKAGE_SUFFIX = ".vvpack.json"
MANIFEST_SUFFIX = ".vvmanifest.json"
MAX_BYTES = 8 * 1024 * 1024
MAX_REQUIREMENTS = 64
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+!_-]{0,63}")


def local_file(path: str | Path) -> Path:
    """Reject URLs, UNC, drive-relative paths, devices and streams before I/O."""
    text = os.fspath(path)
    win = PureWindowsPath(text)
    if (not text or "\0" in text or text.startswith(("//", "\\\\"))
            or win.drive.startswith("\\") or (win.drive and not win.root)
            or any(":" in p for p in win.parts if p != win.anchor)
            or (ntpath.isreserved(win) if hasattr(ntpath, "isreserved") else win.is_reserved())):
        raise ProjectError("请选择普通本地文件")
    return Path(text)


def checked_path(path: str | Path) -> Path:
    return _checked_path(path, history=False)


def _checked_path(path: str | Path, *, history: bool) -> Path:
    result = local_file(os.path.abspath(local_file(path)))
    if os.name == "nt":
        from ctypes import windll
        if windll.kernel32.GetDriveTypeW(result.anchor) not in (2, 3, 5, 6):
            raise ProjectError("请选择本地磁盘")
        if history:
            # Only add the Win32 long-path prefix internally, after normalising
            # a local drive path. Inspect the very same spelling used for I/O.
            if not re.fullmatch(r"[a-zA-Z]:\\", result.anchor):
                raise ProjectError("请选择普通本地文件")
            for component in result.parts[1:]:
                # On Python 3.12 is_reserved() checks only the final name.
                local_file(component)
                if component.endswith((" ", ".")) or re.search(r'[\x00-\x1f<>\"|?*]', component):
                    raise ProjectError("请选择普通本地文件")
            result = Path("\\\\?\\" + str(result))
        # Do not descend into a junction, symlink or cloud placeholder.
        for part in (*reversed(result.parents), result):
            try:
                info = part.lstat()
            except FileNotFoundError:
                break
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ProjectError("请选择本地普通文件，路径不能包含重解析点")
    elif result.is_symlink():
        raise ProjectError("不支持符号链接")
    return result


def _bytes(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ProjectError("请选择本地普通文件")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ProjectError("工程文件超过 8 MiB")
    return data


def _unique(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ProjectError("工程 JSON 中存在重复字段")
    return obj


def _json(data: bytes) -> dict:
    try:
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    except ProjectError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ProjectError("请选择有效的 UTF-8 JSON 工程") from exc
    if type(obj) is not dict:
        raise ProjectError("工程顶层需要 JSON 对象")
    return obj


def _plain(value, depth=0):
    """Reject non-JSON Python objects rather than coercing or executing them."""
    if depth > 32:
        raise ProjectError("插件配置嵌套过深")
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ProjectError("配置字段名必须为字符串")
            _plain(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _plain(item, depth + 1)
    elif value is not None and type(value) not in (str, bool, int):
        if type(value) is not float or not math.isfinite(value):
            raise ProjectError("插件配置仅支持有限数值和普通 JSON 数据")


def _encode(obj) -> bytes:
    try:
        data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                + "\n").encode("utf-8")
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProjectError("工程含有无法保存的 JSON 数据") from exc
    if len(data) > MAX_BYTES:
        raise ProjectError("保存后的工程超过 8 MiB")
    return data


@dataclass(frozen=True, slots=True)
class Requirement:
    id: str
    version: str | None = None

    def __post_init__(self):
        if type(self.id) is not str or not _ID.fullmatch(self.id):
            raise ProjectError("插件 ID 应为字母或数字开头的简短标识符")
        if self.version is not None and (
                type(self.version) is not str or not _VERSION.fullmatch(self.version)):
            raise ProjectError("版本应为以数字开头的精确版本号，不支持范围或安装地址")

    def to_dict(self):
        return {"id": self.id} if self.version is None else {"id": self.id, "version": self.version}


@dataclass(frozen=True, slots=True)
class Document:
    """A v1 graph or an envelope with inert, immutable component state."""

    project: Project
    requirements: tuple[Requirement, ...] = ()
    portable: bool = False
    _payload: bytes = field(default=b"{}\n", repr=False)

    def __post_init__(self):
        if type(self.project) is not Project or type(self.portable) is not bool:
            raise ProjectError("缺少有效的工程结构")
        if (type(self.requirements) is not tuple or len(self.requirements) > MAX_REQUIREMENTS
                or any(type(row) is not Requirement for row in self.requirements)):
            raise ProjectError("最多支持 64 个插件需求")
        keys = {re.sub(r"[-_.]+", "-", r.id.lower()) for r in self.requirements}
        if len(keys) != len(self.requirements):
            raise ProjectError("插件需求 ID 重复或存在别名冲突")
        if type(self._payload) is not bytes or len(self._payload) > MAX_BYTES:
            raise ProjectError("插件配置无效")
        config = self.extensions
        if not config.keys() <= {r.id for r in self.requirements}:
            raise ProjectError("每组插件配置必须对应同 ID 的需求")
        if not self.portable and (self.requirements or config):
            raise ProjectError("普通工程不能携带插件需求或配置")
        if any(type(item) is not dict for item in config.values()):
            raise ProjectError("插件配置需要 JSON 对象")
        _plain(config)

    @property
    def extensions(self) -> dict[str, dict]:
        # Hand callers a copy so no provider or UI action can mutate saved state.
        return _json(self._payload)

    @classmethod
    def package(cls, project, requirements=(), extensions=None):
        data = {} if extensions is None else extensions
        if type(data) is not dict:
            raise ProjectError("extensions 应为插件配置映射")
        _plain(data)
        return cls(project, tuple(requirements), True, _encode(data))

    @classmethod
    def from_dict(cls, obj) -> Document:
        if type(obj) is dict and obj.get("schema") == SCHEMA:
            return cls(Project.from_dict(obj))
        if (type(obj) is not dict or obj.get("schema") != PACKAGE
                or obj.keys() - {"schema", "project", "requirements", "extensions"}):
            raise ProjectError(f"需要 {SCHEMA} 或 {PACKAGE}，不能含有未知字段")
        project = Project.from_dict(obj.get("project"))
        rows = obj.get("requirements", [])
        if type(rows) is not list or len(rows) > MAX_REQUIREMENTS:
            raise ProjectError("requirements 应为不超过 64 项的数组")
        requirements = []
        for row in rows:
            if (type(row) is not dict or "id" not in row or row.keys() - {"id", "version"}
                    or ("version" in row and row["version"] is None)):
                raise ProjectError("插件需求需要 id，可选精确 version")
            requirements.append(Requirement(**row))
        extensions = obj.get("extensions", {})
        if type(extensions) is not dict:
            raise ProjectError("extensions 应为插件配置映射")
        return cls.package(project, requirements, extensions)

    @property
    def suffix(self):
        return PACKAGE_SUFFIX if self.portable else PROJECT_SUFFIX

    def to_dict(self) -> dict:
        if not self.portable:
            return self.project.to_dict()
        return {
            "schema": PACKAGE, "project": self.project.to_dict(),
            "requirements": [r.to_dict() for r in self.requirements],
            "extensions": self.extensions,
        }

    def manifest(self) -> dict:
        """Share counts and explicit requirements, never names, paths or values."""
        return {
            "schema": MANIFEST, "project_schema": SCHEMA,
            "nodes": len(self.project.nodes), "links": len(self.project.links),
            "signals": len(self.project.signals),
            "requirements": [r.to_dict() for r in self.requirements],
            "configured": sorted(self.extensions),
        }

    def with_extension(self, requirement: Requirement, data: dict) -> Document:
        """Replace one provider's JSON without dropping or repinning other data."""
        if type(requirement) is not Requirement or type(data) is not dict:
            raise ProjectError("插件配置更新需要有效的插件需求和 JSON 对象")
        existing = next((r for r in self.requirements if r.id == requirement.id), None)
        if existing and existing.version is not None and existing.version != requirement.version:
            raise ProjectError("插件版本与工程需求不符")
        rows = self.requirements if existing else (*self.requirements, requirement)
        updated = self.package(self.project, rows, {**self.extensions, requirement.id: data})
        updated.encode()
        return updated

    def share_copy(self, *, include_extensions=False) -> Document:
        """Explicit transfer strips opaque provider data unless requested."""
        copy = replace(self, portable=True, _payload=self._payload if include_extensions else b"{}\n")
        _no_paths(copy.to_dict())
        return copy

    def encode(self) -> bytes:
        return _encode(self.to_dict())


def _no_paths(obj):
    if type(obj) is dict:
        for key, value in obj.items():
            _no_paths(key)
            _no_paths(value)
    elif type(obj) is list:
        for value in obj:
            _no_paths(value)
    elif type(obj) is str and re.search(r"(?i)(?:^|\s|[=:'\"(])(?:[a-z]:[/\\]|[/\\]|[a-z]+://)", obj):
        raise ProjectError("检测到绝对路径或网址。请先清理工程文本，或取消携带插件配置。")


@dataclass(frozen=True, slots=True)
class CheckResult:
    id: str
    version: str | None
    installed: str | None
    status: str


def plugin_versions(providers):
    """Read only versions exposed by discovered SDK entry points."""
    from .sdk import Plugin
    catalog = {}
    for plugin in providers:
        if type(plugin) is not Plugin:
            continue
        try:
            version = plugin._entry.dist.version
        except (AttributeError, OSError, ValueError):
            version = None
        catalog[plugin.id] = version if type(version) is str and _VERSION.fullmatch(version) else None
    return catalog


def check_requirements(document: Document, catalog: Mapping[str, str | None]) -> tuple[CheckResult, ...]:
    """Compare only explicitly supplied entry-point metadata. No imports."""
    results = []
    for row in document.requirements:
        installed = catalog.get(row.id)
        if row.id not in catalog:
            status = "missing"
        elif row.version is None or row.version == installed:
            status = "ok"
        else:
            status = "unknown" if not installed else "mismatch"
        results.append(CheckResult(row.id, row.version, installed, status))
    return tuple(results)


@dataclass(frozen=True, slots=True)
class FileStamp:
    path: Path
    digest: str


def open_document(path: str | Path) -> tuple[Document, FileStamp]:
    source = checked_path(path)
    data = _bytes(source)
    return Document.from_dict(_json(data)), FileStamp(source, sha256(data).hexdigest())


def load_document(path: str | Path) -> Document:
    return open_document(path)[0]


def _atomic(path: Path, data: bytes, *, before_replace=None):
    """Write privately, then publish without clobbering a competing new file."""
    with NamedTemporaryFile(dir=path.parent, suffix=".vvwriting", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if before_replace is not None:
            before_replace()
            temp.replace(path)
        elif os.name == "nt":
            temp.rename(path)  # MoveFileEx without REPLACE_EXISTING
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _destination(path, suffix):
    target = checked_path(path)
    if not target.name.lower().endswith(suffix):
        raise ProjectError(f"请选择新的 {suffix} 文件")
    return target


def write_new(path: str | Path, suffix: str, data: bytes):
    """Publish exact bytes once, requiring a local file and the expected suffix."""
    _atomic(_destination(path, suffix), data)


def save_as(document: Document, path: str | Path) -> FileStamp:
    target = _destination(path, document.suffix)
    data = document.encode()
    _atomic(target, data)
    return FileStamp(target, sha256(data).hexdigest())


def export_manifest(document: Document, path: str | Path):
    write_new(path, MANIFEST_SUFFIX, _encode(document.manifest()))


class Conflict(ProjectError):
    """Another window or process removed or modified the opened file."""


@contextmanager
def _writer(path):
    """Serialize cooperating writers, without stale sidecar files after a crash."""
    busy = "另一窗口正在保存同一工程，请稍后重试。"
    if os.name == "nt":
        # Windows open file locks can prevent renaming the destination. Hold
        # a non-inheritable named mutex instead, removed with its last handle.
        import ctypes as ct
        from ctypes import wintypes as wt
        api = ct.WinDLL("kernel32", use_last_error=True)
        create = api.CreateMutexW
        create.argtypes = (wt.LPVOID, wt.BOOL, wt.LPCWSTR)
        create.restype = wt.HANDLE
        api.ReleaseMutex.argtypes = api.CloseHandle.argtypes = (wt.HANDLE,)
        key = sha256(os.fsencode(os.path.normcase(path))).hexdigest()
        ct.set_last_error(0)
        handle = create(None, True, "Local\\VVPulse-Save-" + key)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            if ct.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                raise Conflict(busy)
            try:
                yield
            finally:
                api.ReleaseMutex(handle)
        finally:
            api.CloseHandle(handle)
    else:
        import fcntl
        with path.open("rb") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Conflict(busy) from exc
            yield  # close releases the old inode even after atomic replacement


def _unchanged(stamp: FileStamp) -> bytes:
    try:
        original = _bytes(checked_path(stamp.path))
    except (OSError, ProjectError) as exc:
        raise Conflict("原文件已移走、被替换或不可读，请另存为新文件。") from exc
    if sha256(original).hexdigest() != stamp.digest:
        raise Conflict("原文件已被外部修改。请另存为新文件，保留双方的修改。")
    return original


def save_document(document: Document, stamp: FileStamp, history) -> FileStamp:
    """Replace the exact version opened, only after a recoverable backup."""
    target = _destination(stamp.path, document.suffix)
    data = document.encode()
    previous = _unchanged(stamp)
    if data != previous:
        with _writer(target):
            previous = _unchanged(stamp)
            transaction = getattr(history, "_replacement", None)
            if transaction is None:
                history.backup(target, previous)
                _atomic(target, data, before_replace=lambda: _unchanged(stamp))
            else:
                with transaction(target, previous) as verify:
                    def ready():
                        verify()
                        _unchanged(stamp)
                    _atomic(target, data, before_replace=ready)
    return FileStamp(target, sha256(data).hexdigest())
