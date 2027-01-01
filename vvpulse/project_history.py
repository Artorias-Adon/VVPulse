"""Private local revisions and independent, per-window crash recovery."""

from __future__ import annotations

import base64
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .core import ProjectError
from .project_files import MAX_BYTES, Document, _atomic, _bytes, _checked_path, _json

KEEP_VERSIONS = 8
_BACKUP = re.compile(r"([0-9]{16,20})-([0-9a-f]{64})\.vvbackup")
_COMPACT = re.compile(r"([0-9a-v]{64})\.vvbackup")
_DRAFT = re.compile(r"[0-9a-f]{32}\.vvautosave")


@dataclass(frozen=True, slots=True)
class Revision:
    key: str
    time_ns: int
    size: int

    @property
    def label(self):
        when = time.strftime("%Y-%m-%d  %H:%M:%S", time.localtime(self.time_ns // 1_000_000_000))
        prefix = _identity(self.key)[1][:8] if _COMPACT.fullmatch(self.key) else self.key.split("-")[-1][:8]
        return f"{when}  ·  {self.size:,} 字节  ·  {prefix}"


def _scope(path: Path):
    # Keep paths out of revision names and contents.
    return sha256(os.fsencode(os.path.normcase(os.path.abspath(path)))).hexdigest()


def _storage(path: Path) -> Path:
    return _checked_path(path, history=True)


def _short(raw: bytes) -> str:
    # One case only. Neither the path hash nor the content hash is truncated.
    return base64.b32hexencode(raw).decode("ascii").rstrip("=").lower()


def _identity(key):
    legacy = _BACKUP.fullmatch(key)
    if legacy:
        return int(legacy[1]), legacy[2]
    compact = _COMPACT.fullmatch(key)
    if compact:
        # 8 timestamp bytes + 32 digest bytes exactly fill 64 base32 digits.
        raw = base64.b32hexdecode(compact[1].upper())
        return int.from_bytes(raw[:8], "big"), raw[8:].hex()
    raise ProjectError("历史版本标识无效")


def _revision_scope(path, key):
    scope = _scope(path)
    return _short(bytes.fromhex(scope)) if _COMPACT.fullmatch(key) else scope


def _marker(key):
    return key.removesuffix(".vvbackup") + ".pending"


def _backup_key(root, path, tick, digest):
    if not 0 <= tick < 1 << 64:
        raise ProjectError("历史版本序号超出范围，请另存工程")
    key = f"{tick}-{digest.hex()}.vvbackup"
    if os.name == "nt" and root is not None:
        legacy = os.path.abspath(root / _scope(path) / key)
        if len(legacy.encode("utf-16-le")) // 2 >= 260:
            return _short(tick.to_bytes(8, "big") + digest) + ".vvbackup"
    return key


def _receipt(path, key):
    # Bind retries to this exact pre-replacement file, not just its contents.
    # A later edit can legitimately restore the same bytes at the same path.
    info = _checked_path(path, history=False).lstat()
    fields = (_scope(path), key, info.st_dev, info.st_ino, info.st_ctime_ns,
              info.st_mtime_ns, info.st_size)
    return sha256(repr(fields).encode("ascii")).digest()


class ProjectHistory:
    """A directory belongs to one settings file. None keeps everything in memory."""

    def __init__(self, settings_path=None):
        self.root = None if settings_path is None else Path(str(settings_path) + ".projects")
        self._memory = {}
        self._pending = {}
        self._key = uuid4().hex + ".vvautosave"
        self._lock = None
        self._digest = None

    def _folder(self, scope, *, create=False):
        _storage(self.root)
        directory = self.root / scope
        if create:
            _storage(directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        _storage(directory)
        return directory

    def _items(self, scope, pattern):
        if self.root is None:
            for (group, name), (created, data) in self._memory.items():
                if group == scope and pattern.fullmatch(name):
                    yield Revision(name, created, len(data))
            return
        directory = self._folder(scope)
        storage = _storage(directory)
        if not storage.is_dir():
            return
        for path in storage.iterdir():
            if pattern.fullmatch(path.name):
                try:
                    file = _storage(directory / path.name)
                    info = file.lstat()
                    if file.is_file() and info.st_size <= MAX_BYTES:
                        yield Revision(path.name, info.st_mtime_ns, info.st_size)
                except (OSError, ProjectError):
                    continue

    def _read(self, scope, key):
        if self.root is None:
            if (scope, key) not in self._memory:
                raise ProjectError("历史版本已移除")
            return self._memory[scope, key][1]
        return _bytes(_storage(self._folder(scope) / key))

    def _put(self, scope, key, data, *, before_replace=None):
        if self.root is None:
            if before_replace is not None:
                before_replace()
            elif (scope, key) in self._memory:
                raise FileExistsError("历史版本已存在")
            self._memory[scope, key] = (time.time_ns(), data)
        else:
            _atomic(_storage(self._folder(scope, create=True) / key), data, before_replace=before_replace)

    def _remove(self, scope, key):
        if self.root is None:
            self._memory.pop((scope, key), None)
        else:
            _storage(self._folder(scope) / key).unlink()

    def _forget(self, folder, key, receipt):
        if receipt is None:
            return
        try:
            if self._read(folder, _marker(key)) == receipt:
                self._remove(folder, _marker(key))
        except (OSError, ProjectError):
            # Indeterminate transactions are preserved, never pruned as committed.
            pass

    def backup(self, path: Path, data: bytes):
        digest = sha256(data).digest()
        now = time.time_ns()
        pending = self._pending.get(_scope(path))
        if pending is not None:
            # Save order must survive a clock rollback. Keep the real mtime
            # for display, and advance only the ordering key for this path.
            previous = self.versions(path)
            if previous:
                latest = previous[0].key
                if self.root is not None and _identity(latest)[1] == digest.hex():
                    folder = _revision_scope(path, latest)
                    receipt = _receipt(path, latest)
                    try:
                        reuse = self._read(folder, _marker(latest)) == receipt
                    except FileNotFoundError:
                        reuse = False
                    if reuse and self._read(folder, latest) == data:
                        # A reader may still have this failed attempt open.
                        pending.append((latest, receipt, True))
                        return
                for item in previous:
                    if _identity(item.key) == (now, digest.hex()):
                        if self._read(_revision_scope(path, item.key), item.key) != data:
                            raise FileExistsError("同名历史版本已变化")
                last = _identity(previous[0].key)[0]
                now = max(now, last + 1)
        key = _backup_key(self.root, path, now, digest)
        folder = _revision_scope(path, key)
        receipt = None
        if pending is not None and self.root is not None:
            # A Windows reader can prevent removal of the receipt alone.
            # After clock rollback last+1 may then collide on every retry.
            # Skip only occupied names, without reading, deleting or replacing
            # them. Take a finite directory snapshot on collision. Publication
            # below is still exclusive if another file appears meanwhile.
            directory = self._folder(folder, create=True)
            if _storage(directory / _marker(key)).exists():
                # An increment from 19 to 20 decimal digits can move the
                # next candidate to the compact namespace. Check each key
                # against its own directory, taking at most two snapshots.
                occupied = {}
                while True:
                    if folder not in occupied:
                        directory = self._folder(folder, create=True)
                        occupied[folder] = {p.name.casefold() for p in _storage(directory).iterdir()}
                    if _marker(key) not in occupied[folder]:
                        break
                    now += 1
                    key = _backup_key(self.root, path, now, digest)
                    folder = _revision_scope(path, key)
            # Publish a bounded, no-clobber receipt before exposing the backup
            # to readers. Its contents are never interpreted as a pathname.
            receipt = _receipt(path, key)
            _atomic(_storage(self._folder(folder, create=True) / _marker(key)), receipt)
        try:
            self._put(folder, key, data)
        except BaseException:
            self._forget(folder, key, receipt)
            raise
        if pending is not None:
            pending.append((key, receipt, False))
        else:
            self._prune(path)

    @contextmanager
    def _replacement(self, path: Path, data: bytes):
        """Called under the project writer lock. Commit retention only after replace."""
        scope = _scope(path)
        if scope in self._pending:
            raise ProjectError("工程正在保存")
        pending = self._pending[scope] = []

        def verify():
            if len(pending) != 1:
                raise ProjectError("历史备份无效，原文件未替换")
            key, receipt, _ = pending[0]
            folder = _revision_scope(path, key)
            if receipt is not None and self._read(folder, _marker(key)) != receipt:
                raise ProjectError("历史备份标记已变化，原文件未替换")
            if self._read(folder, key) != data:
                raise ProjectError("历史备份已变化，原文件未替换")

        try:
            self.backup(path, data)
            yield verify
        except BaseException:
            # Never delete an existing version, a modified backup or the
            # remaining copy of the old bytes after an external conflict.
            for key, receipt, reused in pending:
                if reused:
                    continue
                try:
                    folder = _revision_scope(path, key)
                    if _bytes(_checked_path(path, history=False)) == data and self._read(folder, key) == data:
                        self._remove(folder, key)
                        self._forget(folder, key, receipt)
                except FileNotFoundError:
                    # If the source disappeared, the rescue copy still matters.
                    try:
                        self._read(folder, key)
                    except FileNotFoundError:
                        self._forget(folder, key, receipt)
                    except (OSError, ProjectError):
                        pass
                except (OSError, ProjectError):
                    pass
            raise
        finally:
            del self._pending[scope]
        key, receipt, _ = pending[0]
        self._forget(_revision_scope(path, key), key, receipt)
        try:
            self._prune(path)
        except (OSError, ProjectError):
            # The project has already been committed. Keep surplus backups.
            pass

    def _prune(self, path):
        items = self.versions(path)
        if len(items) <= KEEP_VERSIONS:
            return
        retained = 0
        for item in items:
            # Only verified, committed versions consume a retention slot.
            try:
                folder = _revision_scope(path, item.key)
                if self.root is not None:
                    try:
                        _storage(self._folder(folder) / (_marker(item.key))).lstat()
                    except FileNotFoundError:
                        pass
                    else:
                        continue
                self.version(path, item)
                retained += 1
                if retained > KEEP_VERSIONS:
                    self._remove(folder, item.key)
            except (OSError, ProjectError):
                continue

    def versions(self, path: Path):
        scope = _scope(path)
        items = list(self._items(scope, _BACKUP))
        items.extend(self._items(_short(bytes.fromhex(scope)), _COMPACT))
        return sorted(items, key=lambda v: _identity(v.key), reverse=True)

    def version(self, path: Path, item: Revision) -> Document:
        _, expected = _identity(item.key)
        data = self._read(_revision_scope(path, item.key), item.key)
        if sha256(data).hexdigest() != expected:
            raise ProjectError("历史版本内容已变化，无法恢复")
        return Document.from_dict(_json(data))

    def _acquire(self, key):
        from PySide6.QtCore import QLockFile
        lock_path = _storage(self._folder("recovery", create=True) / (key + ".lock"))
        lock = QLockFile(str(lock_path))
        lock.setStaleLockTime(0)  # Age alone never makes a live editor stale.
        return lock if lock.tryLock(0) else None

    def _verify_current(self):
        if sha256(self._read("recovery", self._key)).digest() != self._digest:
            raise ProjectError("自动保存文件已被其他程序修改，请手动另存工程")

    def checkpoint(self, document: Document):
        data = document.encode()
        if self.root is not None and self._lock is None:
            self._lock = self._acquire(self._key)
            if self._lock is None:
                raise ProjectError("无法独占本窗口的恢复文件")
        self._put("recovery", self._key, data,
                  before_replace=self._verify_current if self._digest is not None else None)
        self._digest = sha256(data).digest()

    def finish(self):
        try:
            if self._digest is not None:
                self._verify_current()
                self._remove("recovery", self._key)
        finally:
            self._digest = None
            self._key = uuid4().hex + ".vvautosave"
            if self._lock is not None:
                self._lock.unlock()
                self._lock = None

    def drafts(self):
        items = []
        for item in self._items("recovery", _DRAFT):
            if item.key != self._key:
                if self.root is not None:
                    lock = self._acquire(item.key)
                    if lock is None:
                        continue
                    lock.unlock()
                items.append(item)
        return sorted(items, key=lambda item: item.time_ns, reverse=True)

    def draft(self, item: Revision, *, discard_if=None) -> Document:
        if not _DRAFT.fullmatch(item.key) or item.key == self._key:
            raise ProjectError("无效的恢复记录")
        lock = None
        if self.root is not None:
            lock = self._acquire(item.key)
            if lock is None:
                raise ProjectError("该记录仍由其他窗口使用")
        try:
            data = self._read("recovery", item.key)
            document = Document.from_dict(_json(data))
            if discard_if is not None:
                if document != discard_if:
                    raise ProjectError("恢复草稿在确认期间发生变化，已保留原记录")
                self._remove("recovery", item.key)
            return document
        finally:
            if lock is not None:
                lock.unlock()
