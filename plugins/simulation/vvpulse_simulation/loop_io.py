"""Bounded local JSON input and exclusive output for offline experiments."""

from __future__ import annotations

import json
import math
import ntpath
import os
from concurrent.futures import CancelledError
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

MAX_FILE_BYTES = 4 * 1024 * 1024


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise CancelledError()


def local_file(path: str | Path) -> Path:
    # Reject UNC/device names, URLs and NTFS alternate streams before stat/open.
    win = PureWindowsPath(path)
    if (str(path).startswith(("//", "\\\\")) or win.drive.startswith("\\")
            or any(":" in part for part in win.parts if part != win.anchor)
            or (ntpath.isreserved(win) if hasattr(ntpath, "isreserved") else win.is_reserved())):
        raise ValueError("请选择普通本地文件")
    return Path(path)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 对象中存在重复字段")
    return obj


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("JSON 数值必须有限")
    return value


def read_json(path: str | Path) -> dict:
    path = local_file(path)
    if not path.is_file():
        raise ValueError("请选择普通本地 JSON 文件")
    with path.open("rb") as stream:
        payload = stream.read(MAX_FILE_BYTES + 1)
    if len(payload) > MAX_FILE_BYTES:
        raise ValueError("实验文件超过 4 MiB")
    try:
        obj = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_unique,
                         parse_constant=_finite, parse_float=_finite)
    except RecursionError as exc:
        raise ValueError("JSON 嵌套过深") from exc
    except UnicodeError as exc:
        raise ValueError("请选择 UTF-8 JSON 文件") from exc
    if not isinstance(obj, dict):
        raise ValueError("JSON 顶层需要对象")
    return obj


@contextmanager
def new_file(path: str | Path, suffix: str):
    target = local_file(path)
    if not target.name.lower().endswith(suffix):
        raise ValueError(f"请选择新的 {suffix} 文件")
    created = None
    try:
        with target.open("x", encoding="utf-8", newline="") as stream:
            created = os.fstat(stream.fileno())
            yield stream
    except BaseException:
        if created is not None and target.exists() and os.path.samestat(created, target.lstat()):
            target.unlink()
        raise
