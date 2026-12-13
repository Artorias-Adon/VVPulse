"""Read local, declarative guides without importing a provider or searching cwd."""

import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from .components import COMPONENT_IDS
from .sdk import GROUP, Plugin

_PACKAGE = Path(__file__).parent
_MAX_INDEX = 256 * 1024
_MAX_MEDIA = 4 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_FILENAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}\.(png|mp4|webm)")
_RESERVED = re.compile(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\.")
_MARKUP = re.compile(r"<\s*(?:[a-zA-Z/!?][^>]*>|[^>]*$)|(?:https?|file|data|javascript)://", re.I)


@dataclass(frozen=True, slots=True)
class Block:
    kind: str
    text: str
    path: Path | None = None


@dataclass(frozen=True, slots=True)
class Topic:
    id: str
    title: str
    keywords: tuple[str, ...]
    blocks: tuple[Block, ...]


@dataclass(frozen=True, slots=True)
class Guide:
    id: str
    title: str
    summary: str
    topics: tuple[Topic, ...]
    available: bool = True


def _directory(folder: Path):
    # Check each ancestor before touching a child. Never follow a junction
    # (including one pointing at a network share) just to discover its target.
    if (not folder.is_absolute() or ".." in folder.parts
            or str(folder).startswith(("\\", "//"))):
        raise ValueError("Expected an absolute local path")
    for path in (*reversed(folder.parents), folder):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Unexpected help directory")


def _file_info(path: Path, limit: int):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Expected a regular bounded help file")
    return info


def _read(path: Path, info, *, head=None):
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Help file changed")
        data = stream.read(head or info.st_size + 1)
    if len(data) != min(head or info.st_size, info.st_size):
        raise ValueError("Help file changed")
    return data


class _DamagedHeader(ValueError):
    """A known media type is unreadable. It must never reach the decoder."""


def _header(path: Path, kind: str, data: bytes, size: int):
    if kind == "image":
        if (path.suffix != ".png" or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                or len(data) < 33):
            raise _DamagedHeader("Expected PNG")
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= 12_000_000):
            raise ValueError("Invalid image size")
    elif path.suffix == ".mp4":
        if data[4:8] != b"ftyp" or not 16 <= int.from_bytes(data[:4], "big") <= size:
            raise _DamagedHeader("Expected MP4")
    elif path.suffix != ".webm" or data[:4] != b"\x1a\x45\xdf\xa3" or b"webm" not in data:
        raise _DamagedHeader("Expected WebM")


def _media(path: Path, kind: str, *, strict=True):
    size = 0
    try:
        info = _file_info(path, _MAX_MEDIA)
        size = info.st_size
        _header(path, kind, _read(path, info, head=256), size)
    except (OSError, _DamagedHeader):
        if strict:
            raise
        # Still charge the file's size. Never soften path, link or size checks.
        return size, None
    return size, path


def validate_media(path: Path, kind: str) -> None:
    """Recheck local media immediately before the viewer opens it."""
    if (kind not in ("image", "video") or not _FILENAME.fullmatch(path.name)
            or _RESERVED.match(path.name)):
        raise ValueError("Invalid media name")
    _directory(path.parent)
    _media(path, kind)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


def _fields(item, *names):
    if type(item) is not dict or item.keys() != set(names):
        raise ValueError("Unexpected help fields")


def _text(value, limit=128, *, multiline=False):
    if (not isinstance(value, str) or not 0 < len(value) <= limit or not value.strip()
            or not (value.replace("\n", "") if multiline else value).isprintable()
            or _MARKUP.search(value)):
        raise ValueError("Expected bounded plain text")
    return value.strip()


def _items(values, bound, *, empty=False):
    if type(values) is not list or len(values) > bound or (not values and not empty):
        raise ValueError("Unexpected help list")
    return values


