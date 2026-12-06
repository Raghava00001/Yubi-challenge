"""Pricing kernel: closed-form golden cases, analytic derivatives, presentation rounding."""

from datetime import date

import pytest

from src.pricing import kernel as K
from tests.conftest import bond


def test_par_bond_on_a_coupon_date_prices_at_par():
    b = bond()
    assert K.clean_price(b, date(2024, 1, 15), 0.06) == pytest.approx(100.0, abs=1e-12)


def test_zero_coupon_closed_form():
    b = bond(coupon_rate=0.0, frequency=1, issue_date="2020-01-15", maturity_date="2030-01-15", day_count="ACT/ACT ICMA")
    st = date(2025, 1, 15)
    assert K.dirty_price(b, st, 0.07) == pytest.approx(100 / 1.07**5, rel=1e-14)
    r = K.risk_measures(b, st, 0.07)
    assert r.macaulay_duration == pytest.approx(5.0, abs=1e-12)  # a zero's Macaulay duration is its maturity


def test_clean_plus_accrued_is_dirty():
    b = bond(day_count="ACT/ACT ICMA")
    st = date(2024, 4, 3)
    assert K.clean_price(b, st, 0.05) + K.accrued_per100(b, st) == pytest.approx(K.dirty_price(b, st, 0.05), abs=1e-12)


def test_analytic_derivatives_match_finite_differences():
    b = bond(day_count="ACT/365F", frequency=4)
    ft = K.flow_times(b, date(2024, 2, 20))
    y, h = 0.055, 1e-6
    p, d1, d2 = K.npv_and_derivatives(ft, y, 4)
    up, dn = K.npv_from_yield(ft, y + h, 4), K.npv_from_yield(ft, y - h, 4)
    assert d1 == pytest.approx((up - dn) / (2 * h), rel=1e-7)
    assert d2 == pytest.approx((up - 2 * p + dn) / h**2, rel=1e-3)


def test_yield_outside_domain_is_refused():
    b = bond()
    with pytest.raises(ValueError):
        K.dirty_price(b, date(2024, 1, 15), -2.0)  # 1 + y/f <= 0


def test_presentation_rounding_is_bankers_on_exact_value():
    # exactly representable ties round to even
    assert K.present(2.5, 0) == "2" and K.present(3.5, 0) == "4"
    assert K.present(0.125, 2) == "0.12" and K.present(0.375, 2) == "0.38"


def test_dashboard_numbers_use_presentation_rounding():
    from src.app.report import _f

    assert _f(2.5, 0) == "2" and _f(3.5, 0) == "4"  # banker's rounding via kernel.present
    assert _f(1234567.891, 2) == "1,234,567.89" and _f(None) == "–" and _f(float("nan")) == "nan"
