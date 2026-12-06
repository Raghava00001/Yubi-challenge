"""Deterministic pricing kernel: pure functions, no I/O, no clocks, no shared state.

Yield convention (documented, not universal)
--------------------------------------------
Yields are nominal annual rates compounded at the coupon frequency f. Each future
flow is discounted period by period from settlement:

    P_dirty = sum_i CF_i * prod_{k<=i} (1 + y/f)^(-f * tau_k)

where tau_k is the bond's own day-count fraction between consecutive flow dates
(using each coupon's ICMA reference period). For ACT/ACT ICMA this is the standard
"street" convention: tau is the fraction of a coupon period, so the exponent is the
number of periods. This stepwise scheme is also what QuantLib uses, which is
why the parity test can demand agreement to ~1e-12.

Because the times t_i = sum tau_k do not depend on y, they are computed once per
(bond, settlement) and every price, derivative, duration and convexity at any yield
is a cheap closed-form sum over them. Sums use math.fsum (exactly rounded).

Numerical design
----------------
IEEE-754 binary64 throughout, by choice. Price/yield need pow() and root-finding,
which Decimal cannot do faster or more exactly. The error budget: at most ~200 flows,
each term with relative error ~1e-15, summed by fsum, gives an absolute price error
below 1e-11 per 100 face. That is eight orders of magnitude below a quoted price tick
(1e-3 to 1e-4). Rounding happens only at presentation (see `present`), never
inside calculations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from functools import lru_cache

import numpy as np

from ..domain.dates import add_months
from ..domain.daycount import year_fraction
from ..domain.instrument import BondSpec
from ..domain.schedule import CashFlow, accrued_amount, cash_flows_after


@dataclass(frozen=True)
class FlowTimes:
    """Future flows at a settlement date, with yield-independent discount times."""

    flows: tuple[CashFlow, ...]
    times: tuple[float, ...]  # cumulative stepwise year fractions t_i
    amounts: tuple[float, ...]
    t_arr: np.ndarray = field(repr=False, compare=False, default=None)  # type: ignore[arg-type]
    c_arr: np.ndarray = field(repr=False, compare=False, default=None)  # type: ignore[arg-type]
    t_max: float = field(repr=False, compare=False, default=0.0)
    log_amount_max: float = field(repr=False, compare=False, default=0.0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "t_arr", np.asarray(self.times, dtype=np.float64))
        object.__setattr__(self, "c_arr", np.asarray(self.amounts, dtype=np.float64))
        object.__setattr__(self, "t_max", max(self.times, default=0.0))
        biggest = max((abs(a) for a in self.amounts), default=0.0)
        object.__setattr__(self, "log_amount_max", math.log(biggest) if biggest > 0 else -math.inf)


def _step_time(cf: CashFlow, day_count: str, npv_date: date, last: date) -> float:
    if cf.is_coupon:
        rs, re_ = cf.ref_start, cf.ref_end
        assert cf.accrual_start is not None
        if last != cf.accrual_start:  # time remaining in the coupon period after `last`
            period = year_fraction(day_count, cf.accrual_start, cf.payment_date, rs, re_)
            elapsed = year_fraction(day_count, cf.accrual_start, last, rs, re_)
            return period - elapsed
        return year_fraction(day_count, last, cf.payment_date, rs, re_)
    # redemption: no own reference period; use the step since the previous flow
    rs = add_months(cf.payment_date, -12) if last == npv_date else last
    return year_fraction(day_count, last, cf.payment_date, rs, cf.payment_date)


@lru_cache(maxsize=16384)
def flow_times(bond: BondSpec, settle: date) -> FlowTimes:
    future = cash_flows_after(bond, settle)
    times: list[float] = []
    t = 0.0
    last = settle
    for cf in future:
        t += _step_time(cf, bond.day_count, settle, last)
        times.append(t)
        last = cf.payment_date
    # an ex-coupon flow still advances the stepwise clock but pays this buyer nothing (as QuantLib)
    return FlowTimes(future, tuple(times), tuple(0.0 if cf.trading_ex(settle) else cf.amount for cf in future))


def _check_yield(y: float, f: int) -> None:
    if not math.isfinite(y) or 1.0 + y / f <= 0.0:
        raise ValueError(f"yield {y} outside the domain (1 + y/f must be positive)")


_LOG_LIMIT = 700.0  # e**700 ~ 1e304: a safe margin below the double overflow at ~1.8e308


def _log_peak(ft: FlowTimes, base: float, f: int) -> float:
    """Upper bound on log(max discounted term). Overflow is ruled out with one logarithm
    instead of numpy's errstate context (330k context entries were ~3% of the profile)."""
    if not ft.times:
        return -math.inf
    growth = -f * ft.t_max * math.log(base) if base < 1.0 else 0.0  # largest at the latest flow
    return ft.log_amount_max + growth


