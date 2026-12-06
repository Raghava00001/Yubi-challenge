"""Edge cases from the brief: leap years, month ends, Feb 29, stubs, zeros, negative and extreme
yields, very short maturity, maturity on settlement, unsupported conventions, hostile requests."""

import json

import pytest

from src.app.pipeline import _one
from src.app.valuation import value_request
from tests.conftest import request


def ok(r):
    res = value_request(r, None)
    assert res["status"] == "OK", res
    return res


def test_feb29_maturity_with_eom():
    ok(request(issue_date="2020-02-29", maturity_date="2028-02-29", end_of_month=True, trade_date="2024-03-01"))


def test_month_end_maturity_without_eom():
    ok(request(issue_date="2021-08-31", maturity_date="2031-08-31", end_of_month=False, day_count="ACT/ACT ICMA"))


def test_short_and_long_irregular_first_periods_price():
    ok(request(issue_date="2023-11-02", maturity_date="2030-01-15", trade_date="2023-12-01"))


def test_zero_coupon_bond():
    r = ok(request(coupon_rate=0.0, quote_type="clean_price", value=72.5))
    assert r["accrued"] == 0.0


@pytest.mark.parametrize("y", [-0.02, -0.005, 0.0, 1.5, 2.0])
def test_negative_zero_and_extreme_valid_yields(y):
    ok(request(value=y))


def test_one_day_before_maturity():
    r = ok(request(trade_date="2030-01-14"))
    assert r["remaining_flows"] == 2  # last coupon + redemption


@pytest.mark.parametrize("td", ["2030-01-15", "2031-01-01"])
def test_maturity_on_or_before_settlement_is_rejected(td):
    assert value_request(request(trade_date=td), None)["status"] == "REJECTED"


def test_settlement_before_issue_is_rejected():
    assert value_request(request(trade_date="2019-06-01"), None)["status"] == "REJECTED"


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ({"day_count": "ACT/ACT"}, "unsupported day_count"),
        ({"payment_convention": "Nearest"}, "business-day convention"),
        ({"frequency": 3}, "frequency"),
        ({"end_of_month": "yes"}, "end_of_month"),
        ({"face": 0}, "face"),
        ({"coupon_rate": 1.5}, "coupon_rate"),
        ({"maturity_date": "2019-01-01"}, "after issue"),
        ({"issue_date": "15/01/2020"}, "ISO"),
        ({"holidays": ["not-a-date"]}, "holidays"),
    ],
)
def test_invalid_term_sheets_are_rejected_with_a_reason(mutation, reason):
    res = value_request(request(**mutation), None)
    assert res["status"] == "REJECTED" and reason in res["reason"]


def test_missing_convention_is_never_assumed():
    r = request()
    del r["bond"]["day_count"]
    res = value_request(r, None)
    assert res["status"] == "REJECTED" and "missing required fields" in res["reason"]


@pytest.mark.parametrize(
    "line,reason",
    [
        ("{not json", "invalid JSON"),
        ("[" * 100_000 + "]" * 100_000, "invalid JSON"),
        ("x" * 1_000_001, "larger than 1 MB"),
        (
            json.dumps(
                {
                    "request_id": "a",
                    "trade_date": "2024-01-15",
                    "quote": {"type": "yield", "value": float("nan")},
                    "bond": request()["bond"],
                }
            ),
            "not valid JSON",  # NaN is refused by the strict parser
        ),
        (json.dumps({"request_id": "a" + chr(10), "bond": {}}), "request_id"),  # control character
        (json.dumps([1, 2, 3]), "not an object"),
    ],
)
def test_hostile_lines_are_rejected_not_crashing(line, reason):
    res, _ = _one(line)
    assert res["status"] == "REJECTED" and reason in res["reason"]


def test_implausible_implied_yield_is_rejected():
    r = request(trade_date="2030-01-10", quote_type="clean_price", value=60.0)  # 5 days left, priced at 60
    res = value_request(r, None)
    assert res["status"] == "REJECTED" and "implies a yield outside" in res["reason"]
