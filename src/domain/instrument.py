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

    @property
    def tenor_months(self) -> int:
        return 12 // self.frequency


def _date(raw: dict, key: str) -> date:
    v = raw.get(key)
    if not isinstance(v, str):
        raise InvalidTermSheet(f"{key} must be an ISO date string")
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise InvalidTermSheet(f"{key} is not a valid ISO date") from None


def _num(raw: dict, key: str, lo: float, hi: float) -> float:
    v = raw.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise InvalidTermSheet(f"{key} must be a number in [{lo}, {hi}]")
    return float(v)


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
    if isinstance(freq, bool) or freq not in FREQUENCIES:
        raise InvalidTermSheet(f"frequency must be one of {sorted(FREQUENCIES)}")
    dc = raw["day_count"]
    if dc not in REGISTRY:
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
    }