def _discounted(ft: FlowTimes, base: float, f: int) -> np.ndarray:
    if _log_peak(ft, base, f) > _LOG_LIMIT:  # same contract as Python's float **
        raise OverflowError("discount factor overflow")
    return ft.c_arr * np.power(base, -f * ft.t_arr)


def npv_from_yield(ft: FlowTimes, y: float, f: int) -> float:
    _check_yield(y, f)
    return math.fsum(_discounted(ft, 1.0 + y / f, f).tolist())


def npv_and_derivatives(ft: FlowTimes, y: float, f: int) -> tuple[float, float, float]:
    """(P, dP/dy, d2P/dy2) in currency units, closed form, vectorised.

    The per-flow terms are computed with numpy and summed with math.fsum
    (exactly rounded, order-independent), so results stay bit-reproducible
    across machines regardless of numpy's SIMD summation order.
    """
    _check_yield(y, f)
    base = 1.0 + y / f
    t = ft.t_arr
    b = _discounted(ft, base, f)
    # the products can overflow even when the discount factors didn't (seen at extreme Newton steps)
    if t.size and _log_peak(ft, base, f) + math.log(ft.t_max * (f * ft.t_max + 1.0) + 1.0) > _LOG_LIMIT:
        raise OverflowError("derivative overflow")
    bt = b * t
    d2 = bt * (f * t + 1.0)
    return (
        math.fsum(b.tolist()),
        -math.fsum(bt.tolist()) / base,
        math.fsum(d2.tolist()) / (f * base * base),
    )


def per100(bond: BondSpec, amount: float) -> float:
    return amount * 100.0 / bond.face


def accrued_per100(bond: BondSpec, settle: date) -> float:
    return per100(bond, accrued_amount(bond, settle))


def dirty_price(bond: BondSpec, settle: date, y: float) -> float:
    return per100(bond, npv_from_yield(flow_times(bond, settle), y, bond.frequency))


def clean_price(bond: BondSpec, settle: date, y: float) -> float:
    return dirty_price(bond, settle, y) - accrued_per100(bond, settle)


@dataclass(frozen=True)
class Risk:
    macaulay_duration: float
    modified_duration: float
    convexity: float
    dv01: float  # price change per 100 face for a 1bp fall in yield


def risk_measures(bond: BondSpec, settle: date, y: float) -> Risk:
    f = bond.frequency
    p, d1, d2 = npv_and_derivatives(flow_times(bond, settle), y, f)
    if p == 0.0:
        return Risk(0.0, 0.0, 0.0, 0.0)
    mod = -d1 / p
    return Risk(mod * (1.0 + y / f), mod, d2 / p, -per100(bond, d1) * 1e-4)


def present(x: float, places: int = 6) -> str:
    """Presentation rounding only: banker's rounding on the exact binary value."""
    q = Decimal(1).scaleb(-places)
    return str(Decimal(x).quantize(q, rounding=ROUND_HALF_EVEN))
