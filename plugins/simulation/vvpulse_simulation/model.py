"""Local observations and a first-order, zero-order-hold RC response. No Qt."""

import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import expm1, hypot, isfinite, sqrt
from pathlib import Path

MAX_ROWS = 100_000
SYNTHETIC_ORIGINS = ("synthetic", "synthetic_analytic", "synthetic_loop")


def synthetic_marker(*values: str) -> str:
    """Only propagate recognized labels, never arbitrary CSV text."""
    labels = {value.strip().lower() for value in values}
    return next((s for s in reversed(SYNTHETIC_ORIGINS) if s in labels), "")


def recording_origin(rows) -> str:
    return synthetic_marker(*{row.origin for row in rows if row.origin in SYNTHETIC_ORIGINS})


@dataclass(frozen=True, slots=True)
class Reading:
    time_ns: int
    input_v: float
    measured_v: float | None = None
    origin: str = ""


@dataclass(frozen=True, slots=True)
class Point:
    reading: Reading
    model_v: float
    error_v: float | None

    def columns(self) -> tuple:
        seconds, ns = divmod(self.reading.time_ns, 1_000_000_000)
        result = (f"{seconds}.{ns:09d}", self.reading.input_v, self.model_v)
        if self.error_v is not None:
            result += (self.reading.measured_v, self.error_v)
        return result


@dataclass(frozen=True, slots=True)
class Trace:
    tau_s: float
    points: tuple[Point, ...]
    rmse_v: float | None
    origin: str = ""

    @property
    def headers(self) -> tuple[str, ...]:
        columns = ("time_s", "input_v", "model_v")
        return columns if self.rmse_v is None else columns + ("measured_v", "error_v")

    def export(self, path: Path) -> None:
        # Never replace the input recording or any previously saved trace.
        with path.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            labels = ("origin", "solver:origin") if self.origin else ()
            markers = (self.origin, self.origin) if self.origin else ()
            writer.writerow((*self.headers, "tau_s", "initial_v", *labels))
            for point in self.points:
                writer.writerow((*point.columns(), self.tau_s, self.points[0].model_v, *markers))


def _timestamp(text: str) -> int:
    try:
        seconds = Decimal(text)
        if (seconds.is_finite() and 0 <= seconds <= Decimal("9223372036.854775807")
                and seconds == seconds.quantize(Decimal("1e-9"))):
            return int(seconds * 1_000_000_000)
    except InvalidOperation:
        pass
    raise ValueError("time_s 应为非负秒数，精度不超过纳秒")


def _voltage(text: str, field: str) -> float:
    try:
        value = float(text)
        if isfinite(value):
            return value
    except ValueError:
        pass
    raise ValueError(f"{field} 应为有限电压值")


def read_csv(path: Path) -> list[Reading]:
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            headers = [field.strip() for field in next(reader, [])]
            if not {"time_s", "input_v"}.issubset(headers):
                raise ValueError("必须包含 time_s、input_v 两列，参考输出列为 measured_v")
            if len(headers) != len(set(headers)) or "" in headers:
                raise ValueError("列名不能重复或留空")
            for row in reader:
                if not row:
                    continue
                if len(row) != len(headers):
                    raise ValueError("数据列数与表头不一致")
                if len(rows) >= MAX_ROWS:
                    raise ValueError(f"请截取不超过 {MAX_ROWS} 个采样点的数据段")
                fields = dict(zip(headers, row, strict=True))
                ns = _timestamp(fields["time_s"])
                if rows and ns <= rows[-1].time_ns:
                    raise ValueError("time_s 必须严格递增")
                rows.append(Reading(
                    ns, _voltage(fields["input_v"], "input_v"),
                    _voltage(fields["measured_v"], "measured_v") if "measured_v" in fields else None,
                    synthetic_marker(fields.get("origin", ""), fields.get("solver:origin", "")),
                ))
        except (csv.Error, ValueError) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    if len(rows) < 2:
        raise ValueError("至少需要两个采样点")
    return rows


def advance(state: float, held_v: float, dt_s: float, tau_s: float) -> float:
    """Exact state transition for one interval of constant input."""
    return state - expm1(-dt_s / tau_s) * (held_v - state)


def simulate(rows: list[Reading], tau_s: float, initial_v: float = 0.0) -> Trace:
    """At t[k], integrate the input held from t[k-1]. Error = model - measured."""
    if not isfinite(tau_s) or tau_s <= 0 or not isfinite(initial_v):
        raise ValueError("τ 必须为有限正数，初始电压必须为有限数")
    if len(rows) < 2:
        raise ValueError("至少需要两个采样点")

    state = initial_v
    previous = None
    compared = rows[0].measured_v is not None
    points = []
    rms = 0.0
    for row in rows:
        if (type(row.time_ns) is not int or row.time_ns < 0
                or not isfinite(row.input_v) or (row.measured_v is not None) != compared):
            raise ValueError("无效时间、电压或缺失的参考输出")
        if previous is not None:
            dt = (row.time_ns - previous.time_ns) / 1e9
            if dt <= 0:
                raise ValueError("采样时刻必须严格递增")
            state = advance(state, previous.input_v, dt, tau_s)
        if not isfinite(state):
            raise ValueError("模型计算溢出，请检查电压范围")
        error = None
        if row.measured_v is not None:
            error = state - row.measured_v
            if not isfinite(error):
                raise ValueError("偏差超出有限数范围")
            rms = hypot(rms, error / sqrt(len(rows)))
        points.append(Point(row, state, error))
        previous = row
    return Trace(tau_s, tuple(points), rms if compared else None, recording_origin(rows))
