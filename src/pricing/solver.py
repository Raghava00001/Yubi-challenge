"""Yield-to-maturity solver: fast Newton with a guaranteed bracketed fallback.

Never returns an unverified root. A result is accepted only when re-pricing at the
returned yield reproduces the target price within `price_tol` **per 100 face**.
(An absolute currency tolerance is wrong: for a 1,000,000-face bond 1e-10 is below
the resolution of a double at that magnitude and could never be met. Found by the
randomised solver test.)

1. Newton-Raphson on P(y) - target, using the analytic dP/dy. It converges
   quadratically, typically in 3-6 iterations.
2. If Newton leaves the domain (1 + y/f <= 0), stalls, or does not converge: fall back to
   bisection on a verified bracket [lo, hi] with P(lo) > target > P(hi). For bonds whose
   remaining flows are all non-negative and not all zero, P is strictly decreasing in y,
   so the bracket holds exactly one root and bisection always converges.
3. If no bracket exists (for example a target price above anything reachable), return
   NOT_CONVERGED with no number at all.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .kernel import FlowTimes, npv_and_derivatives, npv_from_yield


@dataclass(frozen=True)
class YieldResult:
    status: str  # "OK" | "NOT_CONVERGED"
    yield_: float | None
    method: str  # "newton" | "bisection" | "none"
    iterations: int
    residual: float | None  # |P(y) - target| in currency units
    fallback_used: bool
    yield_precision: float | None = None  # tolerance / |dP/dy|: how tightly the price pins the yield


def _price_or_inf(ft: FlowTimes, y: float, f: int) -> float:
    """Price at y; +inf where it overflows. Overflow only happens far below any root (huge
    discount factors), so +inf is the correct ordering for bracketing and bisection."""
    try:
        return npv_from_yield(ft, y, f)
    except OverflowError:
        return math.inf


def _precision(ft: FlowTimes, y: float, f: int, tol: float) -> float | None:
    _, dp, _ = npv_and_derivatives(ft, y, f)
    return tol / abs(dp) if dp else None


def solve_yield(
    ft: FlowTimes,
    target_npv: float,
    f: int,
    face: float = 100.0,
    guess: float = 0.05,
    price_tol: float = 1e-10,
    max_newton: int = 50,
    max_bisect: int = 300,
) -> YieldResult:
    if not ft.amounts or target_npv <= 0 or not math.isfinite(target_npv):
        return YieldResult("NOT_CONVERGED", None, "none", 0, None, False)
    if any(a < 0 for a in ft.amounts) or not any(a > 0 for a in ft.amounts):
        return YieldResult("NOT_CONVERGED", None, "none", 0, None, False)
    floor = -f * (1 - 1e-9)  # domain: 1 + y/f > 0
    tol = price_tol * face / 100.0  # per-100 tolerance in currency units

    # 1) Newton
    y = guess
    for it in range(1, max_newton + 1):
        try:
            p, dp, _ = npv_and_derivatives(ft, y, f)
        except (ValueError, OverflowError):
            break
        r = p - target_npv
        if abs(r) <= tol:
            return YieldResult("OK", y, "newton", it, abs(r), False, _precision(ft, y, f, tol))
        if dp == 0.0 or not math.isfinite(dp):
            break
        y_new = y - r / dp
        if not math.isfinite(y_new) or y_new <= floor:
            break
        y = y_new

    # 2) Bracketed bisection fallback
    # Every price evaluation below goes through _price_or_inf: a mid-point deep in negative
    # yields used to raise OverflowError out of the solver (1.2% of long monthly bonds at
    # extreme prices in a 20k random sweep).
    lo, hi = floor * 0.999, 0.10
    p_lo = _price_or_inf(ft, lo, f)
    if not p_lo > target_npv:
        return YieldResult("NOT_CONVERGED", None, "none", 0, None, True)
    p_hi = _price_or_inf(ft, hi, f)
    expand = 0
    while p_hi > target_npv and expand < 60:
        hi = hi * 2 + 0.1
        p_hi = _price_or_inf(ft, hi, f)
        expand += 1
    if p_hi > target_npv:
        return YieldResult("NOT_CONVERGED", None, "none", expand, None, True)
    for it in range(1, max_bisect + 1):
        mid = 0.5 * (lo + hi)
        r = _price_or_inf(ft, mid, f) - target_npv
        if abs(r) <= tol or hi - lo < 1e-15:
            if abs(r) <= tol:
                return YieldResult("OK", mid, "bisection", it, abs(r), True, _precision(ft, mid, f, tol))
            break
        if r > 0:
            lo = mid
        else:
            hi = mid
    return YieldResult("NOT_CONVERGED", None, "bisection", max_bisect, None, True)
