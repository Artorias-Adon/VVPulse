"""Analytic reference for an ideal, lossless LC oscillator.

The only circuit represented here is a capacitor ``C`` and an inductor ``L``
forming a closed loop, with no resistance, source, load, switch transient, or
damping.  At ``t = 0`` the capacitor voltage is ``U`` and the inductor current
is zero.  Positive current is the capacitor's discharge current.

Parameters:
    L: Positive finite inductance in henries (``int`` or ``float``, not
        ``bool``).
    C: Positive finite capacitance in farads (``int`` or ``float``, not
        ``bool``).
    U: Finite initial capacitor voltage in volts (``int`` or ``float``, not
        ``bool``).  It may be zero or negative.
    times: Ordered sequence of non-negative finite times in seconds.  Items
        must be ``int`` or ``float``, not ``bool``.  Strings, bytes, mappings,
        sets, and generators are rejected.  Order, repetition, and an empty
        sequence are preserved.

Returns:
    ``(voltages, currents, energy)``.  ``voltages`` and ``currents`` are
    tuples of binary64 floats with the same length and order as ``times``;
    their units are V and A.  ``energy`` is the constant total stored energy
    in joules, ``0.5 * C * U**2``.

For angular frequency ``omega = 1 / sqrt(L * C)``:

    v(t) = U * cos(omega * t)
    i(t) = U * sqrt(C / L) * sin(omega * t)
    E(t) = 0.5 * C * v(t)**2 + 0.5 * L * i(t)**2 = 0.5 * C * U**2

Validation is completed before computation and the input sequence is never
modified.  Every invalid input raises ``ValueError``.  A finite input whose
required output cannot be represented as a finite binary64 value also raises
``ValueError``; underflow in the final conversion rounds to zero according to
binary64.  Non-finite results are never returned.

Numerics:
    Integers and floating-point inputs are first converted exactly to
    ``Decimal``.  Integer times are never converted to binary64.  Square
    roots, amplitudes, and energy use high-precision decimal arithmetic.
    The phase is reduced modulo 2*pi with locally computed pi (Gauss-Legendre,
    no fixed-precision pi and no mutable global cache).  The pi iteration uses
    25 guard digits of working precision and stops once the two AGM iterates
    agree to within 10^-(requested precision + 10), rather than demanding
    exact equality at the last working digit.  This leaves at least 10
    guarded digits for the final quotient; rounding stagnation of one working
    ULP therefore cannot reject an otherwise resolvable phase.  Precision
    starts from the actual input magnitudes and is increased when cancellation
    near a multiple of 2*pi or pi/2 would otherwise lose relative accuracy.
    After quadrant reduction, residuals smaller than 1e-6 use a local Decimal
    Taylor evaluation so values near zero retain relative accuracy; larger
    residuals use binary64 sine and cosine after the high-precision reduction.

Limit:
    At most 20000 decimal digits of working phase precision are attempted.
    Inputs that require more precision, including cases whose phase cannot be
    resolved near a multiple of 2*pi or pi/2 within that budget, raise
    ``ValueError`` rather than returning an unjustified approximation.

Complexity:
    O(n) arithmetic steps for ``n = len(times)`` and O(n) space for the two
    returned tuples.  Ordinary binary64 inputs use bounded working precision.
    Very large integer times can add cost proportional to the number of phase
    digits required for accurate modulo-2*pi reduction.

The function is pure: it imports only the Python standard library and has no
GUI, file, device, network, or global mutable state.
"""

from collections.abc import Sequence
from decimal import Decimal, MAX_EMAX, MIN_EMIN, ROUND_HALF_EVEN, localcontext
import math


_MAX_PHASE_PRECISION = 20000
_PHASE_GUARD_DIGITS = 80
_WANT_RELATIVE_DIGITS = 50
_EXTRA_GUARD_DIGITS = 10
_TRIG_PRECISION = 120
_OUTPUT_PRECISION = 120
_DECIMAL_TRIG_THRESHOLD = Decimal("1e-6")


def _validate_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite int or float, not bool")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{name} must be finite")


def _validate_positive(value, name):
    _validate_number(value, name)
    if value <= 0:
        raise ValueError(f"{name} must be strictly positive")


def _validate_time(value, index):
    _validate_number(value, f"times[{index}]")
    if value < 0:
        raise ValueError(f"times[{index}] must be non-negative")


