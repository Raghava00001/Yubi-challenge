"""Cash-flow schedule generation.

Accrual dates are generated *backward from maturity* in whole coupon periods
(each date is maturity - k x tenor, computed from maturity every time so month-end
clamping never drifts). If issue does not fall on the grid, the first coupon is a
short front stub. Accrual dates stay unadjusted; payment dates are rolled with the
payment calendar and convention. This is the most common convention for fixed-rate
government and corporate bonds.

Each coupon carries its ICMA reference period. For a regular coupon that is its own
accrual period; for the front stub it is the notional full period ending on the
first coupon date (needed by ACT/ACT ICMA, harmless for the others).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from .dates import add_months, is_month_end
from .daycount import year_fraction
from .instrument import BondSpec


@dataclass(frozen=True, slots=True)
class CashFlow:
    accrual_start: date | None  # None for the redemption flow
    accrual_end: date | None
    payment_date: date
    amount: float
    ref_start: date | None
    ref_end: date | None
    kind: str  # "coupon" | "redemption"
    ex_date: date | None = None  # first settlement date that no longer receives this coupon

    @property
    def is_coupon(self) -> bool:
        return self.kind == "coupon"

    def trading_ex(self, settle: date) -> bool:
        """True if a buyer settling on `settle` does not receive this coupon (QuantLib tradingExCoupon)."""
        return self.ex_date is not None and self.ex_date <= settle


def accrual_dates(bond: BondSpec) -> tuple[list[date], bool]:
    """Return (dates from issue to maturity, first_period_regular)."""
    eom = bond.end_of_month and is_month_end(bond.maturity_date)
    dates = [bond.maturity_date]
    k = 1
    while True:
        d = add_months(bond.maturity_date, -k * bond.tenor_months, end_of_month=eom)
        if d < bond.issue_date:
            break
        if d != dates[-1]:
            dates.append(d)
        k += 1
    regular_first = dates[-1] == bond.issue_date
    if not regular_first:
        dates.append(bond.issue_date)  # short front stub
    dates.reverse()
    return dates, regular_first


@lru_cache(maxsize=8192)
def cash_flows(bond: BondSpec) -> tuple[CashFlow, ...]:
    """All contractual flows, ordered by payment date. Cached: schedules are pure functions of the spec."""
    dates, regular_first = accrual_dates(bond)
    flows: list[CashFlow] = []
    for i in range(1, len(dates)):
        start, end = dates[i - 1], dates[i]
        if i == 1 and not regular_first:
            # notional full period ending on the first coupon date; honours the EOM rule
            ref_start, ref_end = add_months(end, -bond.tenor_months, bond.end_of_month), end
        else:
            ref_start, ref_end = start, end
        amount = bond.face * bond.coupon_rate * year_fraction(bond.day_count, start, end, ref_start, ref_end)
        pay = bond.calendar.adjust(end, bond.payment_convention)
        ex = pay - timedelta(days=bond.ex_coupon_days) if bond.ex_coupon_days else None
        flows.append(CashFlow(start, end, pay, amount, ref_start, ref_end, "coupon", ex))
    redemption_pay = bond.calendar.adjust(bond.maturity_date, bond.payment_convention)
    flows.append(CashFlow(None, None, redemption_pay, bond.face * bond.redemption_pct / 100.0, None, None, "redemption"))
    return tuple(flows)


@lru_cache(maxsize=16384)
def cash_flows_after(bond: BondSpec, settle: date) -> tuple[CashFlow, ...]:
    """The flows paying after `settle`: equal to the matching subset of `cash_flows(bond)`.

    Built backward from maturity and stopped at the first period that pays on or before
    `settle`. That is exact, not an approximation: every period's dates depend only on
    maturity and its index (not on the periods before it), and all four payment conventions
    are monotone, so once one period pays on or before settlement every earlier one does too.
    Skipping the already-paid coupons was 30-40% of the schedule cost (profiled); a property
    test checks equality with the full schedule over random bonds, calendars and dates.
    """
    eom = bond.end_of_month and is_month_end(bond.maturity_date)
    redemption_pay = bond.calendar.adjust(bond.maturity_date, bond.payment_convention)
    out: list[CashFlow] = []
    if redemption_pay > settle:
        out.append(CashFlow(None, None, redemption_pay, bond.face * bond.redemption_pct / 100.0, None, None, "redemption"))
    end, k = bond.maturity_date, 1
    while end > bond.issue_date:
        start = add_months(bond.maturity_date, -k * bond.tenor_months, end_of_month=eom)
        k += 1
        if start == end:  # month-end clamping can repeat a date; the full schedule skips it too
            continue
        stub = start < bond.issue_date
        if stub:
            start = bond.issue_date
            ref_start, ref_end = add_months(end, -bond.tenor_months, bond.end_of_month), end
        else:
            ref_start, ref_end = start, end
        pay = bond.calendar.adjust(end, bond.payment_convention)
        if pay <= settle:
            break
        amount = bond.face * bond.coupon_rate * year_fraction(bond.day_count, start, end, ref_start, ref_end)
        ex = pay - timedelta(days=bond.ex_coupon_days) if bond.ex_coupon_days else None
        out.append(CashFlow(start, end, pay, amount, ref_start, ref_end, "coupon", ex))
        end = start
    coupons = [cf for cf in out if cf.is_coupon][::-1]
    return tuple(coupons + [cf for cf in out if not cf.is_coupon])


def settlement_date(bond: BondSpec, trade_date: date) -> date:
    return bond.calendar.advance_business_days(trade_date, bond.settlement_days)


def accrued_amount(bond: BondSpec, settle: date) -> float:
    """Accrued interest at settlement on the coupon that pays next (0 before its accrual starts).

    Inside an ex-coupon window the seller keeps the coupon, so accrued is *negative*: minus the
    interest from settlement to the end of the period (same rule as QuantLib's FixedRateCoupon).
    """
    flows = cash_flows_after(bond, settle)
    nxt = flows[0] if flows else None
    if nxt is None:
        return 0.0
    total = 0.0
    for cf in flows:
        if cf.payment_date != nxt.payment_date or not cf.is_coupon:
            continue
        assert cf.accrual_start is not None and cf.accrual_end is not None
        if settle <= cf.accrual_start or settle > cf.payment_date:
            continue
        rate = bond.face * bond.coupon_rate
        if cf.trading_ex(settle):
            total -= rate * year_fraction(bond.day_count, settle, max(settle, cf.accrual_end), cf.ref_start, cf.ref_end)
        else:
            end = min(settle, cf.accrual_end)
            total += rate * year_fraction(bond.day_count, cf.accrual_start, end, cf.ref_start, cf.ref_end)
    return total
