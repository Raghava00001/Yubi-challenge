"""Per-valuation invariants, checked on every result before it is released.

A valuation that fails any check is returned as INVARIANT_VIOLATION with its numbers
withheld. A wrong price is worse than no price.

Each invariant states the assumptions under which it applies:

V1 schedule       the flows used for this settlement are contiguous accrual periods ending
                  at maturity, with none missing at the front (the first starts at issue,
                  or the period before it was already paid by settlement); payment dates
                  never decrease, and no flow is paid after the adjusted maturity
V2 redemption     exactly one redemption flow, at maturity, equal to face x redemption%
V3 clean/dirty    clean + accrued = dirty (to 1e-9 per 100)
V4 reconcile      dirty price = sum of the per-flow discounted contributions, recomputed
                  independently from the step factors (to 1e-9 per 100)
V5 monotone       P(y - 1bp) > P(y) > P(y + 1bp). Applies when every remaining flow
                  is >= 0 and at least one is > 0; then dP/dy < 0 on the whole domain
                  (including negative yields)
V6 accrued range  0 <= accrued <= the next coupon (per 100). Applies to coupons >= 0
V7 solver         when a yield was solved from a price, re-pricing at it reproduces the
                  quoted clean price within tolerance
"""

from __future__ import annotations

import math
from datetime import date
from itertools import pairwise

from ..domain.instrument import BondSpec
from ..domain.schedule import cash_flows_after
from ..pricing.kernel import FlowTimes, accrued_per100, dirty_price, npv_from_yield, per100

TOL = 1e-9


def check_valuation(
    bond: BondSpec,
    settle: date,
    ft: FlowTimes,
    y: float,
    clean: float,
    dirty: float,
    accrued: float,
    quoted_clean: float | None = None,
    solver_tol: float = 1e-10,
) -> list[str]:
    """Return the list of violated invariants (empty = all hold)."""
    bad: list[str] = []
    flows = cash_flows_after(bond, settle)  # exactly the flows the price was built from
    coupons = [cf for cf in flows if cf.is_coupon]
    redemptions = [cf for cf in flows if not cf.is_coupon]
    adj_maturity = bond.calendar.adjust(bond.maturity_date, bond.payment_convention)

    # V1
    if coupons:
        first = coupons[0].accrual_start
        assert first is not None
        none_missing = first == bond.issue_date or bond.calendar.adjust(first, bond.payment_convention) <= settle
        ends_ok = coupons[-1].accrual_end == bond.maturity_date
        contiguous = all(a.accrual_end == b.accrual_start for a, b in pairwise(coupons))
        increasing = all(c.accrual_start < c.accrual_end for c in coupons)  # type: ignore[operator]
        if not (none_missing and ends_ok and contiguous and increasing):
            bad.append("V1 schedule: owed accrual periods not contiguous through maturity")
    if any(b.payment_date < a.payment_date for a, b in pairwise(flows)):
        bad.append("V1 schedule: payment dates decrease")
    if any(cf.payment_date > adj_maturity for cf in flows):
        bad.append("V1 schedule: flow paid after maturity")
    # V2
    want = bond.face * bond.redemption_pct / 100.0
    if len(redemptions) != 1 or redemptions[0].payment_date != adj_maturity or redemptions[0].amount != want:
        bad.append("V2 redemption: missing, duplicated or wrong amount/date")
    # V3
    if abs(clean + accrued - dirty) > TOL:
        bad.append("V3 clean + accrued != dirty")
    # V4: independent recomputation from step factors
    base = 1.0 + y / bond.frequency
    disc, parts, prev_t = 1.0, [], 0.0
    for c, t in zip(ft.amounts, ft.times, strict=True):
        disc *= base ** (-bond.frequency * (t - prev_t))
        prev_t = t
        parts.append(c * disc)
    if abs(per100(bond, math.fsum(parts)) - dirty) > max(TOL, 1e-12 * abs(dirty)):
        bad.append("V4 dirty price does not reconcile with discounted flows")
    # V5
    if ft.amounts and all(a >= 0 for a in ft.amounts) and any(a > 0 for a in ft.amounts):
        h = 1e-4
        try:
            up = per100(bond, npv_from_yield(ft, y + h, bond.frequency))
            dn = per100(bond, npv_from_yield(ft, y - h, bond.frequency))
            if not dn > dirty > up:
                bad.append("V5 price not strictly decreasing in yield")
        except ValueError:
            pass  # y - 1bp outside the domain: the invariant does not apply there
    # V6
    nxt = next((cf for cf in coupons if cf.payment_date > settle), None)
    cap = per100(bond, nxt.amount) if nxt else 0.0
    floor = -cap if nxt is not None and nxt.trading_ex(settle) else 0.0  # ex-coupon: accrued is negative
    if bond.coupon_rate >= 0 and not (floor - TOL <= accrued <= (0.0 if floor else cap) + TOL):
        bad.append("V6 accrued outside [0, next coupon] (or [-next coupon, 0] ex-coupon)")
    # V7
    if quoted_clean is not None:
        repriced = dirty_price(bond, settle, y) - accrued_per100(bond, settle)
        if abs(repriced - quoted_clean) > solver_tol * 10:
            bad.append("V7 solved yield does not reproduce the quoted price")
    return bad
