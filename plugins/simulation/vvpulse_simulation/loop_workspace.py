"""Studio probe samples and held controller ports on their own acquisition clocks."""

from __future__ import annotations

import csv
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from vvpulse.core import Project, Runtime, Sample

from .binding import MAX_SAMPLES, Binding, _unsafe_csv_id
from .circuit import Circuit
from .circuit_io import Analysis
from .loop_io import check_cancel, new_file


@dataclass(frozen=True, slots=True)
class LoopWorkspace:
    project: Project
    targets: Mapping[str, str]
    input_targets: Mapping[str, str]
    output_targets: Mapping[str, str]
    _circuit: Circuit

    @classmethod
    def from_dict(cls, data: object, circuit: Circuit, program=None) -> LoopWorkspace:
        required = {"project", "targets"}
        if not isinstance(data, dict) or not required <= data.keys() <= required | {"input_targets", "output_targets"}:
            raise ValueError("workspace 需要 project 和 targets，可选 input_targets 和 output_targets")
        project = Project.from_dict(data["project"])
        signals = {item.id: item.unit for item in project.signals}
        used = set()

        def checked(field, role, units):
            targets = data.get(field, {})
            if not isinstance(targets, dict):
                raise ValueError(f"workspace.{field} 必须是映射对象")
            if field == "targets" and not targets:
                raise ValueError("workspace.targets 至少需要一组探针和信号的映射")
            for key, target in targets.items():
                if key not in units:
                    raise ValueError(f"映射的{role} {key} 不存在，请重新核对")
                if not isinstance(target, str) or target not in signals:
                    raise ValueError(f"{role} {key} 对应的信号不存在，请核对工程")
                if len(target) > 256 or not target.isprintable():
                    raise ValueError("映射目标信号 ID 需要 1 至 256 个可打印字符")
                if signals[target] != units[key]:
                    raise ValueError(f"{role} {key} 与信号 {target} 单位不一致，需要 {units[key]}")
                if target in used:
                    raise ValueError(f"目标信号 {target} 被重复映射")
                used.add(target)
            return MappingProxyType(dict(targets))

        probes = checked("targets", "探针", {item.id: item.unit for item in circuit.probes})
        inputs = checked("input_targets", "逻辑输入", program.input_units if program else {})
        outputs = checked("output_targets", "逻辑输出", program.output_units if program else {})
        return cls(project, probes, inputs, outputs, circuit)

    def bind(self, analysis: Analysis) -> Binding:
        """Bind only circuit probes. For both clocks use LoopResult.workspace_binding()."""
        if self._circuit != analysis.circuit:
            raise ValueError("仿真电路与映射的电路不一致，请重新核对探针和目标信号")
        return Binding.create(analysis, self.project, self.targets)


@dataclass(frozen=True, slots=True)
class WorkspaceBinding:
    probes: Binding
    ticks: tuple[int, ...]
    controls: tuple[tuple[str, tuple[float, ...]], ...]

    @property
    def project(self) -> Project:
        return self.probes.project

    @property
    def sample_count(self) -> int:
        return self.probes.sample_count + len(self.controls) * len(self.ticks)

    def runtime_at(self, index: int) -> Runtime:
        runtime = self.probes.runtime_at(index)
        tick = bisect_right(self.ticks, self.probes.analysis.trace.times_ns[index]) - 1
        runtime.apply(Sample(target, values[tick], self.ticks[tick], self.probes.quality)
                      for target, values in self.controls)
        return runtime

    def check_export(self) -> None:
        self.probes.check_export()
        if any(_unsafe_csv_id(target) for target, _ in self.controls):
            raise ValueError("信号 ID 以公式标记或控制字符开头，已禁用 CSV 导出")
        if self.sample_count > MAX_SAMPLES:
            raise ValueError(f"映射记录超过 {MAX_SAMPLES} 条，请缩短时长或减少映射")

    def export(self, path: Path, *, cancel=None, progress=None) -> None:
        self.check_export()
        check_cancel(cancel)
        trace = self.probes.analysis.trace
        probes = tuple((target, trace.values[key]) for key, target in self.probes.pairs)
        total, tick = len(trace.times_ns), 0
        with new_file(path, ".csv") as stream:
            writer = csv.writer(stream)
            writer.writerow(("time_ns", "signal", "value", "quality"))
            for index, ns in enumerate(trace.times_ns):
                check_cancel(cancel)
                for target, values in probes:
                    writer.writerow((ns, target, values[index], self.probes.quality))
                if tick < len(self.ticks) and self.ticks[tick] == ns:
                    for target, values in self.controls:
                        writer.writerow((ns, target, values[tick], self.probes.quality))
                    tick += 1
                if progress and ((index + 1) % 128 == 0 or index + 1 == total):
                    progress(index + 1, total)
            check_cancel(cancel)