def _as_decimal(value):
    if isinstance(value, int):
        return Decimal(value)
    return Decimal.from_float(value)


def _to_finite_float(value, name):
    try:
        result = float(value)
    except (OverflowError, ValueError):
        raise ValueError(f"{name} is outside the finite binary64 range") from None
    if not math.isfinite(result):
        raise ValueError(f"{name} is outside the finite binary64 range")
    return result


def _decimal_pi(precision):
    """Return pi computed locally to more than ``precision`` decimal digits."""
    work_precision = precision + 25
    with localcontext() as context:
        context.prec = work_precision
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
        # The AGM remainder is quadratic in |a-b|.  Working 25 digits beyond
        # the request and stopping 10 digits beyond it leaves 15 guard digits
        # at the working rounding floor and makes the remainder far smaller
        # than the returned quotient; exact equality is neither available nor
        # needed at that floor.
        agreement_limit = Decimal(1).scaleb(-(precision + 10))
        one = Decimal(1)
        two = Decimal(2)
        a = one
        b = one / two.sqrt()
        correction = one / Decimal(4)
        multiplier = one
        for _ in range(64):
            next_a = (a + b) / two
            b = (a * b).sqrt()
            delta = a - next_a
            correction -= multiplier * delta * delta
            multiplier *= two
            a = next_a
            if abs(a - b) <= agreement_limit:
                break
        else:
            raise ValueError("internal pi calculation did not converge")
        return (a + b) * (a + b) / (Decimal(4) * correction)


def _phase_constants(precision, inductance, capacitance, cache):
    constants = cache.get(precision)
    if constants is None:
        with localcontext() as context:
            context.prec = precision
            context.Emax = MAX_EMAX
            context.Emin = MIN_EMIN
            pi = _decimal_pi(precision)
            sqrt_lc = (inductance * capacitance).sqrt()
            constants = (
                sqrt_lc,
                pi / Decimal(2),
                pi * Decimal(2),
            )
        cache[precision] = constants
    return constants


def _small_sin_cos(angle):
    """Evaluate sin and cos for |angle| <= pi/4 using Decimal Taylor series."""
    with localcontext() as context:
        context.prec = _TRIG_PRECISION
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
        square = angle * angle

        sin_total = angle
        sin_term = angle
        index = 1
        while True:
            sin_term = -(sin_term * square) / Decimal(
                (2 * index) * (2 * index + 1)
            )
            updated = sin_total + sin_term
            if updated == sin_total:
                break
            sin_total = updated
            index += 1

        cos_total = Decimal(1)
        cos_term = Decimal(1)
        index = 1
        while True:
            cos_term = -(cos_term * square) / Decimal(
                (2 * index - 1) * (2 * index)
            )
            updated = cos_total + cos_term
            if updated == cos_total:
                break
            cos_total = updated
            index += 1

        return sin_total, cos_total


def _phase_sin_cos(time, inductance, capacitance, base_precision, cache):
    precision = base_precision
    while precision <= _MAX_PHASE_PRECISION:
        sqrt_lc, half_pi, two_pi = _phase_constants(
            precision, inductance, capacitance, cache
        )
        with localcontext() as context:
            context.prec = precision
            context.Emax = MAX_EMAX
            context.Emin = MIN_EMIN
            phase = time / sqrt_lc
            cycles = (phase / two_pi).to_integral_value(
                rounding=ROUND_HALF_EVEN
            )
            reduced = phase - cycles * two_pi
            quadrant = (reduced / half_pi).to_integral_value(
                rounding=ROUND_HALF_EVEN
            )
            residual = reduced - quadrant * half_pi

            phase_exponent = phase.adjusted()
            reduced_error_exponent = phase_exponent - precision + 5
            residual_error_exponent = max(phase_exponent, 0) - precision + 5
            want = _WANT_RELATIVE_DIGITS
            reduced_resolved = (
                reduced != 0
                and reduced.adjusted() - reduced_error_exponent >= want
            )
            residual_resolved = (
                residual != 0
                and residual.adjusted() - residual_error_exponent >= want
            )
            if reduced_resolved and residual_resolved:
                if residual.copy_abs() < _DECIMAL_TRIG_THRESHOLD:
                    # Preserve relative accuracy where sin(residual) is tiny.
                    sin_x, cos_x = _small_sin_cos(residual)
                else:
                    angle = float(residual)
                    sin_x = Decimal.from_float(math.sin(angle))
                    cos_x = Decimal.from_float(math.cos(angle))
                sector = int(quadrant) % 4
                if sector == 0:
                    return sin_x, cos_x
                if sector == 1:
                    return cos_x, -sin_x
                if sector == 2:
                    return -sin_x, -cos_x
                return -cos_x, sin_x

            target = want + _EXTRA_GUARD_DIGITS + 5
            next_precision = precision + 40
            if not reduced_resolved:
                if reduced == 0:
                    next_precision = max(next_precision, precision + 60)
                else:
                    next_precision = max(
                        next_precision,
                        phase_exponent - reduced.adjusted() + target,
                    )
            if not residual_resolved:
                if residual == 0:
                    next_precision = max(next_precision, precision + 60)
                else:
                    next_precision = max(
                        next_precision,
                        max(phase_exponent, 0) - residual.adjusted() + target,
                    )
            precision = next_precision

    raise ValueError(
        "phase precision limit exceeded: more than "
        f"{_MAX_PHASE_PRECISION} decimal digits are required to resolve "
        "time modulo 2*pi to the requested accuracy"
    )


