"""Fit one positive time constant. The validation segment never enters the search."""

from concurrent.futures import CancelledError
from dataclasses import dataclass
from math import exp, hypot, isfinite, log, sqrt
from threading import Event

from .model import MAX_ROWS, Reading, advance

MIN_ROWS = 10


@dataclass(frozen=True, slots=True)
class Estimate:
    tau_s: float
    initial_v: float
    train_count: int
    validation_count: int
    train_rmse_v: float
    validation_rmse_v: float

    def summary(self) -> str:
        return (
            f"τ ≈ {self.tau_s:.8g} s   ·   训练 {self.train_count} 点 "
            f"RMSE {self.train_rmse_v:.5g} V   ·   验证 {self.validation_count} 点 "
            f"RMSE {self.validation_rmse_v:.5g} V"
        )


def _search(training: list[Reading], initial_v: float, cancel: Event | None) -> float:
    intervals = [
        ((b.time_ns - a.time_ns) / 1e9, a.input_v, b.measured_v)
        for a, b in zip(training, training[1:])
    ]
    if all(u == initial_v for _, u, _ in intervals):
        raise ValueError("训练段没有激励，请加入与初始输出不同的输入")
    if all(row.measured_v == training[0].measured_v for row in training):
        raise ValueError("训练段实测输出没有变化，无法辨识")

    def loss(log_tau: float) -> float:
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        tau = exp(log_tau)
        state = initial_v
        # The first residual is independent of tau. Include it in the report only.
        norm = 0.0
        for dt, held, observed in intervals:
            state = advance(state, held, dt, tau)
            norm = hypot(norm, state - observed)
        if not isfinite(norm):
            raise ValueError("训练误差超出数值范围")
        return norm

    # Locate a basin on a log grid, then refine its bracket by golden section.
    lower = log(min(dt for dt, _, _ in intervals) / 10)
    upper = log((training[-1].time_ns - training[0].time_ns) / 1e9 * 10)
    grid = [lower + i * (upper - lower) / 48 for i in range(49)]
    scores = [loss(x) for x in grid]
    best = min(range(len(grid)), key=scores.__getitem__)
    left, right = grid[max(0, best - 1)], grid[min(best + 1, len(grid) - 1)]
    ratio = (sqrt(5) - 1) / 2
    x, y = right - ratio * (right - left), left + ratio * (right - left)
    fx, fy = loss(x), loss(y)
    for _ in range(44):
        if fx < fy:
            right, y, fy = y, x, fx
            x = right - ratio * (right - left)
            fx = loss(x)
        else:
            left, x, fx = x, y, fy
            y = left + ratio * (right - left)
            fy = loss(y)
    if min(fx, fy) >= min(scores[0], scores[-1]) * (1 - 1e-8):
        raise ValueError("估计落在搜索边界或误差曲线过平，请提高采样率或延长记录")
    return exp(x if fx < fy else y)


def fit(rows: list[Reading], initial_v: float, *, cancel: Event | None = None) -> Estimate:
    """Use the earliest 70% of samples, then predict onward without resetting state."""
    if not MIN_ROWS <= len(rows) <= MAX_ROWS:
        raise ValueError(f"参数辨识需要 {MIN_ROWS} 至 {MAX_ROWS} 个采样点")
    if not isfinite(initial_v):
        raise ValueError("初始输出必须为有限数")
    previous_ns = -1
    for row in rows:
        if (type(row.time_ns) is not int or not previous_ns < row.time_ns <= 2**63 - 1
                or not isfinite(row.input_v)):
            raise ValueError("需要严格递增的非负纳秒时间和有限输入电压")
        if row.measured_v is None or not isfinite(row.measured_v):
            raise ValueError("参数辨识需要完整的实测输出列 measured_v")
        previous_ns = row.time_ns

    split = len(rows) * 7 // 10
    tau = _search(rows[:split], initial_v, cancel)
    train_rmse = validation_rmse = 0.0
    state = initial_v
    for i, row in enumerate(rows):
        if i:
            previous = rows[i - 1]
            state = advance(state, previous.input_v, (row.time_ns - previous.time_ns) / 1e9, tau)
        error = state - row.measured_v
        if i < split:
            train_rmse = hypot(train_rmse, error / sqrt(split))
        else:
            validation_rmse = hypot(validation_rmse, error / sqrt(len(rows) - split))
    if not isfinite(train_rmse) or not isfinite(validation_rmse):
        raise ValueError("误差超出数值范围")
    return Estimate(tau, initial_v, split, len(rows) - split, train_rmse, validation_rmse)
