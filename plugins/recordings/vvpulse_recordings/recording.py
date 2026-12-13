"""Read one complete recording before publishing any of its frames."""

import csv
from bisect import bisect_right
from dataclasses import dataclass
from operator import attrgetter
from pathlib import Path

from vvpulse.core import Project, Runtime, Sample

MAX_SAMPLES = 100_000
FIELDS = {"time_ns", "signal", "value", "quality"}


@dataclass(frozen=True, slots=True)
class Recording:
    project: Project
    times: tuple[int, ...]
    samples: dict[str, list[Sample]]

    def frame(self, index: int) -> dict[str, Sample]:
        """Binary search per signal so seeking backwards cannot expose future data."""
        timestamp = self.times[index]
        result = {}
        for name, channel in self.samples.items():
            end = bisect_right(channel, timestamp, key=attrgetter("timestamp_ns"))
            if end:
                result[name] = channel[end - 1]
        return result

    def runtime_at(self, index: int) -> Runtime:
        runtime = Runtime(self.project, mode="replay")
        runtime.apply(self.frame(index).values())
        return runtime


def _value(text: str) -> float | bool:
    text = text.strip().lower()
    if text in ("true", "false"):
        return text == "true"
    try:
        return float(text)
    except ValueError as exc:
        raise ValueError("value 应为有限数或 true / false") from exc


def read_recording(project: Project, path: Path) -> Recording:
    known = {signal.id for signal in project.signals}
    channels: dict[str, list[Sample]] = {}
    times = []
    count = 0
    with path.open("r", newline="", encoding="utf-8-sig") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = [field.strip() for field in next(reader, [])]
            if len(header) != len(FIELDS) or set(header) != FIELDS:
                raise ValueError("请使用 time_ns,signal,value,quality 四列")
            for row in reader:
                if not row:
                    continue
                if len(row) != len(header):
                    raise ValueError("数据列数与表头不一致")
                if count >= MAX_SAMPLES:
                    raise ValueError(f"请截取不超过 {MAX_SAMPLES} 条样本的记录")
                fields = dict(zip(header, row, strict=True))
                signal = fields["signal"]
                if signal not in known:
                    raise ValueError(f"工程中没有信号 {signal!r}")
                timestamp = fields["time_ns"].strip()
                if not timestamp.isascii() or not timestamp.isdecimal() or len(timestamp) > 20:
                    raise ValueError("time_ns 应为不超过 20 位的非负十进制整数")
                ns = int(timestamp)
                if times and ns < times[-1]:
                    raise ValueError("采样时间不能倒退")
                if not times or times[-1] != ns:
                    times.append(ns)
                channel = channels.setdefault(signal, [])
                if channel and channel[-1].timestamp_ns == ns:
                    raise ValueError("同一时刻同一信号有重复记录")
                channel.append(Sample(signal, _value(fields["value"]), ns, fields["quality"].strip()))
                count += 1
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    if not times:
        raise ValueError("文件中没有样本")
    return Recording(project, tuple(times), channels)
