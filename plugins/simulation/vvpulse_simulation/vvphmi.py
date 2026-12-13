"""Manual import of VVPhmi data logger CSV exports. No device access."""

import csv
import os
import re
from concurrent.futures import CancelledError
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path
from threading import Event

from .model import MAX_ROWS

_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?")
_DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_MILLISECOND = timedelta(milliseconds=1)
MAX_BYTES = 64 * 1024 * 1024
MAX_COLUMNS = 2049
MAX_LINE = 1024 * 1024


class ConversionError(ValueError):
    """Only fixed messages and line numbers may be shown to the caller."""


@dataclass(frozen=True, slots=True)
class ColumnPreview:
    identity: tuple[int, ...]
    columns: tuple[int, ...]
    examples: tuple[tuple[str, ...], ...]


def _check(cancel: Event | None):
    if cancel is not None and cancel.is_set():
        raise CancelledError()


def _identity(stream) -> tuple[int, ...]:
    status = os.fstat(stream.fileno())
    if status.st_size > MAX_BYTES:
        raise ConversionError("数据记录文件不能超过 64 MiB")
    return status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns


def _lines(stream, cancel):
    while True:
        _check(cancel)
        line = stream.readline(MAX_LINE + 1)
        if not line:
            break
        if len(line) > MAX_LINE:
            raise ConversionError("数据记录单行过长，请减少记录列数")
        yield line


def _header(stream, cancel):
    reader = csv.reader(_lines(stream, cancel), strict=True)
    header = next(reader, [])
    if not header or header[0] != "时间":
        raise ConversionError("首列必须为 VVPhmi 数据记录的时间列")
    if len(header) > MAX_COLUMNS:
        raise ConversionError("时间列以外最多支持 2048 列")
    columns = tuple(i for i, label in enumerate(header, 1) if label.endswith("（V）"))
    if len(columns) < 2:
        raise ConversionError("至少需要两列标题明确标注（V）的数据，不会自动换算单位")
    return reader, len(header), columns


def _open(source):
    if source.suffix.lower() != ".csv" or not source.is_file():
        raise ConversionError("请选择本地 CSV 文件")
    return source.open("r", encoding="utf-8-sig", newline="")


def inspect_columns(source: Path, *, cancel: Event | None = None) -> ColumnPreview:
    """Preview absolute column positions and numeric cells, excluding source names and dates."""
    try:
        _check(cancel)
        with _open(source) as stream:
            identity = _identity(stream)
            reader, width, columns = _header(stream, cancel)
            samples = []
            for _ in range(3):
                row = next(reader, None)
                if row is None:
                    break
                if len(row) != width:
                    raise ConversionError(f"第 {reader.line_num} 行列数与表头不一致")
                values = []
                for col in columns:
                    try:
                        values.append(f"{float(_volts(row[col - 1], reader.line_num)):.8g}")
                    except ConversionError:
                        values.append("无效")
                samples.append(tuple(values))
            if len(samples) < 2:
                raise ConversionError("至少需要两行记录")
            if identity != _identity(stream):
                raise ConversionError("源文件已变化，请重新选择文件")
            return ColumnPreview(identity, columns, tuple(samples))
    except (csv.Error, UnicodeError):
        raise ConversionError("无法解析 UTF-8 CSV") from None
    except OSError:
        raise ConversionError("无法读取文件，请检查文件和目录权限") from None


def _volts(text: str, line: int) -> str:
    if not _DECIMAL.fullmatch(text) or not isfinite(float(text)):
        raise ConversionError(f"第 {line} 行所选电压缺失或不是有限十进制数")
    return text


def _read(source: Path, columns: tuple[int, int], cancel, preview) -> list[tuple[str, str, str]]:
    rows = []
    first = None
    previous_ms = -1
    with _open(source) as stream:
        identity = _identity(stream)
        if preview is not None and identity != preview.identity:
            raise ConversionError("源文件已变化，请重新选择文件并核对列号")
        reader, width, choices = _header(stream, cancel)
        if columns[0] == columns[1] or not all(type(col) is int and 2 <= col <= width for col in columns):
            raise ConversionError("请选择两个不同的数据列，按包含时间列在内的 1 基序号计数")
        i, j = (col - 1 for col in columns)
        if not all(col in choices for col in columns):
            raise ConversionError("所选列均须明确标注伏特单位（V），不自动换算")
        for row in reader:
            line = reader.line_num
            if len(rows) >= MAX_ROWS:
                raise ConversionError(f"单次最多转换 {MAX_ROWS} 行数据")
            if len(row) != width:
                raise ConversionError(f"第 {line} 行列数与表头不一致")
            try:
                if not _STAMP.fullmatch(row[0]):
                    raise ValueError
                stamp = datetime.fromisoformat(row[0])
            except ValueError:
                raise ConversionError(f"第 {line} 行记录时间无效") from None
            if first is None:
                first = stamp
            elapsed_ms = (stamp - first) // _MILLISECOND
            if elapsed_ms <= previous_ms:
                raise ConversionError(f"第 {line} 行时间重复或倒退，请检查记录精度和系统时钟")
            if elapsed_ms * 1_000_000 > 2**63 - 1:
                raise ConversionError(f"第 {line} 行相对时间超出仿真范围")
            previous_ms = elapsed_ms
            seconds, ms = divmod(elapsed_ms, 1000)
            rows.append((f"{seconds}.{ms:03d}", _volts(row[i], line), _volts(row[j], line)))
        if identity != _identity(stream):
            raise ConversionError("源文件已变化，请重新选择文件")
    if len(rows) < 2:
        raise ConversionError("至少需要两行记录")
    return rows


def convert(source: Path, destination: Path, input_column: int, measured_column: int, *,
            cancel: Event | None = None, preview: ColumnPreview | None = None) -> int:
    """Validate the entire file before exclusively creating the selected output."""
    if source.suffix.lower() != ".csv" or destination.suffix.lower() != ".csv":
        raise ConversionError("输入和输出均须为 CSV 文件")
    created = None
    complete = False
    try:
        _check(cancel)
        rows = _read(source, (input_column, measured_column), cancel, preview)
        _check(cancel)
        with destination.open("x", encoding="utf-8", newline="") as stream:
            created = os.fstat(stream.fileno())
            writer = csv.writer(stream)
            writer.writerow(("time_s", "input_v", "measured_v"))
            for row in rows:
                _check(cancel)
                writer.writerow(row)
        _check(cancel)
        complete = True
    except FileExistsError:
        raise ConversionError("输出文件已存在，请使用新的文件名") from None
    except (csv.Error, UnicodeError):
        raise ConversionError("无法解析 UTF-8 CSV") from None
    except OSError:
        raise ConversionError("读写失败，请检查文件和目录权限") from None
    finally:
        if created is not None and not complete:
            try:
                if os.path.samestat(created, destination.lstat()):
                    destination.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                raise ConversionError("未能移除未完成的输出文件，请检查所选目录") from None
    return len(rows)