def lc_ref(L, C, U, times):
    """Return the ideal lossless LC voltage, current, and stored energy.

    See the module docstring for the full model, units, accepted inputs,
    return structure, finite-output rule, precision strategy, limit, and
    complexity.
    """
    _validate_positive(L, "L")
    _validate_positive(C, "C")
    _validate_number(U, "U")

    if isinstance(times, (str, bytes, bytearray)) or not isinstance(
        times, Sequence
    ):
        raise ValueError(
            "times must be an ordered sequence of non-negative seconds"
        )
    try:
        raw_times = tuple(times)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            "times must be an ordered sequence of non-negative seconds"
        ) from None
    for index, item in enumerate(raw_times):
        _validate_time(item, index)

    inductance = _as_decimal(L)
    capacitance = _as_decimal(C)
    initial_voltage = _as_decimal(U)
    time_values = [_as_decimal(item) for item in raw_times]

    with localcontext() as context:
        context.prec = _OUTPUT_PRECISION
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
        energy_value = (
            Decimal("0.5") * capacitance * initial_voltage * initial_voltage
        )
        amplitude_current = (
            initial_voltage * (capacitance / inductance).sqrt()
        )
    energy = _to_finite_float(energy_value, "energy")

    count = len(time_values)
    if count == 0:
        return (), (), energy

    if initial_voltage == 0:
        return (0.0,) * count, (0.0,) * count, energy

    nonzero_times = [value for value in time_values if value != 0]
    if not nonzero_times:
        voltage = _to_finite_float(initial_voltage, "voltage")
        return (voltage,) * count, (0.0,) * count, energy

    maximum_time = max(nonzero_times)
    log_l = inductance.adjusted()
    log_c = capacitance.adjusted()
    phase_upper_digits = max(
        1, maximum_time.adjusted() - ((log_l + log_c) // 2) + 4
    )
    base_precision = max(
        100, phase_upper_digits + _PHASE_GUARD_DIGITS
    )
    if base_precision > _MAX_PHASE_PRECISION:
        raise ValueError(
            "phase precision limit exceeded: more than "
            f"{_MAX_PHASE_PRECISION} decimal digits are required to reduce "
            "the supplied time modulo 2*pi"
        )

    constants_cache = {}
    voltages = []
    currents = []
    zero_voltage = _to_finite_float(initial_voltage, "voltage")

    for time in time_values:
        if time == 0:
            voltages.append(zero_voltage)
            currents.append(0.0)
            continue
        sin_phase, cos_phase = _phase_sin_cos(
            time,
            inductance,
            capacitance,
            base_precision,
            constants_cache,
        )
        with localcontext() as context:
            context.prec = _OUTPUT_PRECISION
            context.Emax = MAX_EMAX
            context.Emin = MIN_EMIN
            voltage_value = initial_voltage * cos_phase
            current_value = amplitude_current * sin_phase
        voltages.append(_to_finite_float(voltage_value, "voltage"))
        currents.append(_to_finite_float(current_value, "current"))

    return tuple(voltages), tuple(currents), energy
