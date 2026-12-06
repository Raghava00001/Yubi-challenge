from datetime import UTC, date

from src.domain.schedule import accrual_dates, accrued_amount, cash_flows, settlement_date
from tests.conftest import bond


def test_regular_semiannual_schedule():
    b = bond()
    dates, regular = accrual_dates(b)
    assert regular and dates[0] == date(2020, 1, 15) and dates[-1] == date(2030, 1, 15) and len(dates) == 21
    flows = cash_flows(b)
    assert [f.amount for f in flows[:-1]] == [3.0] * 20  # 30/360: every regular coupon is exactly rate/f
    assert flows[-1].kind == "redemption" and flows[-1].amount == 100.0


def test_end_of_month_rule_keeps_month_ends():
    b = bond(issue_date="2020-02-29", maturity_date="2025-08-31", end_of_month=True)
    dates, _ = accrual_dates(b)
    assert all(d.day in (28, 29, 31, 30) for d in dates[1:])
    assert date(2025, 2, 28) in dates and date(2024, 2, 29) in dates and date(2024, 8, 31) in dates


def test_without_eom_rule_days_are_clamped_not_moved():
    b = bond(issue_date="2020-02-29", maturity_date="2025-08-31", end_of_month=False)
    dates, _ = accrual_dates(b)
    assert date(2025, 2, 28) in dates and date(2024, 8, 31) in dates and date(2024, 2, 29) in dates


def test_short_front_stub_and_reference_period():
    b = bond(issue_date="2020-03-01", maturity_date="2025-01-15")
    dates, regular = accrual_dates(b)
    assert not regular and dates[0] == date(2020, 3, 1) and dates[1] == date(2020, 7, 15)
    first = cash_flows(b)[0]
    assert first.ref_start == date(2020, 1, 15) and first.ref_end == date(2020, 7, 15)
    assert 0 < first.amount < 3.0  # a short stub pays less than a full coupon


def test_payment_dates_roll_but_accrual_dates_do_not():
    # 2028-01-15 is a Saturday
    b = bond(payment_convention="Following")
    cf = next(c for c in cash_flows(b) if c.accrual_end == date(2028, 1, 15))
    assert cf.payment_date == date(2028, 1, 17) and cf.amount == 3.0


def test_holidays_and_modified_following():
    b = bond(payment_convention="ModifiedFollowing", holidays=["2029-01-15"])
    cf = next(c for c in cash_flows(b) if c.accrual_end == date(2029, 1, 15))
    assert cf.payment_date == date(2029, 1, 16)


def test_settlement_counts_business_days_from_the_trade_date():
    b = bond(settlement_days=1)
    assert settlement_date(b, date(2024, 1, 13)) == date(2024, 1, 15)  # Saturday + 1 bd = Monday
    assert settlement_date(b, date(2024, 1, 12)) == date(2024, 1, 15)  # Friday + 1 bd = Monday


def test_accrued_is_zero_on_coupon_date_and_full_just_before():
    b = bond()
    assert accrued_amount(b, date(2024, 1, 15)) == 0.0
    assert accrued_amount(b, date(2024, 7, 14)) == 3.0 * 179 / 180


def test_truncated_schedule_equals_the_full_one():
    """cash_flows_after (the fast path) must give exactly the full schedule's future flows,
    for every payment convention, dense holiday runs, stubs and EOM bonds."""
    import random
    from datetime import timedelta

    from src.app.generator import random_bond
    from src.domain.instrument import bond_from_dict
    from src.domain.schedule import cash_flows, cash_flows_after

    rng = random.Random(11)
    pairs = 0
    for i in range(1500):
        val = date(1995, 1, 1) + timedelta(days=rng.randrange(12000))
        s = random_bond(rng, i, val)
        s["payment_convention"] = rng.choice(["Unadjusted", "Following", "ModifiedFollowing", "Preceding"])
        if rng.random() < 0.3:
            base = date.fromisoformat(s["issue_date"])
            runs = [base + timedelta(days=rng.randrange(15000) + j) for _ in range(40) for j in range(rng.choice([1, 3, 9]))]
            s["holidays"] = sorted({d.isoformat() for d in runs})
        b = bond_from_dict(s)
        full = cash_flows(b)
        for _ in range(4):
            st = b.issue_date + timedelta(days=rng.randrange((b.maturity_date - b.issue_date).days + 30))
            assert cash_flows_after(b, st) == tuple(cf for cf in full if cf.payment_date > st), (s, st)
            pairs += 1
    assert pairs == 6000


def test_r4_recheck_starts_from_empty_caches():
    from datetime import datetime

    from src.app.pipeline import _clear_caches
    from src.domain.schedule import cash_flows, cash_flows_after
    from src.market.curve import MarketSnapshot, ZeroCurve
    from src.market.providers import OK, MarketData
    from src.pricing.kernel import flow_times

    curve = ZeroCurve(date(2024, 1, 15), (0.0, 30.0), (0.05, 0.05))
    curve.df(date(2025, 1, 15))
    md = MarketData(OK, MarketSnapshot("s", "primary", datetime(2024, 1, 15, tzinfo=UTC), curve, "x"))
    b = bond()
    flow_times(b, date(2024, 1, 17))
    _clear_caches(md)
    assert not curve._df_cache
    assert cash_flows.cache_info().currsize == cash_flows_after.cache_info().currsize == flow_times.cache_info().currsize == 0
