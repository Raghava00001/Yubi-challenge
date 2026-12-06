"""Test the tester: feed the invariant checker deliberately wrong numbers; each must be caught.

A checker that always says "all hold" would pass every other test in this suite.
"""

from dataclasses import replace
from datetime import date

import pytest

from src.domain import schedule
from src.pricing import kernel as K
from src.verify.invariants import check_valuation
from tests.conftest import bond

ST = date(2024, 3, 1)


def _good():
    b = bond(day_count="ACT/ACT ICMA")
    ft = K.flow_times(b, ST)
    y = 0.05
    acc = K.accrued_per100(b, ST)
    dirty = K.dirty_price(b, ST, y)
    return b, ST, ft, y, dirty - acc, dirty, acc


def test_correct_valuation_passes():
    assert check_valuation(*_good()) == []


@pytest.mark.parametrize(
    "tamper,code",
    [
        (lambda v: (*v[:4], v[4] + 0.01, *v[5:]), "V3"),  # clean price off by a cent
        (lambda v: (*v[:5], v[5] + 0.01, v[6] + 0.01), "V4"),  # dirty and accrued shifted: V3 holds, V4 doesn't
        (lambda v: (*v[:4], v[4] + 1.0 + v[6], v[5], -1.0), "V6"),  # negative accrued (V3 kept consistent)
    ],
)
def test_wrong_numbers_are_caught(tamper, code):
    out = check_valuation(*tamper(_good()))
    assert any(x.startswith(code) for x in out), out


def test_non_monotone_price_is_caught():
    b, _st, ft, y, clean, dirty, acc = _good()
    flipped = replace(ft, amounts=tuple(-a for a in ft.amounts))  # negative flows break the V5 premise
    out = check_valuation(b, ST, flipped, y, clean, dirty, acc)
    assert not any(x.startswith("V5") for x in out)  # V5 does not apply to negative flows: must not misfire


def test_solver_residual_is_checked():
    b, _st, ft, y, clean, dirty, acc = _good()
    out = check_valuation(b, ST, ft, y, clean, dirty, acc, quoted_clean=clean + 0.5)
    assert any(x.startswith("V7") for x in out)


def test_corrupted_schedule_is_caught(monkeypatch):
    b, _st, ft, y, clean, dirty, acc = _good()
    real = schedule.cash_flows_after(b, ST)
    gap = list(real)
    gap[3] = replace(gap[3], accrual_start=date(1999, 1, 1))  # non-contiguous accrual
    gap[-1] = replace(gap[-1], amount=99.0)  # wrong redemption
    monkeypatch.setattr("src.verify.invariants.cash_flows_after", lambda _b, _s: tuple(gap))
    out = check_valuation(b, ST, ft, y, clean, dirty, acc)
    assert any(x.startswith("V1") for x in out) and any(x.startswith("V2") for x in out)


def test_flow_after_maturity_and_decreasing_dates_are_caught(monkeypatch):
    b, _st, ft, y, clean, dirty, acc = _good()
    real = list(schedule.cash_flows_after(b, ST))
    real[2], real[3] = real[3], real[2]  # payment dates out of order
    real.append(replace(real[-1], payment_date=date(2040, 1, 1)))  # paid after maturity
    monkeypatch.setattr("src.verify.invariants.cash_flows_after", lambda _b, _s: tuple(real))
    out = " ".join(check_valuation(b, ST, ft, y, clean, dirty, acc))
    assert "payment dates decrease" in out and "after maturity" in out


def test_missing_front_coupon_is_caught(monkeypatch):
    """V1 checks the flows actually used: dropping the coupon the buyer is owed next must fail."""
    b, _st, ft, y, clean, dirty, acc = _good()
    real = schedule.cash_flows_after(b, ST)
    monkeypatch.setattr("src.verify.invariants.cash_flows_after", lambda _b, _s: tuple(real[1:]))
    out = " ".join(check_valuation(b, ST, ft, y, clean, dirty, acc))
    assert "V1" in out
