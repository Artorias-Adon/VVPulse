"""Read one VVPhmi definition without extracting the archive or loading the old app."""

from __future__ import annotations

import io
import stat
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from .core import ProjectError
from .project_files import MAX_BYTES, _atomic, _bytes, _json, _plain, checked_path, local_file

MAX_ARCHIVE = 64 << 20
MAX_MEMBERS = 32
MAX_EXPANDED = 512 << 20
_INVALID = "无法读取扁平的 VVPhmi 工程包，请检查文件完整性和格式"


def _definition(data: bytes):
    # Bound metadata before ZipFile can allocate one object per member. VVPhmi
    # writes a single flat, seekable ZIP without a comment, ZIP64 or spanned disks.
    if len(data) < 22:
        raise ProjectError(_INVALID)
    tag, disk, start, local, count, size, offset, comment = struct.unpack_from("<4s4H2IH", data, len(data)-22)
    if (tag != b"PK\x05\x06" or disk or start or local != count or comment or not 0 < count <= MAX_MEMBERS
            or size > 256 * 1024 or size + offset + 22 != len(data)):
        raise ProjectError(_INVALID)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if (len(members) != count or sum(m.file_size for m in members) > MAX_EXPANDED):
                raise ProjectError("工程包成员数量或声明体积超过上限")
            names = set()
            cursor = 0
            for member in sorted(members, key=lambda m: m.header_offset):
                name = member.orig_filename
                if (not name or len(name) > 255 or not name.isprintable() or name.rstrip(". ") != name
                        or name != member.filename or "/" in name or "\\" in name or ":" in name
                        or name.casefold() in names or member.header_offset != cursor
                        or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                        or member.external_attr & 0x10 or member.flag_bits & ~0x806
                        or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ProjectError("工程包中有嵌套路径、重复项、特殊文件或不支持的压缩格式")
                local_file(name)
                names.add(name.casefold())
                # Check local header lengths and names. Never read attachment payloads.
                header = struct.unpack_from("<4s5H3I2H", data, cursor)
                _, _, flags, method, _, _, crc, packed, raw, length, extra = header
                begin = cursor + 30
                encoded = name.encode("utf-8" if flags & 0x800 else "cp437")
                if (header[0] != b"PK\x03\x04" or data[begin:begin+length] != encoded
                        or (flags, method, crc, packed, raw) != (member.flag_bits, member.compress_type,
                                                               member.CRC, member.compress_size, member.file_size)):
                    raise ProjectError(_INVALID)
                cursor = begin + length + extra + packed
            if cursor != offset:
                raise ProjectError(_INVALID)
            selected = archive.getinfo("project.json")
            if selected.file_size > MAX_BYTES or selected.compress_size > MAX_BYTES + 65536:
                raise ProjectError("包内工程定义超过 8 MiB")
            with archive.open(selected, "r") as stream:
                payload = stream.read(MAX_BYTES + 1)
            if len(payload) != selected.file_size:
                raise ProjectError(_INVALID)
            return payload, count - 1
    except ProjectError:
        raise
    except (OSError, ValueError, IndexError, KeyError, RuntimeError, EOFError, struct.error,
            zipfile.BadZipFile, zlib.error) as exc:
        raise ProjectError(_INVALID) from exc


def _read(path: Path):
    if path.name.casefold() == "project.json":
        return _bytes(path)
    if path.suffix.lower() != ".iprj" or not stat.S_ISREG(path.lstat().st_mode):
        raise ProjectError("请选择本地 project.json 或 .iprj 工程包")
    with path.open("rb") as stream:
        data = stream.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ProjectError("工程包超过 64 MiB，请单独选择原工程的 project.json")
    return data


@dataclass(frozen=True, slots=True)
class LegacySource:
    """A private, short-lived preview. Only the converted graph enters Studio."""

    data: dict = field(repr=False)
    path: Path = field(repr=False)
    digest: bytes = field(repr=False)
    skipped_members: int

    def backup(self, destination):
        target = checked_path(destination)
        if target.suffix.lower() != self.path.suffix.lower():
            raise ProjectError("备份应与原件使用相同的扩展名")
        data = _read(checked_path(self.path))
        if sha256(data).digest() != self.digest:
            raise ProjectError("预览后原文件发生变化，请重新选择")
        _atomic(target, data)


def read_legacy(path) -> LegacySource:
    path = checked_path(path)
    data = _read(path)
    payload, attachments = _definition(data) if path.suffix.lower() == ".iprj" else (data, 0)
    obj = _json(payload)
    _plain(obj)
    version = obj.get("version", 1)
    if type(version) is not int or version != 1 or "devices" not in obj or "schema" in obj:
        raise ProjectError("需要 VVPhmi 版本 1 的工程定义")
    return LegacySource(obj, path, sha256(data).digest(), attachments)
