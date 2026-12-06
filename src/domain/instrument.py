"""Term-sheet model and its validation (the Term-Sheet Gateway).

A `BondSpec` is immutable and fully explicit: every convention the price depends on
is a field, and `from_dict` refuses missing or unknown conventions instead of assuming
"market standard". Ambiguity is rejected, never guessed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .dates import BusinessCalendar, BusinessDayConvention, ConventionError
from .daycount import REGISTRY

FREQUENCIES = {1: "Annual", 2: "Semiannual", 4: "Quarterly", 12: "Monthly"}
SHORTEST_PERIOD_DAYS = {1: 365, 2: 181, 4: 89, 12: 28}  # e.g. a February coupon month
MAX_TENOR_YEARS = 100
REQUIRED = ("bond_id", "face", "coupon_rate", "frequency", "issue_date", "maturity_date", "day_count",
            "payment_convention", "end_of_month", "settlement_days")  # fmt: skip


class InvalidTermSheet(ValueError):
    """The term sheet cannot be priced safely. The message is safe to log (no raw values echoed)."""


@dataclass(frozen=True)
class BondSpec:
    bond_id: str
    face: float
    coupon_rate: float  # annual rate as a decimal; 0.0 = zero-coupon
    frequency: int  # coupon (and yield compounding) periods per year
    issue_date: date
    maturity_date: date
    day_count: str
    payment_convention: BusinessDayConvention
    end_of_month: bool
    settlement_days: int
    redemption_pct: float = 100.0
    calendar: BusinessCalendar = field(default_factory=BusinessCalendar)
    # Record-date ("ex-coupon") rule: a buyer settling on or after payment_date - N calendar
    # days does not receive that coupon (UK gilts, Indian G-secs, Australian bonds). 0 = none.
    ex_coupon_days: int = 0

    @property
    def tenor_months(self) -> int:
        return 12 // self.frequency


MIN_DATE, MAX_DATE = date(1900, 1, 1), date(2200, 12, 31)  # keeps month arithmetic far from date.max


def finite_number(v: object, limit: float = 1e15) -> float | None:
    """Return v as a float if it is a real, finite number with |v| <= limit, else None.

    Order matters: a huge JSON integer (e.g. 10**400) must be range-checked *before* any
    float conversion, or math.isfinite/float() raise OverflowError (found by hostile-input probe).
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, int):
        return float(v) if -limit <= v <= limit else None
    return v if math.isfinite(v) and -limit <= v <= limit else None


def _date(raw: dict, key: str) -> date:
    v = raw.get(key)
    if not isinstance(v, str):
        raise InvalidTermSheet(f"{key} must be an ISO date string")
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise InvalidTermSheet(f"{key} is not a valid ISO date") from None
    if not MIN_DATE <= d <= MAX_DATE:
        raise InvalidTermSheet(f"{key} must be between {MIN_DATE} and {MAX_DATE}")
    return d


def _num(raw: dict, key: str, lo: float, hi: float) -> float:
    v = finite_number(raw.get(key))
    if v is None or not lo <= v <= hi:
        raise InvalidTermSheet(f"{key} must be a number in [{lo}, {hi}]")
    return v


def bond_from_dict(raw: Any) -> BondSpec:
    if not isinstance(raw, dict):
        raise InvalidTermSheet("term sheet is not an object")
    missing = [k for k in REQUIRED if k not in raw]
    if missing:  # conventions are never assumed
        raise InvalidTermSheet(f"missing required fields: {missing}")
    bond_id = raw["bond_id"]
    if not isinstance(bond_id, str) or not bond_id.strip() or len(bond_id) > 64 or not bond_id.isprintable():
        raise InvalidTermSheet("bond_id must be a printable string of at most 64 characters")
    freq = raw["frequency"]
    if type(freq) is not int or freq not in FREQUENCIES:  # 2.0 == 2 in Python: require a real int
        raise InvalidTermSheet(f"frequency must be one of {sorted(FREQUENCIES)}")
    dc = raw["day_count"]
    if not isinstance(dc, str) or dc not in REGISTRY:  # a list here is unhashable: check type first (fuzz)
        raise InvalidTermSheet(f"unsupported day_count; supported: {sorted(REGISTRY)}")
    try:
        bdc = BusinessDayConvention.parse(raw["payment_convention"])
    except ConventionError as e:
        raise InvalidTermSheet(str(e)) from None
    eom = raw["end_of_month"]
    if not isinstance(eom, bool):
        raise InvalidTermSheet("end_of_month must be true or false")
    sd = raw["settlement_days"]
    if isinstance(sd, bool) or not isinstance(sd, int) or not 0 <= sd <= 10:
        raise InvalidTermSheet("settlement_days must be an integer in [0, 10]")
    xc = raw.get("ex_coupon_days", 0)
    if type(xc) is not int or not 0 <= xc <= 31:
        raise InvalidTermSheet("ex_coupon_days must be an integer in [0, 31] (calendar days)")
    if isinstance(freq, int) and freq in SHORTEST_PERIOD_DAYS and xc >= SHORTEST_PERIOD_DAYS[freq]:
        # a record date before the previous payment would strip two coupons at once (monthly, February)
        raise InvalidTermSheet(f"ex_coupon_days must be shorter than the coupon period ({SHORTEST_PERIOD_DAYS[freq]} days)")
    issue, maturity = _date(raw, "issue_date"), _date(raw, "maturity_date")
    if maturity <= issue:
        raise InvalidTermSheet("maturity_date must be after issue_date")
    if (maturity - issue).days > 366 * MAX_TENOR_YEARS:
        raise InvalidTermSheet(f"tenor longer than {MAX_TENOR_YEARS} years")
    holidays = raw.get("holidays", [])
    if not isinstance(holidays, list) or len(holidays) > 5000:
        raise InvalidTermSheet("holidays must be a list of at most 5000 ISO dates")
    try:
        hol = frozenset(date.fromisoformat(h) for h in holidays)
    except (TypeError, ValueError):
        raise InvalidTermSheet("holidays must be ISO date strings") from None
    if any(not MIN_DATE <= h <= MAX_DATE for h in hol):
        raise InvalidTermSheet(f"holidays must be between {MIN_DATE} and {MAX_DATE}")
    return BondSpec(
        bond_id=bond_id.strip(),
        face=_num(raw, "face", 1e-6, 1e12),
        coupon_rate=_num(raw, "coupon_rate", 0.0, 1.0),
        frequency=freq,
        issue_date=issue,
        maturity_date=maturity,
        day_count=dc,
        payment_convention=bdc,
        end_of_month=eom,
        settlement_days=sd,
        redemption_pct=_num(raw, "redemption_pct", 1.0, 1000.0) if "redemption_pct" in raw else 100.0,
        calendar=BusinessCalendar("Custom" if hol else "WeekendsOnly", hol),
        ex_coupon_days=xc,
    )


def bond_to_dict(b: BondSpec) -> dict[str, Any]:
    return {
        "bond_id": b.bond_id,
        "face": b.face,
        "coupon_rate": b.coupon_rate,
        "frequency": b.frequency,
        "issue_date": b.issue_date.isoformat(),
        "maturity_date": b.maturity_date.isoformat(),
        "day_count": b.day_count,
        "payment_convention": b.payment_convention.value,
        "end_of_month": b.end_of_month,
        "settlement_days": b.settlement_days,
        "redemption_pct": b.redemption_pct,
        "holidays": sorted(h.isoformat() for h in b.calendar.holidays),
        "ex_coupon_days": b.ex_coupon_days,
    }
