"""Sampled synthetic sources. No formulas, executable strings or built-in circuits."""

import math
from concurrent.futures import CancelledError
from dataclasses import dataclass
from fractions import Fraction

from .circuit import MAX_ROWS, MAX_STEPS, MAX_SUBSTEPS, Circuit

MAX_INPUT_VALUES = 2_000_000


@dataclass(frozen=True, slots=True)
class Wave:
    shape: str
    a: float
    b: float = 0.0
    at_ns: int = 0
    hz: float = 0.0
    duty_pct: float = 50.0

    def sampler(self, step_ns: int, duration_ns: int, gate: bool):
        if not all(map(math.isfinite, (self.a, self.b, self.hz, self.duty_pct))):
            raise ValueError("激励参数必须为有限数")
        if gate and (self.a not in (0, 1) or self.b not in (0, 1) or self.shape == "sine"):
            raise ValueError("门控只支持 0 和 1 的常值、阶跃或 PWM")
        if self.shape == "constant":
            return lambda ns: self.a
        if self.shape == "step":
            if not 0 <= self.at_ns <= duration_ns:
                raise ValueError("切换时刻应在仿真时段内")
            return lambda ns: self.a if ns < self.at_ns else self.b
        if self.shape not in ("sine", "pwm") or self.hz <= 0:
            raise ValueError("波形类型不支持或频率不是正数")
        # Work in integer phase ticks. Decimal inputs like 0.1 Hz must not
        # sporadically move an edge to the next sample due to float modulo.
        freq = Fraction(str(self.hz))
        ticks, period = freq.numerator, freq.denominator * 1_000_000_000
        if 4 * step_ns * ticks > period:
            raise ValueError("每周期至少需要四个采样间隔，请减小步长或降低频率")
        if self.shape == "sine":
            if self.b < 0 or not math.isfinite(abs(self.a) + self.b):
                raise ValueError("正弦幅值应非负且峰值不能溢出")
            return lambda ns: self.a + self.b * math.sin(math.tau * ((ns * ticks) % period / period))
        duty = Fraction(str(self.duty_pct)) / 100
        if min(duty, 1 - duty) * period < step_ns * ticks:
            raise ValueError("PWM 高低电平各须至少一个采样间隔，请检查占空比与步长")
        edge = (duty.numerator * period + duty.denominator - 1) // duty.denominator
        return lambda ns: self.b if ns * ticks % period < edge else self.a


@dataclass(frozen=True, slots=True)
class Excitation:
    step_ns: int
    duration_ns: int
    waves: dict[str, Wave]

    def validate(self, circuit: Circuit, substeps: int):
        if (type(self.step_ns) is not int or type(self.duration_ns) is not int
                or not 0 < self.step_ns <= self.duration_ns <= 2**63 - 1
                or self.duration_ns % self.step_ns):
            raise ValueError("时长须为正采样步长的整数倍，时间精度为纳秒")
        count = self.duration_ns // self.step_ns + 1
        if count > MAX_ROWS or count * len(self.waves) > MAX_INPUT_VALUES:
            raise ValueError("超过 10 万个采样点或 200 万个驱动值，请缩短时长")
        if not 1 <= substeps <= MAX_SUBSTEPS or (count - 1) * substeps > MAX_STEPS:
            raise ValueError("请减少子步数或采样点数，总积分步数不能超过 100 万")
        if self.waves.keys() != set(circuit.channels):
            raise ValueError("请为每个驱动通道设置一种激励")
        samplers = {}
        for key, wave in self.waves.items():
            try:
                samplers[key] = wave.sampler(self.step_ns, self.duration_ns, key in circuit.gates)
            except ValueError as exc:
                raise ValueError(f"{key} · {exc}") from exc
        return samplers

    def generate(self, circuit: Circuit, substeps: int, cancel=None):
        samplers = self.validate(circuit, substeps)
        times = tuple(range(0, self.duration_ns + 1, self.step_ns))
        drives = {}
        for key in circuit.channels:
            sample = samplers[key]
            series = []
            for t in times:
                if cancel is not None and cancel.is_set():
                    raise CancelledError()
                series.append(sample(t))
            drives[key] = series
        return times, drives
