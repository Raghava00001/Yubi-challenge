"""Regression tests for bugs found by tracing the request flow end to end (Dec 6, third pass)."""

import json
import random
import warnings
from datetime import UTC, date, timedelta

import numpy as np
import pytest

from src.app import pipeline
from src.app.generator import random_bond
from src.app.valuation import value_request
from src.domain.instrument import InvalidTermSheet, bond_from_dict
from src.domain.schedule import settlement_date
from src.market.curve import ZeroCurve
from src.market.providers import OK, MarketData
from src.pricing.kernel import flow_times, npv_and_derivatives
from tests.conftest import request, spec

# --- 1. solver overflow: the bisection fallback priced deep-negative yields without a guard ----


@pytest.mark.parametrize("price", [150, 500, 2000, 9999])
@pytest.mark.parametrize("coupon", [0.0, 0.05])
def test_long_monthly_bond_at_extreme_price_never_raises(price, coupon):
    req = request(quote_type="clean_price", value=price, frequency=12, coupon_rate=coupon,
                  issue_date="2020-01-15", maturity_date="2119-01-15", trade_date="2024-01-15")  # fmt: skip
    res = value_request(req, None)  # used to raise OverflowError out of solve_yield
    assert res["status"] in ("OK", "REJECTED", "NOT_CONVERGED")


def test_random_sweep_has_no_exceptions_or_numpy_overflow_warnings():
    """2,000 random bonds (30% stretched to 55-100 year monthly) at any accepted price or yield."""
    rng = random.Random(7)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)  # silent inf from numpy used to slip through
        for i in range(2000):
            val = date(1990, 1, 1) + timedelta(days=rng.randrange(14000))
            b = random_bond(rng, i, val)
            if rng.random() < 0.3:
                b["frequency"] = 12
                far = date.fromisoformat(b["issue_date"]) + timedelta(days=rng.randrange(20000, 36000))
                b["maturity_date"] = far.isoformat()
            if rng.random() < 0.6:
                price = rng.choice([rng.uniform(1e-6, 1), rng.uniform(1, 300), rng.uniform(300, 9999.99)])
                q = {"type": "clean_price", "value": price}
            else:
                q = {"type": "yield", "value": rng.uniform(-0.2, 2.0)}
            res = value_request({"request_id": f"S{i}", "trade_date": val.isoformat(), "quote": q, "bond": b}, None)
            assert res["status"] != "INVARIANT_VIOLATION", res


def test_derivative_overflow_raises_instead_of_returning_inf():
    b = bond_from_dict(spec(frequency=12, issue_date="2020-01-15", maturity_date="2119-01-15"))
    ft = flow_times(b, settlement_date(b, date(2024, 1, 15)))
    # scan down to the domain edge: each yield must give finite numbers or raise OverflowError.
    # In a band the discount factors still fit in a double but b*t*(f*t+1) didn't, and numpy
    # quietly returned inf (with only a RuntimeWarning).
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        raised = 0
        for y in np.linspace(-0.2, -11.99, 4000):
            try:
                assert all(np.isfinite(npv_and_derivatives(ft, float(y), 12))), y
            except OverflowError:
                raised += 1
    assert raised > 0


# --- 2. one huge input line was loaded whole before the 1 MB cap applied (893 MB peak) ---------


def test_oversized_line_is_read_in_bounded_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_LINE", 1000)
    f = tmp_path / "r.jsonl"
    f.write_text('{"pad": "' + "a" * 50_000 + '"}\n\n{"request_id": "next"}\n')
    lines = list(pipeline.iter_lines(f))
    assert len(lines) == 2  # one result for the oversized line, one for the next; blank skipped
    assert len(lines[0]) == 1001 and lines[1] == '{"request_id": "next"}\n'
    assert pipeline._one(lines[0])[0]["reason"] == "request larger than 1 MB"


# --- 3. a record-date window as long as a coupon period stripped two coupons at once ------------


@pytest.mark.parametrize("freq,days,ok", [(12, 27, True), (12, 28, False), (12, 31, False), (4, 31, True), (2, 31, True)])
def test_ex_coupon_window_must_be_shorter_than_the_coupon_period(freq, days, ok):
    s = spec(frequency=freq, ex_coupon_days=days)
    if ok:
        assert bond_from_dict(s).ex_coupon_days == days
    else:
        with pytest.raises(InvalidTermSheet, match="shorter than the coupon period"):
            bond_from_dict(s)


# --- 4. a request dated another day was valued off today's curve without any flag ---------------


def test_curve_is_only_used_for_trades_on_its_own_date():
    from datetime import datetime

    from src.market.curve import MarketSnapshot

    curve = ZeroCurve(date(2024, 1, 15), (0.0, 30.0), (0.05, 0.05))
    snap = MarketSnapshot("s", "primary", datetime(2024, 1, 15, 9, tzinfo=UTC), curve, "x")
    md = MarketData(OK, snap)
    same = value_request(request(trade_date="2024-01-15"), md)
    later = value_request(request(trade_date="2025-03-03"), md)
    assert same["curve"]["state"] == "OK"
    assert later["status"] == "OK" and later["curve"]["state"] == "CURVE_DATE_MISMATCH"


# --- 5. verify crashed on a malformed report and trusted report.json blindly ---------------------


def test_verify_malformed_report_exits_2(tmp_path):
    from src.main import main

    (tmp_path / "report.json").write_text(json.dumps({"meta": {"provenance": {}}}))
    assert main(["verify", "--out", str(tmp_path)]) == 2
    (tmp_path / "report.json").write_text("[1]")
    assert main(["verify", "--out", str(tmp_path)]) == 2


def test_signed_provenance_catches_edits_to_outputs_and_hashes(tmp_path, monkeypatch):
    from src.main import _file_sha256, main

    monkeypatch.setenv("MARKET_DATA_KEY", "k1")
    out = tmp_path / "o"
    assert main(["run", "--requests", "300", "--data", str(tmp_path / "d"), "--out", str(out), "--workers", "1"]) == 0
    assert main(["verify", "--out", str(out)]) == 0
    # an attacker edits a result AND rewrites the recorded hash to match
    vals = out / "valuations.jsonl"
    vals.write_text(vals.read_text().replace('"status": "OK"', '"status": "OK" ', 1))
    rep = json.loads((out / "report.json").read_text())
    rep["meta"]["provenance"]["valuations_sha256"] = _file_sha256(vals)
    (out / "report.json").write_text(json.dumps(rep))
    assert main(["verify", "--out", str(out)]) == 1  # the signature no longer matches
    monkeypatch.setenv("MARKET_DATA_KEY", "")
    assert main(["verify", "--out", str(out)]) == 0  # without the key only the file hashes can be checked


# --- 6. the price command had no last-resort guard ----------------------------------------------


def test_price_command_internal_error_is_one_line(tmp_path, monkeypatch, capsys):
    import src.main as m

    def boom(*_a, **_k):
        raise RuntimeError("simulated bug")

    monkeypatch.setattr(m, "value_request", boom)
    assert m.main(["price", "examples/request.json"]) == 1
    err = capsys.readouterr().err
    assert "internal error: RuntimeError" in err and "Traceback" not in err
