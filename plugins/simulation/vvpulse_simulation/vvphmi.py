"""Manual import of VVPhmi data logger CSV exports. No device access."""

import csv
import re
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path

from .model import MAX_ROWS

_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?")
_DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_MILLISECOND = timedelta(milliseconds=1)


class ConversionError(ValueError):
    """Only fixed messages and line numbers may be shown to the caller."""


def _volts(text: str, line: int) -> str:
    if not _DECIMAL.fullmatch(text) or not isfinite(float(text)):
        raise ConversionError(f"第 {line} 行所选电压缺失或不是有限十进制数")
    return text


def _read(source: Path, columns: tuple[int, int]) -> list[tuple[str, str, str]]:
    rows = []
    first = None
    previous_ms = -1
    with source.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if not header or header[0] != "时间":
            raise ConversionError("首列必须为 VVPhmi 数据记录的时间列")
        if columns[0] == columns[1] or not all(2 <= col <= len(header) for col in columns):
            raise ConversionError("请选择两个不同的数据列，按包含时间列在内的 1 基序号计数")
        i, j = (col - 1 for col in columns)
        if not all(header[k].endswith("（V）") for k in (i, j)):
            raise ConversionError("所选列均须明确标注伏特单位（V），不自动换算")
        for row in reader:
            line = reader.line_num
            if len(rows) >= MAX_ROWS:
                raise ConversionError(f"单次最多转换 {MAX_ROWS} 行数据")
            if len(row) != len(header):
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
    if len(rows) < 2:
        raise ConversionError("至少需要两行记录")
    return rows


def convert(source: Path, destination: Path, input_column: int, measured_column: int) -> int:
    """Validate the entire file before exclusively creating the selected output."""
    if source.suffix.lower() != ".csv" or destination.suffix.lower() != ".csv":
        raise ConversionError("输入和输出均须为 CSV 文件")
    try:
        rows = _read(source, (input_column, measured_column))
        with destination.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("time_s", "input_v", "measured_v"))
            writer.writerows(rows)
    except FileExistsError:
        raise ConversionError("输出文件已存在，请使用新的文件名") from None
    except (csv.Error, UnicodeError):
        raise ConversionError("无法解析 UTF-8 CSV") from None
    except OSError:
        raise ConversionError("读写失败，请检查文件和目录权限") from None
    return len(rows)
