import copy

import pytest
from hypothesis import settings

from src.domain.instrument import bond_from_dict

settings.register_profile("default", database=None, deadline=None)
settings.load_profile("default")

BASE = {
    "bond_id": "T-1",
    "face": 100,
    "coupon_rate": 0.06,
    "frequency": 2,
    "issue_date": "2020-01-15",
    "maturity_date": "2030-01-15",
    "day_count": "30/360 BB",
    "payment_convention": "Unadjusted",
    "end_of_month": False,
    "settlement_days": 0,
}


def spec(**kw):
    d = copy.deepcopy(BASE)
    d.update(kw)
    return d


def bond(**kw):
    return bond_from_dict(spec(**kw))


def request(quote_type="yield", value=0.06, trade_date="2024-01-15", rid="R-1", **kw):
    return {
        "request_id": rid,
        "trade_date": trade_date,
        "quote": {"type": quote_type, "value": value},
        "bond": spec(**kw),
    }


@pytest.fixture
def make_bond():
    return bond
