"""Private local revisions and independent, per-window crash recovery."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .core import ProjectError
from .project_files import MAX_BYTES, Document, _atomic, _bytes, _json, checked_path

KEEP_VERSIONS = 8
_BACKUP = re.compile(r"([0-9]{16,20})-([0-9a-f]{64})\.vvbackup")
_DRAFT = re.compile(r"[0-9a-f]{32}\.vvautosave")


@dataclass(frozen=True, slots=True)
class Revision:
    key: str
    time_ns: int
    size: int

    @property
    def label(self):
        when = time.strftime("%Y-%m-%d  %H:%M:%S", time.localtime(self.time_ns // 1_000_000_000))
        return f"{when}  ·  {self.size:,} 字节  ·  {self.key.split('-')[-1][:8]}"


def _scope(path: Path):
    # Keep paths out of revision names and contents.
    return sha256(os.fsencode(os.path.normcase(os.path.abspath(path)))).hexdigest()


class ProjectHistory:
    """A directory belongs to one settings file. None keeps everything in memory."""

    def __init__(self, settings_path=None):
        self.root = None if settings_path is None else Path(str(settings_path) + ".projects")
        self._memory = {}
        self._key = uuid4().hex + ".vvautosave"
        self._lock = None
        self._digest = None

    def _folder(self, scope, *, create=False):
        directory = checked_path(checked_path(self.root) / scope)
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return checked_path(directory)

    def _items(self, scope, pattern):
        if self.root is None:
            for (group, name), (created, data) in self._memory.items():
                if group == scope and pattern.fullmatch(name):
                    yield Revision(name, created, len(data))
            return
        directory = self._folder(scope)
        if not directory.is_dir():
            return
        for path in directory.iterdir():
            if pattern.fullmatch(path.name):
                try:
                    file = checked_path(path)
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
        return _bytes(checked_path(self._folder(scope) / key))

    def _put(self, scope, key, data, *, before_replace=None):
        if self.root is None:
            if before_replace is not None:
                before_replace()
            elif (scope, key) in self._memory:
                raise FileExistsError("历史版本已存在")
            self._memory[scope, key] = (time.time_ns(), data)
        else:
            _atomic(self._folder(scope, create=True) / key, data, before_replace=before_replace)

    def _remove(self, scope, key):
        if self.root is None:
            self._memory.pop((scope, key), None)
        else:
            checked_path(self._folder(scope) / key).unlink()

    def backup(self, path: Path, data: bytes):
        digest = sha256(data).hexdigest()
        self._put(_scope(path), f"{time.time_ns()}-{digest}.vvbackup", data)
        for item in self.versions(path)[KEEP_VERSIONS:]:
            # Never prune an unrecognized, changed or corrupt file.
            try:
                self.version(path, item)
                self._remove(_scope(path), item.key)
            except (OSError, ProjectError):
                continue

    def versions(self, path: Path):
        return sorted(self._items(_scope(path), _BACKUP), key=lambda v: v.key, reverse=True)

    def version(self, path: Path, item: Revision) -> Document:
        match = _BACKUP.fullmatch(item.key)
        if not match:
            raise ProjectError("历史版本标识无效")
        data = self._read(_scope(path), item.key)
        if sha256(data).hexdigest() != match[2]:
            raise ProjectError("历史版本内容已变化，无法恢复")
        return Document.from_dict(_json(data))

    def _acquire(self, key):
        from PySide6.QtCore import QLockFile
        lock_path = checked_path(self._folder("recovery", create=True) / (key + ".lock"))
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
