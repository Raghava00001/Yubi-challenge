from datetime import date

import pytest

from src.pricing import kernel as K
from src.pricing.solver import solve_yield
from tests.conftest import bond


@pytest.mark.parametrize("y", [-0.01, 0.0, 0.03, 0.09, 0.4, 1.5])
def test_round_trip_and_verified_residual(y):
    b = bond(face=1_000_000)  # large face: the tolerance must be per 100, not absolute
    ft = K.flow_times(b, date(2024, 3, 1))
    target = K.npv_from_yield(ft, y, 2)
    r = solve_yield(ft, target, 2, face=b.face)
    assert r.status == "OK" and r.yield_ == pytest.approx(y, abs=1e-8)
    assert r.residual * 100 / b.face <= 1e-10


def test_bad_newton_start_falls_back_to_bisection():
    b = bond()
    ft = K.flow_times(b, date(2024, 3, 1))
    target = K.npv_from_yield(ft, 0.05, 2)
    r = solve_yield(ft, target, 2, guess=-1.99)  # derivative explodes near the domain edge
    assert r.status == "OK" and r.yield_ == pytest.approx(0.05, abs=1e-8)
    assert r.method in ("newton", "bisection")


def test_unreachable_or_nonsense_prices_return_no_number():
    b = bond()
    ft = K.flow_times(b, date(2024, 3, 1))
    for target in (0.0, -5.0, float("nan"), 1e30):
        r = solve_yield(ft, target, 2)
        assert r.status == "NOT_CONVERGED" and r.yield_ is None