def read_guide(folder: Path, key: str, *, strict=True) -> Guide:
    """Require every asset for packaging. At runtime preserve usable blocks."""
    _directory(folder)
    manifest = folder / "index.json"
    data = _read(manifest, _file_info(manifest, _MAX_INDEX))
    index = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    _fields(index, "schema", "id", "title", "summary", "topics")
    if index["schema"] != "vvpulse.help/1" or index["id"] != key:
        raise ValueError("Unexpected help version or ID")
    media = {}
    total = 0
    topics = {}
    for entry in _items(index["topics"], 64):
        _fields(entry, "id", "title", "keywords", "blocks")
        identifier = _text(entry["id"])
        if not _ID.fullmatch(identifier) or identifier in topics:
            raise ValueError("Invalid or duplicate topic")
        keywords = tuple(_text(word, 64) for word in _items(entry["keywords"], 32, empty=True))
        blocks = []
        for item in _items(entry["blocks"], 64):
            if type(item) is not dict or item.get("kind") not in ("p", "step", "note", "image", "video"):
                raise ValueError("Unsupported block")
            kind = item["kind"]
            path = None
            if kind in ("image", "video"):
                _fields(item, "kind", "text", "file")
                name = _text(item["file"])
                if (name != item["file"] or not _FILENAME.fullmatch(name) or _RESERVED.match(name)
                        or (kind == "image") != name.endswith(".png")):
                    raise ValueError("Invalid media name")
                if name not in media:
                    size, media[name] = _media(folder / name, kind, strict=strict)
                    total += size
                    if total > 2 * _MAX_MEDIA:
                        raise ValueError("Too much media")
                path = media[name]
            else:
                _fields(item, "kind", "text")
            blocks.append(Block(kind, _text(item["text"], 4096, multiline=True), path))
        topics[identifier] = Topic(identifier, _text(entry["title"]), keywords, tuple(blocks))
    return Guide(key, _text(index["title"]), _text(index["summary"], 512), tuple(topics.values()))


def _plugin_folder(plugin: Plugin) -> Path:
    entry = plugin._entry
    if entry is not None:
        if entry.name != plugin.id or entry.group != GROUP or entry.dist is None:
            raise ValueError("Inconsistent metadata")
        # Do not use importlib.resources or find_spec for a third-party package.
        # Either could import code while resolving a dotted module.
        module = entry.module
        if not all(part.isidentifier() for part in module.split(".")):
            raise ValueError("Invalid module")
        package = module.partition(".")[0]
        root = Path(entry.dist.locate_file(""))
        folder = Path(entry.dist.locate_file(f"{package}/help"))
        if folder != root / package / "help":
            raise ValueError("Unexpected help location")
        return folder

    # Explicitly supplied, built-in providers in a source checkout have no
    # wheel metadata. Do not search for third-party objects or absent plugins.
    if (not getattr(sys, "frozen", False) and plugin.id in COMPONENT_IDS
            and (_PACKAGE.parent / "pyproject.toml").is_file()):
        return _PACKAGE.parent / "plugins" / plugin.id / f"vvpulse_{plugin.id}" / "help"
    raise ValueError("Missing distribution")


def load_catalog(providers=()) -> tuple[Guide, ...]:
    """Use exactly the SDK entries permitted by the host, Studio first."""
    guides = {}
    for plugin in (None, *providers):
        if plugin is None:
            key = "studio"
        elif type(plugin) is Plugin and isinstance(plugin.id, str) and _ID.fullmatch(plugin.id):
            key = plugin.id
        else:
            continue
        if key in guides or (plugin is not None and key.lower() == "studio"):
            continue
        try:
            folder = _PACKAGE / "help" if plugin is None else _plugin_folder(plugin)
            guides[key] = read_guide(folder, key, strict=False)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
            # Never display filesystem paths, malformed JSON, or exception details.
            title = "VVPulse 工作台" if plugin is None else key
            note = "此组件未附带可用的本地帮助。请检查安装包是否完整。"
            topic = Topic("unavailable", "帮助暂不可用", (), (Block("note", note),))
            guides[key] = Guide(key, title, note, (topic,), available=False)
    return tuple(guides.values())
