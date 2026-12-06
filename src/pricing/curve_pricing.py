"""Fair value from a discount curve, and the rich/cheap spread against a quoted yield.

    P_dirty(curve) = sum_i CF_i * DF(t_pay_i) / DF(t_settle) * 100 / face

Discounting to settlement (not to the curve date) makes the curve price comparable
with a quoted price for the same settlement.
"""

from __future__ import annotations

import math
from datetime import date

from ..domain.instrument import BondSpec
from ..market.curve import ZeroCurve
from .kernel import flow_times, per100


class CurveDoesNotCover(ValueError):
    pass


def curve_dirty_price(bond: BondSpec, settle: date, curve: ZeroCurve) -> float:
    ft = flow_times(bond, settle)
    if settle < curve.valuation_date:
        raise CurveDoesNotCover("settlement before curve date")
    last = max((cf.payment_date for cf in ft.flows), default=settle)
    if curve.time(last) > curve.max_time + 1e-12:
        raise CurveDoesNotCover(f"last cash flow {last} beyond the curve's last pillar")
    df_settle = curve.df(settle)
    pv = math.fsum(a * curve.df(cf.payment_date) for cf, a in zip(ft.flows, ft.amounts, strict=True) if a)
    return per100(bond, pv / df_settle)
