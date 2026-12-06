"""Calculation trace for one valuation: every number on the dashboard can be followed back.

For each remaining flow: dates, amount, the stepwise discount time t, the discount
factor (1 + y/f)^(-f t), its present value and its share of the dirty price. The
contributions sum exactly (fsum) to the dirty price; that is invariant V4.
"""

from __future__ import annotations

import math
from datetime import date

from ..domain.instrument import bond_from_dict
from ..pricing.kernel import accrued_per100, flow_times, npv_from_yield, per100


def explain(request: dict, result: dict) -> dict:
    bond = bond_from_dict(request["bond"])
    settle = date.fromisoformat(result["settlement_date"])
    y, f = result["yield"], bond.frequency
    ft = flow_times(bond, settle)
    base = 1 + y / f
    rows = []
    dirty = result["dirty_price"]
    for cf, t, amt in zip(ft.flows, ft.times, ft.amounts, strict=True):
        df = base ** (-f * t)
        pv = per100(bond, amt * df)
        rows.append({
            "kind": "coupon (ex: paid to seller)" if cf.trading_ex(settle) else cf.kind,
            "accrual_start": cf.accrual_start.isoformat() if cf.accrual_start else "",
            "accrual_end": cf.accrual_end.isoformat() if cf.accrual_end else "",
            "payment_date": cf.payment_date.isoformat(),
            "amount_per100": per100(bond, amt),
            "t": t,
            "discount_factor": df,
            "pv_per100": pv,
            "share_pct": 100 * pv / dirty if dirty else 0.0,
        })  # fmt: skip
    curve_pts = []
    for bp in range(-300, 301, 25):
        y2 = y + bp * 1e-4
        if 1 + y2 / f > 0:
            curve_pts.append((y2, per100(bond, npv_from_yield(ft, y2, f)) - accrued_per100(bond, settle)))
    return {
        "formula": "P_dirty = sum_i CF_i * (1 + y/f)^(-f * t_i);  clean = dirty - accrued",
        "conventions": {
            "day_count": bond.day_count,
            "frequency": f,
            "payment_convention": bond.payment_convention.value,
            "end_of_month": bond.end_of_month,
            "calendar": f"{bond.calendar.name} ({len(bond.calendar.holidays)} holidays)",
            "settlement": f"T+{bond.settlement_days} business days",
        },
        "flows": rows,
        "sum_pv_per100": math.fsum(r["pv_per100"] for r in rows),
        "price_yield_curve": curve_pts,
    }
