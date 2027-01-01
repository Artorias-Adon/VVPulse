"""Read one consistent project schema and bounded, read-only scalar snapshots."""

from collections.abc import Mapping
import csv
from concurrent.futures import CancelledError
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
from threading import Event
import time

from vvpulse.core import Node, Project, Runtime, Sample, Signal

from .client import LocalReader, METHODS

MAX_POINTS = 2048
MAX_MIXED = 128
MAX_RECORDS = 100_000
_QUALITIES = {"good", "bad", "stale", "uncertain"}
_UNITS = {"V", "mV", "kV", "A", "mA", "kA", "Hz", "kHz", "W", "kW", "MW", "VA", "kVA",
          "Wh", "kWh", "Ω", "°C", "℃", "K", "°", "%", "s", "ms", "µs", "ns", "rpm", "Pa"}


def _text(value, *, optional=False):
    if not isinstance(value, str) or len(value) > 256 or (not optional and not value.strip()):
        raise ValueError("工程名称或点位字段无效。")
    return value


def _permissions(reader: LocalReader):
    desc = reader.read("api.describe")
    if (not isinstance(desc, dict) or desc.get("instance") != reader.instance
            or desc.get("mode") != "read" or desc.get("read_only") is not True
            or type(desc.get("api_version")) is not int or desc["api_version"] != 1):
        raise ValueError("仅接受所选实例的只读模式，请在 VVPhmi 中核对权限和实例名。")
    methods = desc.get("methods")
    if (not isinstance(methods, list) or len(methods) > 64
            or any(not isinstance(row, dict) or row.get("mutates") is not False
                   or not isinstance(row.get("name"), str) for row in methods)
            or not METHODS.issubset({row["name"] for row in methods})):
        raise ValueError("实例能力清单不符合只读接口要求。")


