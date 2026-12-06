"""Differential verification against QuantLib, run on a sample of every batch.

QuantLib is an independent, widely used C++ implementation of the same conventions.
For each sampled OK valuation, the bond is rebuilt in QuantLib and its clean price,
accrued interest, modified duration and convexity are recomputed at our yield, plus
the curve price if one was produced. The report shows the maximum absolute
difference per measure.

QuantLib is optional at runtime: if it cannot be imported, parity is reported as
SKIPPED (never as passed), and the engine itself does not depend on it.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ..domain.instrument import BondSpec, bond_from_dict
from ..market.curve import ZeroCurve

try:
    import QuantLib as ql  # type: ignore[import-not-found]

    AVAILABLE = True
except Exception:  # pragma: no cover - exercised only where QuantLib is missing
    ql = None
    AVAILABLE = False


def _qd(d: date) -> Any:
    return ql.Date(d.day, d.month, d.year)


def _dc(name: str) -> Any:
    return {
        "ACT/360": ql.Actual360(),
        "ACT/365F": ql.Actual365Fixed(),
        "30/360 BB": ql.Thirty360(ql.Thirty360.BondBasis),
        "30/360 US": ql.Thirty360(ql.Thirty360.USA),
        "30E/360": ql.Thirty360(ql.Thirty360.European),
        "ACT/ACT ISDA": ql.ActualActual(ql.ActualActual.ISDA),
        "ACT/ACT ICMA": ql.ActualActual(ql.ActualActual.ISMA),
    }[name]


_FREQ = {1: "Annual", 2: "Semiannual", 4: "Quarterly", 12: "Monthly"}
_BDC = {"Unadjusted": "Unadjusted", "Following": "Following", "ModifiedFollowing": "ModifiedFollowing",
        "Preceding": "Preceding"}  # fmt: skip


def ql_bond(b: BondSpec) -> Any:
    cal = ql.BespokeCalendar("p")
    cal.addWeekend(ql.Saturday)
    cal.addWeekend(ql.Sunday)
    for h in b.calendar.holidays:
        cal.addHoliday(_qd(h))
    sched = ql.Schedule(_qd(b.issue_date), _qd(b.maturity_date), ql.Period(getattr(ql, _FREQ[b.frequency])),
                        ql.NullCalendar(), ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, b.end_of_month)  # fmt: skip
    return ql.FixedRateBond(b.settlement_days, b.face, sched, [b.coupon_rate], _dc(b.day_count),
                            getattr(ql, _BDC[b.payment_convention.value]), b.redemption_pct, _qd(b.issue_date), cal,
                            ql.Period(b.ex_coupon_days, ql.Days), ql.NullCalendar(), ql.Unadjusted, False)  # fmt: skip


def check(request: dict, result: dict, curve: ZeroCurve | None) -> dict[str, float]:
    """Absolute differences (ours - QuantLib) for one OK valuation."""
    b = bond_from_dict(request["bond"])
    qb = ql_bond(b)
    st = _qd(date.fromisoformat(result["settlement_date"]))
    dc, f, y = _dc(b.day_count), getattr(ql, _FREQ[b.frequency]), result["yield"]
    out = {
        "clean_price": abs(result["clean_price"] - ql.BondFunctions.cleanPrice(qb, y, dc, ql.Compounded, f, st)),
        "accrued": abs(result["accrued"] - ql.BondFunctions.accruedAmount(qb, st)),
        "modified_duration": abs(
            result["modified_duration"] - ql.BondFunctions.duration(qb, y, dc, ql.Compounded, f, ql.Duration.Modified, st)
        ),
        "convexity": abs(result["convexity"] - ql.BondFunctions.convexity(qb, y, dc, ql.Compounded, f, st)),
    }
    cb = result.get("curve", {})
    if curve is not None and "dirty" in cb:
        ql.Settings.instance().evaluationDate = _qd(curve.valuation_date)
        # pillar times are exact day counts / 365, so the pillar dates are recovered exactly
        dates = [_qd(curve.valuation_date + timedelta(days=round(t * 365))) for t in curve.times]
        zc = ql.ZeroCurve(dates, list(curve.rates), ql.Actual365Fixed(), ql.NullCalendar(), ql.Linear(), ql.Continuous)
        out["curve_dirty"] = abs(cb["dirty"] - ql.BondFunctions.dirtyPrice(qb, zc, st))
    return out


__all__ = ["AVAILABLE", "check", "ql_bond"]
