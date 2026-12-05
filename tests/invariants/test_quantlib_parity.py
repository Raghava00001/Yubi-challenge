"""Differential testing against QuantLib (an independent C++ implementation).

Random bonds across every supported convention, frequency, stub, month-end and
holiday combination. Our numbers must match to 1e-9 per 100 face.
"""

import random
from datetime import date, timedelta

import pytest

from src.app.generator import random_bond
from src.app.valuation import value_request
from src.verify import parity

pytestmark = pytest.mark.skipif(not parity.AVAILABLE, reason="QuantLib not installed")


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_prices_risk_and_accrued_match_quantlib(seed):
    rng = random.Random(seed)
    worst: dict[str, float] = {}
    n = 0
    for i in range(500):
        val = date(2001, 1, 1) + timedelta(days=rng.randrange(9000))
        spec = random_bond(rng, i, val)
        req = {"request_id": f"P{i}", "trade_date": val.isoformat(), "bond": spec,
               "quote": {"type": "yield", "value": rng.choice([-0.004, 0.0, 0.02, 0.065, 0.12, 0.45])}}  # fmt: skip
        res = value_request(req, None)
        if res["status"] != "OK":
            continue
        for k, v in parity.check(req, res, None).items():
            worst[k] = max(worst.get(k, 0.0), v)
        n += 1
    assert n > 400
    assert all(v < 1e-9 for v in worst.values()), worst
