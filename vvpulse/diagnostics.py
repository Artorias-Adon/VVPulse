"""Session-only Studio performance counters. Never retain samples or error content."""

from collections import deque
from dataclasses import asdict, dataclass
import json
from math import ceil
from time import perf_counter_ns

from . import project_files

CAPACITY = 120
SCHEMA = "vvpulse.diagnostics/1"
SUFFIX = ".vvdiag.json"


@dataclass(frozen=True, slots=True)
class Snapshot:
    """An explicit allowlist. All fields except the fixed schema are numeric."""

    nodes: int
    links: int
    signals: int
    components: int
    first_paint_ns: int | None
    last_node_selection_ns: int | None
    processed_batches: int
    last_changed_signals: int | None
    rejected_batches: int
    warnings: int
    recent_permission_events: int
    recent_denials: int
    median_ns: int | None
    p95_ns: int | None
    recent_batch_ns: tuple[int, ...]

    def json_text(self):
        values = asdict(self)
        recent = values.pop("recent_batch_ns")
        if (type(recent) is not tuple or len(recent) > CAPACITY
                or any(n is not None and (type(n) is not int or n < 0) for n in values.values())
                or any(type(n) is not int or n < 0 for n in recent)):
            raise ValueError("诊断摘要必须仅包含有效的非负整数计数和耗时")
        return json.dumps(dict(schema=SCHEMA, **values, recent_batch_ns=recent), indent=2) + "\n"

    def export(self, path, access):
        """Always recheck the current session, including after a modal file picker."""
        if not access.require("diagnostic_export"):
            raise PermissionError("当前会话不能导出诊断摘要")
        project_files.write_new(path, SUFFIX, self.json_text().encode("utf-8"))


class SessionMetrics:
    def __init__(self):
        self._started = perf_counter_ns()
        self.first_paint_ns = None
        self.last_node_selection_ns = None
        self.processed_batches = 0
        self.last_changed_signals = None
        self.rejected_batches = 0
        self.warnings = 0
        self._batches = deque(maxlen=CAPACITY)

    def painted(self):
        if self.first_paint_ns is None:
            self.first_paint_ns = perf_counter_ns() - self._started

    def batch(self, elapsed_ns, changed_count):
        self.processed_batches += 1
        self.last_changed_signals = changed_count
        self._batches.append(elapsed_ns)

    def snapshot(self, host):
        project = host.runtime.project if host.runtime else None
        history = host.access.history
        durations = tuple(self._batches)
        ordered = sorted(durations)
        size = len(ordered)
        midpoint = (ordered[(size - 1) // 2] + ordered[size // 2] + 1) // 2 if size else None
        return Snapshot(
            nodes=len(project.nodes) if project else 0,
            links=len(project.links) if project else 0,
            signals=len(project.signals) if project else 0,
            components=len(host.providers),
            first_paint_ns=self.first_paint_ns,
            last_node_selection_ns=self.last_node_selection_ns,
            processed_batches=self.processed_batches,
            last_changed_signals=self.last_changed_signals,
            rejected_batches=self.rejected_batches,
            warnings=self.warnings,
            recent_permission_events=len(history),
            recent_denials=sum(event.result == "拒绝" for event in history),
            median_ns=midpoint,
            p95_ns=ordered[ceil(.95 * len(ordered)) - 1] if ordered else None,
            recent_batch_ns=durations,
        )
