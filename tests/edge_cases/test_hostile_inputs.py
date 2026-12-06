"""Regression tests for crashes found by hostile-input probing and fuzzing (Dec 6).

Every one of these previously escaped as an exception ("internal error") instead of a
clean REJECTED with a reason. Now they must all be rejected with a specific message.
"""

import copy
import json

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from src.app.pipeline import _one
from src.infra import strict_json
from tests.conftest import request


def run(req) -> dict:
    res, _ = _one(json.dumps(req) if not isinstance(req, str) else req)
    return res


@pytest.mark.parametrize(
    "field,value,needle",
    [
        ("face", 10**14, "face"),  # 15 digits: passes the parser, fails the range check
        ("coupon_rate", 1e300, "coupon_rate"),
        ("frequency", 2.0, "frequency"),  # 2.0 == 2 in Python; must still be refused
        ("frequency", True, "frequency"),  # bool is an int subclass
        ("maturity_date", "9999-12-31", "maturity_date must be between"),
        ("issue_date", "1899-12-31", "issue_date must be between"),
        ("day_count", [], "day_count"),  # unhashable: used to raise TypeError (found by fuzz)
        ("day_count", {"a": 1}, "day_count"),
        ("holidays", ["9999-12-31"], "holiday"),
    ],
)
def test_hostile_bond_fields_are_rejected_with_reason(field, value, needle):
    res = run(request(**{field: value}))
    assert res["status"] == "REJECTED"
    assert needle in res["reason"] and not res["reason"].startswith("internal error"), res


@pytest.mark.parametrize("digits", [16, 400, 4000])
def test_huge_integers_refused_by_parser(digits):
    line = json.dumps(request()).replace('"face": 100', '"face": 1' + "0" * (digits - 1))
    res = run(line)
    assert res["status"] == "REJECTED" and "digits" in res["reason"]


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_non_finite_numbers_refused_by_parser(token):
    line = json.dumps(request()).replace('"value": 0.06', f'"value": {token}')
    res = run(line)
    assert res["status"] == "REJECTED" and not res["reason"].startswith("internal error")


def test_trade_date_out_of_range_rejected():
    assert "trade_date" in run(request(trade_date="9999-12-30"))["reason"]


def test_strict_parser_accepts_normal_json():
    assert strict_json.loads('{"a": [1, 2.5, -3, 123456789012345]}') == {"a": [1, 2.5, -3, 123456789012345]}
    with pytest.raises(strict_json.StrictJSONError):
        strict_json.loads("[" * 100_000)  # deep nesting: RecursionError mapped to a clean error


# --- fuzz: arbitrary JSON and half-valid requests must never crash the engine ---------------
_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**30), max_value=10**30),
    st.floats(allow_nan=False),
    st.text(max_size=10),
    st.sampled_from(["2024-02-29", "9999-12-31", "1899-12-31", "ACT/ACT ICMA", "Following", "30/360 BB"]),
)
_json = st.recursive(
    _scalars,
    lambda c: st.one_of(st.lists(c, max_size=3), st.dictionaries(st.text(max_size=6), c, max_size=3)),
    max_leaves=8,
)
_BOND_KEYS = [*request()["bond"].keys(), "redemption_pct", "holidays"]


@st.composite
def _mutated(draw):
    r = copy.deepcopy(request())
    for _ in range(draw(st.integers(1, 4))):
        where = draw(st.sampled_from(["bond", "top", "quote", "delete"]))
        if where == "bond" and isinstance(r.get("bond"), dict):
            r["bond"][draw(st.sampled_from(_BOND_KEYS))] = draw(_json)
        elif where == "top":
            r[draw(st.sampled_from(["request_id", "trade_date", "bond", "quote"]))] = draw(_json)
        elif where == "quote" and isinstance(r.get("quote"), dict):
            r["quote"][draw(st.sampled_from(["type", "value"]))] = draw(_json)
        elif isinstance(r.get("bond"), dict) and r["bond"]:
            r["bond"].pop(draw(st.sampled_from(sorted(r["bond"]))), None)
    return json.dumps(r)


@settings(max_examples=1500, suppress_health_check=list(HealthCheck))
@given(st.one_of(_mutated(), _json.map(json.dumps), st.text(max_size=40)))
def test_fuzz_never_internal_error(line):
    res = run(line)
    assert res["status"] in ("OK", "REJECTED", "NOT_CONVERGED"), res
    assert not str(res.get("reason", "")).startswith("internal error"), (line[:200], res)
