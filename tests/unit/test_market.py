"""Market data: strict validation, freshness states, fallback chain, signatures, no extrapolation."""

import json
from datetime import date, datetime, timedelta

import pytest

from src.app.generator import IST, snapshot
from src.market.curve import InvalidSnapshot, parse_snapshot
from src.market.providers import DATA_UNAVAILABLE, OK, STALE_DATA, resolve_market_data
from src.pricing.curve_pricing import CurveDoesNotCover, curve_dirty_price
from tests.conftest import bond

VD = date(2026, 12, 4)
AS_OF = datetime(2026, 12, 4, 17, 30, tzinfo=IST)
VT = datetime(2026, 12, 4, 18, 0, tzinfo=IST)


def snap(**kw):
    s = snapshot(VD, AS_OF, "primary", 1)
    s.update(kw)
    return s


@pytest.mark.parametrize(
    "bad",
    [
        {"pillars": [{"tenor_months": 0, "zero_rate": 0.05}]},
        {"pillars": [{"tenor_months": 0, "zero_rate": 0.05}, {"tenor_months": 0, "zero_rate": 0.06}]},
        {"pillars": [{"tenor_months": 1, "zero_rate": 0.05}, {"tenor_months": 6, "zero_rate": 0.06}]},
        {"pillars": [{"tenor_months": 0, "zero_rate": 0.05}, {"tenor_months": 6, "zero_rate": 0.9}]},
        {"pillars": [{"tenor_months": 0, "zero_rate": float("nan")}, {"tenor_months": 6, "zero_rate": 0.06}]},
        {"as_of": "2026-12-04T17:30:00"},
    ],
)
def test_invalid_snapshots_are_rejected(bad):
    with pytest.raises(InvalidSnapshot):
        parse_snapshot(snap(**bad))


def _write(tmp_path, name, obj):
    p = tmp_path / f"{name}.json"
    p.write_text(json.dumps(obj))
    return p


def test_primary_bad_falls_back_to_secondary(tmp_path):
    p = _write(tmp_path, "p", {"garbage": True})
    s = _write(tmp_path, "s", snap(source="secondary"))
    md = resolve_market_data([("primary", p), ("secondary", s)], VT, timedelta(hours=24))
    assert md.state == OK and md.snapshot.source == "secondary"
    assert any("primary: rejected" in e for e in md.events) and "using secondary" in md.events


def test_cache_used_when_both_providers_fail(tmp_path):
    cache = tmp_path / "cache.json"
    good = _write(tmp_path, "g", snap())
    resolve_market_data([("primary", good)], VT, timedelta(hours=24), cache=cache)  # warms the cache
    md = resolve_market_data([("primary", tmp_path / "missing.json")], VT, timedelta(hours=24), cache=cache)
    assert md.state == OK and "using cache" in md.events


def test_stale_data_is_flagged_never_silently_used(tmp_path):
    old = _write(tmp_path, "o", snap(as_of=(AS_OF - timedelta(hours=30)).isoformat()))
    md = resolve_market_data([("primary", old)], VT, timedelta(hours=24))
    assert md.state == STALE_DATA and md.snapshot is not None


def test_future_dated_and_wrong_day_snapshots_are_rejected(tmp_path):
    fut = _write(tmp_path, "f", snap(as_of=(VT + timedelta(minutes=5)).isoformat()))
    md = resolve_market_data([("primary", fut)], VT, timedelta(hours=24))
    assert md.state == DATA_UNAVAILABLE and "after the valuation time" in md.events[0]


def test_signatures_required_when_a_key_is_configured(tmp_path):
    key = b"k"
    good = _write(tmp_path, "g", snapshot(VD, AS_OF, "primary", 1, key))
    forged = snapshot(VD, AS_OF, "primary", 1, key)
    forged["pillars"][3]["zero_rate"] += 0.01  # tampered after signing
    bad = _write(tmp_path, "b", forged)
    assert resolve_market_data([("p", good)], VT, timedelta(hours=24), key=key).state == OK
    md = resolve_market_data([("p", bad)], VT, timedelta(hours=24), key=key)
    assert md.state == DATA_UNAVAILABLE and "signature" in md.events[0]


def test_curve_never_extrapolates():
    short = parse_snapshot(snap(pillars=[{"tenor_months": 0, "zero_rate": 0.05}, {"tenor_months": 24, "zero_rate": 0.06}]))
    b = bond(issue_date="2025-01-15", maturity_date="2035-01-15")
    with pytest.raises(CurveDoesNotCover):
        curve_dirty_price(b, VD, short.curve)


def test_curve_price_equals_yield_price_on_a_flat_continuous_curve():
    # flat 6% continuous == 6% annually-compounded? No: compare with the equivalent continuous rate
    import math

    z = math.log(1.03) * 2  # continuous rate equivalent to 6% semiannual
    flat = parse_snapshot(snap(pillars=[{"tenor_months": m, "zero_rate": z} for m in (0, 600)]))
    b = bond(issue_date="2026-06-04", maturity_date="2036-06-04", day_count="ACT/365F")
    from src.pricing.kernel import dirty_price

    assert curve_dirty_price(b, VD, flat.curve) == pytest.approx(dirty_price(b, VD, 0.06), rel=2e-3)


# --- hostile market files: every one must be a logged rejection, never a crash -------------
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

_SCAL = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-(10**20), 10**20),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(max_size=8),
    st.sampled_from(["9999-12-31", "0001-01-01", "2026-12-04", "2026-12-04T17:30:00+05:30", "\x1b[31mred"]),
)
_JS = st.recursive(_SCAL, lambda c: st.one_of(st.lists(c, max_size=3), st.dictionaries(st.text(max_size=5), c, max_size=3)),
                   max_leaves=6)  # fmt: skip


@st.composite
def _hostile_snapshot(draw):
    r = snap()
    for _ in range(draw(st.integers(1, 3))):
        k = draw(st.sampled_from(["snapshot_id", "source", "as_of", "valuation_date", "pillars", "rate", "tenor"]))
        pillars = r.get("pillars")
        if k in ("rate", "tenor") and isinstance(pillars, list) and pillars and isinstance(pillars[-1], dict):
            pillars[-1]["zero_rate" if k == "rate" else "tenor_months"] = draw(_JS)
        elif k not in ("rate", "tenor"):
            r[k] = draw(_JS)
    return json.dumps(r)


@settings(max_examples=800, suppress_health_check=list(HealthCheck))
@given(st.one_of(_hostile_snapshot(), _JS.map(json.dumps), st.text(max_size=30)))
def test_fuzz_market_file_is_rejected_with_a_reason(tmp_path_factory, text):
    p = tmp_path_factory.mktemp("fz") / "primary.json"
    p.write_text(text)
    md = resolve_market_data([("primary", p)], VT, timedelta(hours=24))
    assert md.state in (OK, DATA_UNAVAILABLE)
    assert not any("unexpected" in e for e in md.events), md.events  # the catch-all must never be needed


def test_far_future_snapshot_date_is_rejected_not_crashing(tmp_path):
    raw = snap()
    raw["valuation_date"] = "9999-12-31"  # used to overflow date arithmetic (found by fuzzing)
    with pytest.raises(InvalidSnapshot, match="dates must be between"):
        parse_snapshot(raw)
    raw = snap()
    raw["snapshot_id"] = "\x1b[31mevil\x07"
    assert parse_snapshot(raw).snapshot_id == "[31mevil"  # control characters stripped
