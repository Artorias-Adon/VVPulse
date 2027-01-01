"""Read one complete recording before publishing any of its frames."""

import csv
import os
import stat
from contextlib import contextmanager
from types import MappingProxyType
from uuid import uuid4
from bisect import bisect_right
from dataclasses import dataclass
from operator import attrgetter
from pathlib import Path

from vvpulse.core import Project, Runtime, Sample
from vvpulse.project_files import MAX_BYTES, checked_path, local_file

from .seek_frame import FrameIndex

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

    def __init__(self, recording: Recording, events=None):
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
        self._events = events if events is not None else sorted((s for row in recording.samples.values() for s in row), key=self._time)
        self._end = len(self._events)

    def clear(self):
        """Retire this cursor without mutating samples shared with a worker."""
        self.values.clear()
        self._groups.clear()
        self._events = ()
        self._end = 0
        self.index = -1
        self.project = self.recording = None

    def signals_for(self, node_id):
        return self._groups.get(node_id, ())

    def latest(self, signal_id):
        return self.values.get(signal_id)

    def seek(self, index: int) -> set[str]:
        if self.recording is None or not 0 <= index < len(self.recording.times):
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

    def __init__(self, times, index=None):
        self.index = index if index is not None else FrameIndex(times)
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
        if type(position) is not int:
            raise ValueError("位置必须是整数纳秒")
        return self.index.seek(self.times[0] + position)


def _value(text: str) -> float | bool:
    text = text.strip().lower()
    if text in ("true", "false"):
        return text == "true"
    try:
        return float(text)
    except ValueError as exc:
        raise ValueError("value 应为有限数或 true / false") from exc


def _open_readonly(path):
    """Deny write/delete sharing for the entire read, including existing writers."""
    if os.name != "nt":
        raise ValueError("此平台尚无已验证的只读互斥支持，已停止读取。")
    import ctypes as ct
    import msvcrt
    from ctypes import wintypes as wt

    api = ct.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    create.restype = wt.HANDLE
    # GENERIC_READ, FILE_SHARE_READ only, OPEN_EXISTING, OPEN_REPARSE_POINT
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == wt.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        final = api.GetFinalPathNameByHandleW
        final.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
        final.restype = wt.DWORD
        name = ct.create_unicode_buffer(32768)
        length = final(handle, name, len(name), 0)
        if not 0 < length < len(name) or Path(name.value.removeprefix("\\\\?\\")) != path:
            raise ValueError("无法核实本地文件路径。")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        api.CloseHandle(wt.HANDLE(handle))
        raise
    return os.fdopen(fd, "rb")


@contextmanager
def _guard(path):
    """Validate before any I/O, then pin the regular file and verify its identity."""
    local = local_file(path)
    if ".." in local.parts or (os.name == "nt" and local.root and not local.drive):
        raise ValueError("请直接选择本地文件，路径不可包含上级目录或省略盘符。")
    name = checked_path(local)
    info = name.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("请选择本地普通文件。")
    with _open_readonly(name) as raw:
        opened = os.fstat(raw.fileno())
        if (not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened)
                or getattr(opened, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("文件已变化或不是普通文件。")
        yield name, raw
        if not os.path.samestat(opened, checked_path(name).lstat()):
            raise ValueError("读取期间路径已变化，已放弃结果。")


def load_project(path):
    # Keep the write exclusion while RC2 performs its own JSON validation.
    with _guard(path) as (name, raw):
        if os.fstat(raw.fileno()).st_size > MAX_BYTES:
            raise ValueError("工程文件超过 8 MiB")
        return Project.load(name)


def read_recording(project: Project, path: Path) -> Recording:
    return _parse(project, path)


@dataclass(frozen=True, slots=True)
class SourceRow:
    data_index: int
    csv_line: int
    sample: Sample
    raw_value_text: str
    raw_quality_text: str
    channel_index: int


@dataclass(frozen=True, slots=True)
class _Source:
    recording: Recording
    rows: tuple[SourceRow, ...]
    index: FrameIndex
    events: tuple[Sample, ...]
    qualities: frozenset[str]
    path: Path
    record_id: str
    frame_starts: tuple[int, ...]
    by_signal: MappingProxyType

    def frame_rows(self, frame):
        """Zero-based data indices belonging to a merged frame, without held rows."""
        if type(frame) is not int or not 0 <= frame < len(self.recording.times):
            raise IndexError(frame)
        return range(self.frame_starts[frame], self.frame_starts[frame + 1])

    def origin(self, frame, signal):
        """Exact source of a frame reading, including a held sample or absence."""
        if type(frame) is not int or not 0 <= frame < len(self.recording.times):
            raise IndexError(frame)
        rows = self.by_signal.get(signal, ())
        stop = bisect_right(rows, self.recording.times[frame], key=attrgetter("sample.timestamp_ns"))
        return rows[stop - 1] if stop else None

    def locate(self, time_ns):
        frame = self.index.seek(time_ns)
        if frame is None:
            return None
        return frame, self.frame_rows(frame), {
            s.id: self.origin(frame, s.id) for s in self.recording.project.signals
        }


def load_source(project, path, check):
    """Private companion for a single preview. Never reconstruct fields from floats."""
    rows = []
    recording = _parse(project, path, rows, check)
    check()
    channels = {}
    starts = []
    previous = None
    for row in rows:
        if row.data_index % 1024 == 0:
            check()
        channels.setdefault(row.sample.signal, []).append(row)
        if row.sample.timestamp_ns != previous:
            starts.append(row.data_index)
            previous = row.sample.timestamp_ns
    starts.append(len(rows))
    return _Source(recording, tuple(rows), FrameIndex(recording.times),
                   tuple(row.sample for row in rows),
                   frozenset(row.sample.quality for row in rows),
                   Path(path).absolute(), uuid4().hex, tuple(starts),
                   MappingProxyType({k: tuple(v) for k, v in channels.items()}))


def _parse(project, path, rows=None, check=None):
    known = {signal.id for signal in project.signals}
    channels: dict[str, list[Sample]] = {}
    times = []
    count = 0
    from io import TextIOWrapper
    with _guard(path) as (_, raw), TextIOWrapper(raw, newline="", encoding="utf-8-sig") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = [field.strip() for field in next(reader, [])]
            if len(header) != len(FIELDS) or set(header) != FIELDS:
                raise ValueError("请使用 time_ns,signal,value,quality 四列")
            for row in reader:
                if check:
                    check()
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
                if rows is not None:
                    rows.append(SourceRow(count, reader.line_num, channel[-1],
                                          fields["value"], fields["quality"], len(channel) - 1))
                count += 1
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    if not times:
        raise ValueError("文件中没有样本")
    return Recording(project, tuple(times), channels)
