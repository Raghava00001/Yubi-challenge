"""Ex-coupon (record-date) periods, checked against QuantLib's exCouponPeriod.

A buyer settling on or after (payment date - N days) does not receive that coupon: it
is dropped from the buyer's flows, and accrued interest turns negative (the seller is
paid the whole coupon, so the buyer is compensated for the days after settlement).
"""

from datetime import date, timedelta

import pytest

from src.app.valuation import value_request
from src.domain.daycount import REGISTRY
from src.domain.instrument import InvalidTermSheet, bond_from_dict
from src.domain.schedule import accrued_amount, cash_flows
from src.market.curve import ZeroCurve
from src.pricing.curve_pricing import curve_dirty_price
from src.verify import parity
from tests.conftest import request, spec

COUPON = date(2024, 7, 15)  # semiannual 15 Jan / 15 Jul bond, 6%


def priced(trade: date, xc: int, **kw) -> dict:
    res = value_request(request(trade_date=trade.isoformat(), ex_coupon_days=xc, **kw), None)
    assert res["status"] == "OK", res
    return res


def test_boundary_day_by_day():
    """Cum-coupon the day before the ex-date, ex-coupon from the ex-date until payment."""
    xc = 10  # ex-date Fri 5 Jul 2024, so the day before is a business day too
    ex_date = COUPON - timedelta(days=xc)
    cum = priced(ex_date - timedelta(days=1), xc)
    ex = priced(ex_date, xc)
    assert cum["accrued"] > 0 > ex["accrued"]
    # 30/360: 10 days of a 3.00 coupon remain -> accrued = -3 * 10/180
    assert ex["accrued"] == pytest.approx(-3.0 * 10 / 180, abs=1e-12)
    # dirty price drops by roughly the coupon across the boundary (the coupon leaves the buyer's flows)
    # (3.00 discounted ~10 days, less one day of carry: ~2.98)
    assert cum["dirty_price"] - ex["dirty_price"] == pytest.approx(3.0, abs=0.05)
    # on the payment date itself that coupon is gone for everyone; accrued restarts at 0
    assert priced(COUPON, xc)["accrued"] == pytest.approx(0.0, abs=1e-12)


def test_zero_days_means_no_ex_period():
    b = bond_from_dict(spec(ex_coupon_days=0))
    assert all(cf.ex_date is None for cf in cash_flows(b))
    assert accrued_amount(b, COUPON - timedelta(days=1)) > 0


@pytest.mark.parametrize("bad", [-1, 32, 7.0, True, "7", None])
def test_invalid_ex_coupon_days_rejected(bad):
    with pytest.raises(InvalidTermSheet, match="ex_coupon_days"):
        bond_from_dict(spec(ex_coupon_days=bad))


def test_curve_price_excludes_the_ex_coupon():
    curve = ZeroCurve(date(2024, 1, 1), (0.1, 30.0), (0.05, 0.05))
    with_ex = bond_from_dict(spec(ex_coupon_days=10))
    without = bond_from_dict(spec())
    settle = COUPON - timedelta(days=5)
    gap = curve_dirty_price(without, settle, curve) - curve_dirty_price(with_ex, settle, curve)
    assert gap == pytest.approx(3.0 * curve.df(COUPON) / curve.df(settle), abs=1e-12)


@pytest.mark.skipif(not parity.AVAILABLE, reason="QuantLib not installed")
@pytest.mark.parametrize("day_count", sorted(REGISTRY))
@pytest.mark.parametrize("frequency", [1, 2, 4, 12])
def test_matches_quantlib_inside_and_around_the_window(day_count, frequency):
    worst = 0.0
    curve = ZeroCurve(date(2023, 1, 1), (0.0, 3650 / 365), (0.03, 0.055))  # as snapshots: first pillar at t=0
    for xc in (1, 7, 15):
        for offset in range(-xc - 2, 2):  # from just before the ex-date to just after payment
            trade = COUPON + timedelta(days=offset)
            req = request(trade_date=trade.isoformat(), ex_coupon_days=xc, day_count=day_count, frequency=frequency,
                          payment_convention="Following", issue_date="2019-10-31", end_of_month=True)  # fmt: skip
            res = value_request(req, None)
            assert res["status"] == "OK", res
            settle = date.fromisoformat(res["settlement_date"])
            res["curve"] = {"dirty": curve_dirty_price(bond_from_dict(req["bond"]), settle, curve)}
            worst = max(worst, *parity.check(req, res, curve).values())
    assert worst < 1e-9, worst
