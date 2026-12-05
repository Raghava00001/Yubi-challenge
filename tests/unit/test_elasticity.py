import numpy as np
import pytest

from src.analytics.elasticity import MIN_OBS, demand_scenario, estimate_elasticity


def _data(e=-5.0, n=200, seed=0):
    rng = np.random.default_rng(seed)
    p = 100 * np.exp(rng.normal(0, 0.02, n))
    q = np.exp(10 + e * np.log(p / 100) + rng.normal(0, 0.03, n))
    return p.tolist(), q.tolist()


def test_recovers_known_elasticity_within_its_interval():
    est = estimate_elasticity(*_data())
    assert est.status == "OK" and est.ci95[0] <= -5.0 <= est.ci95[1] and est.p_value < 1e-6


@pytest.mark.parametrize(
    "prices,quantities,reason",
    [
        ([100.0] * 50, [1.0] * 50, "does not vary"),
        ([100.0, 101.0], [1.0, 2.0], "usable observations"),
        ([0.0] * 40 + [100.0] * 5, [1.0] * 45, "usable observations"),  # non-positive rows dropped
    ],
)
def test_not_estimable_instead_of_inventing_a_number(prices, quantities, reason):
    est = estimate_elasticity(prices, quantities)
    assert est.status == "NOT_ESTIMABLE" and reason in est.reason and est.elasticity is None


def test_collinear_controls_are_refused():
    p, q = _data(n=MIN_OBS + 10)
    est = estimate_elasticity(p, q, [[np.log(x)] for x in p])
    assert est.status == "NOT_ESTIMABLE" and "rank" in est.reason


def test_scenario_direction_and_interval():
    est = estimate_elasticity(*_data(e=-5.0))
    s = demand_scenario(est, -1.0)  # 1% cheaper
    assert s.demand_change_pct > 0 and s.demand_change_ci95[0] <= s.demand_change_pct <= s.demand_change_ci95[1]
    assert demand_scenario(estimate_elasticity([1.0], [1.0]), -1.0) is None