def _schema(reader: LocalReader):
    project = reader.read("project.info")
    if not isinstance(project, dict) or project.get("read_only") is not True:
        raise ValueError("无法确认工程处于只读模式。")
    name = _text(project.get("name"))
    devices, count = project.get("devices"), project.get("points")
    if (not isinstance(devices, list) or not 1 <= len(devices) <= 128
            or len({_text(d) for d in devices}) != len(devices)
            or type(count) is not int or not 1 <= count <= MAX_POINTS):
        raise ValueError("工程须有 1 至 128 台不同设备、1 至 2048 个点位。")
    points = reader.read("point.list")
    if not isinstance(points, list) or len(points) != count:
        raise ValueError("工程点数与清单不一致。")
    nodes = {d: Node(f"D{i+1}", d, 110 + (i % 4) * 290, 100 + (i // 4) * 150)
             for i, d in enumerate(devices)}
    seen = set()
    signals = {}
    for i, row in enumerate(points):
        if not isinstance(row, dict) or row.get("kind") not in ("scalar", "array"):
            raise ValueError("点位类型无效。")
        device, label = _text(row.get("device")), _text(row.get("name"))
        pid = f"{device}.{label}"
        if device not in nodes or pid != row.get("pid") or pid in seen:
            raise ValueError("点号重复或设备归属不匹配。")
        seen.add(pid)
        if row["kind"] == "scalar":
            unit = _text(row.get("unit", ""), optional=True)
            signals[pid] = Signal(f"S{i+1}", nodes[device].id, label, unit)
    if not signals or (len(signals) != count and len(signals) > MAX_MIXED):
        raise ValueError("需要标量点位。含数组的工程最多可读 128 个标量点。")
    # Compare all metadata, including fields never copied into the workspace or export.
    digest = hashlib.sha256(json.dumps(
        [reader.instance, project, points], sort_keys=True, ensure_ascii=False
    ).encode()).digest()
    model = Project(f"VVPhmi 离线快照 · {name}", tuple(nodes.values()), (), tuple(signals.values()))
    return digest, model, signals, count


@dataclass(frozen=True, slots=True)
class Frame:
    revision: bytes
    project: Project
    samples: tuple[Sample, ...]
    running: bool
    online: int
    received_ns: int

    def runtime(self) -> Runtime:
        result = Runtime(self.project, mode="offline")
        result.apply(self.samples)
        return result


# B01 signed function (1ea34d53, snapshot_age.py). Keep its body byte-identical.
def snapshot_age(
    query_ns: int,
    last_sample_ns: Mapping[str, int | None],
) -> dict[str, object]:
    """计算各路最后样本相对查询时刻的年龄，并汇总已采样的年龄范围。

    参数：
        query_ns: 查询时刻，非负内置整数，单位纳秒。它必须与各路样本时标
            处于同一时基；函数不会读取系统时间或验证时基是否一致。
        last_sample_ns: 只读映射，键为信号 ID，值为该路最后样本的时刻
            （非负内置整数，单位纳秒）或 ``None``。函数只遍历映射，不修改它。

    返回：
        一个新字典，结构为::

            {
                "signals": {
                    signal_id: {
                        "age_ns": int | None,
                        "status": "sampled" | "unsampled" | "future",
                    },
                    ...
                },
                "summary": {
                    "min_age_ns": int | None,
                    "max_age_ns": int | None,
                },
            }

        ``sampled`` 表示样本存在且 sample_ns <= query_ns，年龄为精确的
        ``query_ns - sample_ns``（含零）。``unsampled`` 仅对应输入值为
        ``None``。``future`` 对应 sample_ns > query_ns，年龄为 ``None``；
        未来项不会被截成零。未出现在映射中的信号不会被补出。

        ``summary`` 只统计 ``sampled`` 项的年龄最小值和最大值；没有
        ``sampled`` 项时两端均为 ``None``。本函数没有陈旧阈值，既不判断
        年龄是否过大，也不接收、推断或改写质量；``sampled`` 不代表读数
        质量正常。函数不计算采样周期、频率或丢样，不插值、不外推。

    异常：
        ValueError: ``query_ns`` 或样本时标不是所需的非负内置整数
            （``bool``、浮点数等被拒绝），信号 ID 不是非空字符串，
            ``last_sample_ns`` 不是映射，或映射中出现重复 ID 时抛出。
            非法输入不产生部分结果，且不修改输入。

    单位与复杂度：
        所有时间均为整数纳秒，全程不转换为浮点数，保留任意精度整数差值。
        时间为 O(S)、返回空间为 O(S)，其中 S 为输入信号数。
    """
    if type(query_ns) is not int or query_ns < 0:
        raise ValueError("query_ns 必须是非负内置整数纳秒，且不能是 bool")
    if not isinstance(last_sample_ns, Mapping):
        raise ValueError("last_sample_ns 必须是只读映射")

    signals: dict[str, dict[str, object]] = {}
    min_age_ns: int | None = None
    max_age_ns: int | None = None

    for signal_id, sample_ns in last_sample_ns.items():
        if not isinstance(signal_id, str) or not signal_id.strip():
            raise ValueError("每个信号 ID 必须是非空字符串")
        if signal_id in signals:
            raise ValueError("映射中含有重复的信号 ID")
        if sample_ns is None:
            signals[signal_id] = {"age_ns": None, "status": "unsampled"}
            continue
        if type(sample_ns) is not int or sample_ns < 0:
            raise ValueError(
                "每个最后样本时标必须是 None 或非负内置整数纳秒，且不能是 bool"
            )
        if sample_ns > query_ns:
            signals[signal_id] = {"age_ns": None, "status": "future"}
            continue

        age_ns = query_ns - sample_ns
        signals[signal_id] = {"age_ns": age_ns, "status": "sampled"}
        if min_age_ns is None or age_ns < min_age_ns:
            min_age_ns = age_ns
        if max_age_ns is None or age_ns > max_age_ns:
            max_age_ns = age_ns

    return {
        "signals": signals,
        "summary": {"min_age_ns": min_age_ns, "max_age_ns": max_age_ns},
    }


def _timestamp_ns(stamp) -> int:
    if type(stamp) not in (int, Decimal, float):
        raise ValueError("缓存时间戳无效。")
    # JSON fractions arrive as Decimal. Direct numeric callers must also be exact.
    seconds = Decimal.from_float(stamp) if type(stamp) is float else Decimal(stamp)
    if not seconds.is_finite() or not 0 <= seconds < 10**10:
        raise ValueError("缓存时间戳无效。")
    if not seconds:
        return 0
    # Shift the exponent without rounding to the current decimal context.
    sign, digits, exponent = seconds.as_tuple()
    ns = Decimal((sign, digits, exponent + 9))
    if ns != ns.to_integral_value():
        raise ValueError("缓存时间戳无法精确表示为整数纳秒。")
    return int(ns)


def _sample(pid: str, signal: Signal, row: object) -> Sample | None:
    if not isinstance(row, dict) or row.get("pid") != pid:
        raise ValueError("缓存记录与请求点号不一致。")
    value, stamp, quality = row.get("value"), row.get("timestamp"), row.get("quality")
    if not isinstance(quality, str) or quality not in _QUALITIES:
        raise ValueError("缓存质量标记无效。")
    ns = _timestamp_ns(stamp)
    if value is None or ns == 0:
        return None
    return Sample(signal.id, value, ns, quality)


def fetch(instance: str, cancel: Event, expected: bytes | None = None) -> Frame:
    reader = LocalReader(instance, cancel)
    _permissions(reader)
    revision, project, signals, count = _schema(reader)
    if expected is not None and revision != expected:
        raise ValueError("工程或实例已变更。请先保存需要的记录，再清空本次会话。")
    status = reader.read("engine.status")
    if (not isinstance(status, dict) or status.get("read_only") is not True
            or type(status.get("running")) is not bool or type(status.get("online")) is not int
            or not 0 <= status["online"] <= len(project.nodes)
            or status.get("project") != project.name.removeprefix("VVPhmi 离线快照 · ")):
        raise ValueError("采集状态、工程或只读权限发生变化。")
    if count == len(signals):
        rows = reader.read("point.snapshot")
        if not isinstance(rows, dict) or len(rows) > MAX_POINTS or not rows.keys() <= signals.keys():
            raise ValueError("缓存点位与当前工程不一致。")
    else:
        # The v1 bulk endpoint also returns arrays. Never request them on mixed projects.
        rows = {pid: reader.read("point.read", pid) for pid in signals}
    samples = tuple(s for pid, row in rows.items() if (s := _sample(pid, signals[pid], row)) is not None)
    if revision != _schema(reader)[0]:
        raise ValueError("读取期间工程已变更，本次快照已丢弃。")
    _permissions(reader)
    return Frame(revision, project, samples, status["running"], status["online"], time.time_ns())


class Session:
    """A bounded history of distinct source samples, with no interpolation."""

    def __init__(self):
        self.frame: Frame | None = None
        self.history: list[Sample] = []
        self._latest: dict[str, Sample] = {}

    def append(self, frame: Frame) -> None:
        if self.frame and self.frame.revision != frame.revision:
            raise ValueError("工程已变更，未合并到原记录。")
        pending = []
        for sample in frame.samples:
            last = self._latest.get(sample.signal)
            if last == sample and type(last.value) is type(sample.value):
                continue
            if last is not None and sample.timestamp_ns <= last.timestamp_ns:
                raise ValueError("采样时标倒退或同一时刻读数冲突，已停止合并。")
            pending.append(sample)
        if len(self.history) + len(pending) > MAX_RECORDS:
            raise ValueError("本次记录最多 100000 条，请导出后清空会话。")
        self.history.extend(pending)
        self._latest.update((s.signal, s) for s in pending)
        self.frame = frame

    def export(self, folder: Path) -> None:
        """Create a new folder. Keep identifying names and absolute time out of both files."""
        self.export_cancellable(folder, Event())

    def export_cancellable(self, folder: Path, cancel: Event) -> None:
        """Worker-owned export. Cancel rolls back only files created by this call."""
        def checkpoint():
            if cancel.is_set():
                raise CancelledError()

        checkpoint()
        if not self.history or self.frame is None:
            raise ValueError("本次会话暂无可导出的采样。")
        model = self.frame.project
        anonymous = Project(
            "VVPhmi 离线记录",
            tuple(Node(n.id, f"设备 {n.id}", n.x, n.y) for n in model.nodes), (),
            tuple(Signal(s.id, s.node, f"点位 {s.id}", s.unit if s.unit in _UNITS else "")
                  for s in model.signals),
        )
        folder.mkdir()
        created = []
        try:
            path = folder / "snapshot.vvp.json"
            with path.open("x", encoding="utf-8") as stream:
                created.append((path, os.fstat(stream.fileno())))
                json.dump(anonymous.to_dict(), stream, ensure_ascii=False, indent=2)
            path = folder / "recording.csv"
            checkpoint()
            with path.open("x", encoding="utf-8", newline="") as stream:
                created.append((path, os.fstat(stream.fileno())))
                rows = sorted(self.history, key=lambda row: row.timestamp_ns)
                writer = csv.writer(stream)
                writer.writerow(["time_ns", "signal", "value", "quality"])
                for sample in rows:
                    checkpoint()
                    writer.writerow([sample.timestamp_ns - rows[0].timestamp_ns, sample.signal,
                                     sample.value, sample.quality])
            checkpoint()
        except (OSError, ValueError, csv.Error, CancelledError):
            for path, identity in created:
                if path.exists() and os.path.samestat(path.lstat(), identity):
                    path.unlink()
            if not any(folder.iterdir()):
                folder.rmdir()
            raise
