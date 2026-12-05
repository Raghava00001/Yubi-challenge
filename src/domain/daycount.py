"""Day-count conventions as separate, individually tested algorithms.

Conventions with similar names really are different algorithms, so each has its
own function, and the registry refuses anything it does not know:

  ACT/360       actual days / 360
  ACT/365F      actual days / 365 (no leap-year adjustment)
  30/360 BB     "Bond Basis", ISDA 2006 s4.16(f): D1 31->30; D2 31->30 only if D1 is 30/31
  30/360 US     SIA rule: as Bond Basis, plus D1 = last day of Feb -> 30
                (and D2 = last day of Feb -> 30 when D1 also is)
  30E/360       "Eurobond Basis", s4.16(g): any 31st -> 30, no Feb rule
  ACT/ACT ISDA  days split by calendar year, each part / 365 or 366
  ACT/ACT ICMA  days / (days in the coupon reference period x frequency); needs the
                reference period, which the schedule supplies for every coupon

The 30/360 and ACT/ACT implementations follow the published ISDA/ICMA rules, and are
checked number-for-number against QuantLib in tests/invariants/test_quantlib_parity.py.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date

from .dates import ConventionError, add_months, is_leap, is_month_end

YearFraction = Callable[[date, date, date | None, date | None], float]


def _act360(d1: date, d2: date, _rs: date | None = None, _re: date | None = None) -> float:
    return (d2 - d1).days / 360.0


def _act365f(d1: date, d2: date, _rs: date | None = None, _re: date | None = None) -> float:
    return (d2 - d1).days / 365.0


def _thirty(d1: date, d2: date, dd1: int, dd2: int) -> float:
    return (360 * (d2.year - d1.year) + 30 * (d2.month - d1.month) + (dd2 - dd1)) / 360.0


def _last_of_feb(d: date) -> bool:
    return d.month == 2 and is_month_end(d)


def _30360_bond_basis(d1: date, d2: date, _rs: date | None = None, _re: date | None = None) -> float:
    dd1, dd2 = d1.day, d2.day
    if dd1 == 31:
        dd1 = 30
    if dd2 == 31 and dd1 == 30:
        dd2 = 30
    return _thirty(d1, d2, dd1, dd2)


def _30360_us(d1: date, d2: date, _rs: date | None = None, _re: date | None = None) -> float:
    dd1, dd2 = d1.day, d2.day
    if _last_of_feb(d1):
        if _last_of_feb(d2):
            dd2 = 30
        dd1 = 30
    if dd2 == 31 and dd1 >= 30:
        dd2 = 30
    if dd1 == 31:
        dd1 = 30
    return _thirty(d1, d2, dd1, dd2)


def _30e360(d1: date, d2: date, _rs: date | None = None, _re: date | None = None) -> float:
    return _thirty(d1, d2, min(d1.day, 30), min(d2.day, 30))


def _actact_isda(d1: date, d2: date, _rs: date | None = None, _re: date | None = None) -> float:
    if d1 == d2:
        return 0.0
    if d1 > d2:
        return -_actact_isda(d2, d1)
    y1, y2 = d1.year, d2.year
    dib1 = 366.0 if is_leap(y1) else 365.0
    dib2 = 366.0 if is_leap(y2) else 365.0
    s = float(y2 - y1 - 1)
    s += (date(y1 + 1, 1, 1) - d1).days / dib1
    s += (d2 - date(y2, 1, 1)).days / dib2
    return s


def _round_half_up(x: float) -> int:
    return math.floor(x + 0.5)


def _actact_icma(d1: date, d2: date, ref_start: date | None = None, ref_end: date | None = None) -> float:
    """ICMA (ISMA-99) actual/actual with an explicit coupon reference period.

    Long stubs and dates past the reference period are split into whole reference
    periods, as in the ICMA rule book (Rule 251).
    """
    if d1 == d2:
        return 0.0
    if d1 > d2:
        return -_actact_icma(d2, d1, ref_start, ref_end)
    rs = ref_start or d1
    re_ = ref_end or d2
    if not (re_ > rs and re_ > d1):
        raise ConventionError(f"invalid ICMA reference period {rs}..{re_} for {d1}..{d2}")
    months = _round_half_up(12 * (re_ - rs).days / 365.0)
    if months == 0:  # reference period shorter than half a month: use a year from d1
        rs, re_, months = d1, add_months(d1, 12), 12
    period = months / 12.0
    if d2 <= re_:
        if d1 >= rs:
            return period * (d2 - d1).days / (re_ - rs).days
        prev = add_months(rs, -months)  # long first period: split at the reference start
        if d2 > rs:
            return _actact_icma(d1, rs, prev, rs) + _actact_icma(rs, d2, rs, re_)
        return _actact_icma(d1, d2, prev, rs)
    if rs > d1:
        raise ConventionError("ICMA: d1 before reference start while d2 after reference end")
    total = _actact_icma(d1, re_, rs, re_)
    i = 0
    while True:
        new_rs = add_months(re_, months * i)
        new_re = add_months(re_, months * (i + 1))
        if d2 < new_re:
            break
        total += period
        i += 1
    return total + _actact_icma(new_rs, d2, new_rs, new_re)


REGISTRY: dict[str, YearFraction] = {
    "ACT/360": _act360,
    "ACT/365F": _act365f,
    "30/360 BB": _30360_bond_basis,
    "30/360 US": _30360_us,
    "30E/360": _30e360,
    "ACT/ACT ISDA": _actact_isda,
    "ACT/ACT ICMA": _actact_icma,
}
NEEDS_REFERENCE_PERIOD = {"ACT/ACT ICMA"}


def resolve(name: str) -> YearFraction:
    """Look up a convention by its exact canonical name. Unknown names raise, never default."""
    try:
        return REGISTRY[name]
    except KeyError:
        raise ConventionError(f"unsupported day-count convention {name!r}; supported: {sorted(REGISTRY)}") from None


def year_fraction(name: str, d1: date, d2: date, ref_start: date | None = None, ref_end: date | None = None) -> float:
    return resolve(name)(d1, d2, ref_start, ref_end)
