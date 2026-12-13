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


class Cursor:
    """One mutable latest-value index over immutable recording samples."""

    def __init__(self, recording: Recording):
        self.recording = recording
        self.project = recording.project
        self.index = len(recording.times) - 1
        self.values = {key: channel[-1] for key, channel in recording.samples.items()}
        groups = {}
        for signal in self.project.signals:
            groups.setdefault(signal.node, []).append(signal)
        self._groups = {key: tuple(group) for key, group in groups.items()}
        self._time = attrgetter("timestamp_ns")
        # A sorted index of references, not a snapshot for each time step.
        self._events = sorted((s for row in recording.samples.values() for s in row), key=self._time)
        self._end = len(self._events)

    def signals_for(self, node_id):
        return self._groups.get(node_id, ())

    def latest(self, signal_id):
        return self.values.get(signal_id)

    def seek(self, index: int) -> set[str]:
        if not 0 <= index < len(self.recording.times):
            raise IndexError(index)
        if index == self.index:
            return set()
        timestamp = self.recording.times[index]
        stop = bisect_right(self._events, timestamp, key=self._time)
        start, end = sorted((self._end, stop))
        channels = self.recording.samples
        # Short seeks only touch the channels that changed in the traversed
        # interval. For large jumps binary-search each recorded channel once.
        if end - start < len(channels):
            affected = {self._events[i].signal for i in range(start, end)}
        else:
            affected = channels.keys()
        changed = set()
        for key in affected:
            channel = channels[key]
            count = bisect_right(channel, timestamp, key=self._time)
            sample = channel[count - 1] if count else None
            if self.values.get(key) is not sample:
                changed.add(key)
                if sample is None:
                    self.values.pop(key)
                else:
                    self.values[key] = sample
        self.index, self._end = index, stop
        return changed


class Timeline:
    """Map elapsed monotonic nanoseconds to sample indices without interpolation."""

    def __init__(self, times):
        self.times = times
        self.span = times[-1] - times[0]
        self.position = self.span
        self.start = self.span

    def seek(self, index):
        self.position = self.times[index] - self.times[0]

    def resume(self):
        if self.position == self.span:
            self.position = 0
        self.start = self.position

    def advance(self, elapsed_ns, speed):
        numerator, denominator = speed
        self.position = min(self.span, self.start + elapsed_ns * numerator // denominator)
        return self.frame_at(self.position)

    def frame_at(self, position):
        return max(0, bisect_right(self.times, self.times[0] + position) - 1)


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
