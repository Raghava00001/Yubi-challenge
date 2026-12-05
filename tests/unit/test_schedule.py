from datetime import date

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
