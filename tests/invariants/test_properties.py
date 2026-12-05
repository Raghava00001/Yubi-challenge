"""Property-based and metamorphic tests: for *any* valid bond, the invariants hold."""

from datetime import date, timedelta

from hypothesis import assume, given
from hypothesis import strategies as st

from src.app.valuation import value_request
from src.domain.daycount import REGISTRY
from src.domain.instrument import bond_from_dict
from src.pricing import kernel as K

dates = st.dates(min_value=date(1995, 1, 1), max_value=date(2060, 12, 31))


@st.composite
def bond_specs(draw):
    issue = draw(dates)
    mat = issue + timedelta(days=draw(st.integers(20, 365 * 40)))
    return {
        "bond_id": "H",
        "face": draw(st.sampled_from([100, 1000, 1_000_000])),
        "coupon_rate": draw(st.sampled_from([0.0, 0.0001, 0.025, 0.07, 0.2])),
        "frequency": draw(st.sampled_from([1, 2, 4, 12])),
        "issue_date": issue.isoformat(),
        "maturity_date": mat.isoformat(),
        "day_count": draw(st.sampled_from(sorted(REGISTRY))),
        "payment_convention": draw(st.sampled_from(["Unadjusted", "Following", "ModifiedFollowing", "Preceding"])),
        "end_of_month": draw(st.booleans()),
        "settlement_days": draw(st.integers(0, 3)),
    }


@st.composite
def requests(draw):
    spec = draw(bond_specs())
    i, m = date.fromisoformat(spec["issue_date"]), date.fromisoformat(spec["maturity_date"])
    trade = i + timedelta(days=draw(st.integers(0, (m - i).days)))
    q = draw(st.one_of(st.builds(lambda v: {"type": "yield", "value": v}, st.floats(-0.05, 0.5)),
                       st.builds(lambda v: {"type": "clean_price", "value": v}, st.floats(40, 160))))  # fmt: skip
    return {"request_id": "H", "trade_date": trade.isoformat(), "quote": q, "bond": spec}


@given(requests())
def test_every_result_is_either_verified_or_explicitly_refused(req):
    res = value_request(req, None)
    assert res["status"] in ("OK", "REJECTED", "NOT_CONVERGED"), res  # never INVARIANT_VIOLATION
    if res["status"] == "OK":
        assert abs(res["clean_price"] + res["accrued"] - res["dirty_price"]) < 1e-9
        assert res["modified_duration"] >= 0 and res["convexity"] >= 0
    else:
        assert "reason" in res and "clean_price" not in res  # refused results carry no numbers


@given(requests())
def test_identical_contexts_give_identical_hashes(req):
    a, b = value_request(req, None), value_request(req, None)
    if a["status"] == "OK":
        assert a["manifest"] == b["manifest"]


@given(bond_specs(), st.floats(-0.03, 0.3), st.floats(1e-4, 0.05))
def test_metamorphic_higher_yield_lower_price(spec, y, dy):
    b = bond_from_dict(spec)
    st_ = b.issue_date
    assume(st_ < b.maturity_date)
    assert K.dirty_price(b, st_, y + dy) < K.dirty_price(b, st_, y)


@given(bond_specs(), st.floats(0.0, 0.2))
def test_metamorphic_higher_coupon_higher_price(spec, y):
    b1 = bond_from_dict(spec | {"coupon_rate": 0.03})
    b2 = bond_from_dict(spec | {"coupon_rate": 0.05})
    assert K.dirty_price(b2, b1.issue_date, y) > K.dirty_price(b1, b1.issue_date, y)


@given(bond_specs(), st.floats(0.0, 0.2))
def test_metamorphic_price_per_100_is_independent_of_face(spec, y):
    a = bond_from_dict(spec | {"face": 100})
    b = bond_from_dict(spec | {"face": 2_500_000})
    assert abs(K.dirty_price(a, a.issue_date, y) - K.dirty_price(b, b.issue_date, y)) < 1e-9


@given(bond_specs())
def test_no_flow_after_maturity_and_one_redemption(spec):
    from src.domain.schedule import cash_flows

    b = bond_from_dict(spec)
    flows = cash_flows(b)
    adj = b.calendar.adjust(b.maturity_date, b.payment_convention)
    assert all(f.payment_date <= adj for f in flows)
    assert sum(1 for f in flows if f.kind == "redemption") == 1
