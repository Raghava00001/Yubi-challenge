"""System tests: exactly-once under garbage, worker crashes, stale data, determinism across workers/windows."""

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from src.app import pipeline
from src.app.generator import IST, generate_request, write_market
from src.market.providers import STALE_DATA, resolve_market_data

VD = date(2026, 12, 4)
VT = datetime(2026, 12, 4, 18, 0, tzinfo=IST)
PARENT = os.getpid()
_REAL = pipeline._chunk


@pytest.fixture(scope="module")
def lines():
    return [json.dumps(generate_request(9, i, VD)) for i in range(1200)]


@pytest.fixture(scope="module")
def market(tmp_path_factory):
    d = tmp_path_factory.mktemp("m")
    write_market(d, VD, 9)
    return resolve_market_data([("primary", d / "primary.json")], VT, timedelta(hours=24))


def _bytes(tmp: Path, lines, market, **kw) -> bytes:
    br = pipeline.run_batch(lines, tmp, market, **kw)
    assert br.ok, (br.invariants, br.errors)
    return (tmp / "valuations.jsonl").read_bytes()


def _strip_latency(b: bytes) -> list:
    out = []
    for line in b.decode().splitlines():
        d = json.loads(line)
        d.pop("latency_us", None)
        out.append(d)
    return out


def test_output_identical_for_any_worker_count_and_window(tmp_path, lines, market):
    a = _strip_latency(_bytes(tmp_path / "a", lines, market, workers=1, window=10_000))
    b = _strip_latency(_bytes(tmp_path / "b", lines, market, workers=2, window=97))
    assert a == b


def test_exactly_once_with_garbage_and_duplicates(tmp_path, lines, market):
    mixed = [lines[0], "garbage", lines[1], lines[0], "", "[1]", lines[2]]
    br = pipeline.run_batch(mixed, tmp_path, market, workers=1)
    out = [json.loads(x) for x in (tmp_path / "valuations.jsonl").read_text().splitlines()]
    assert len(out) == len(mixed) and br.invariants["R1 exactly-once"] == "ok"
    assert out[3]["reason"] == "duplicate request_id"


def _crash_once(chunk):
    marker = Path(f"/tmp/caven-crash-{PARENT}")
    if os.getpid() != PARENT and not marker.exists():
        marker.touch()
        os._exit(1)
    return _REAL(chunk)


def test_worker_crash_heals_with_identical_output(tmp_path, lines, market, monkeypatch):
    clean = _strip_latency(_bytes(tmp_path / "c", lines, market, workers=1))
    Path(f"/tmp/caven-crash-{PARENT}").unlink(missing_ok=True)
    monkeypatch.setattr(pipeline, "_chunk", _crash_once)
    br = pipeline.run_batch(lines, tmp_path / "h", market, workers=2)
    Path(f"/tmp/caven-crash-{PARENT}").unlink(missing_ok=True)
    assert br.ok and any("crashed" in d for d in br.degraded)
    assert _strip_latency((tmp_path / "h" / "valuations.jsonl").read_bytes()) == clean


def test_stale_market_refuses_curve_but_still_prices_yields(tmp_path, lines):
    d = tmp_path / "m"
    write_market(d, VD, 9)
    md = resolve_market_data([("primary", d / "primary.json")], VT, timedelta(minutes=1))  # 30 min old > 1 min
    assert md.state == STALE_DATA
    br = pipeline.run_batch(lines[:200], tmp_path / "o", md, workers=1)
    assert br.ok and br.status["OK"] > 0 and set(br.curve) == {"STALE_DATA"}


def test_adversarial_requests_are_all_rejected(tmp_path, market):
    lines = [json.dumps(generate_request(5, i, VD, adversarial_rate=1.0)) for i in range(150)]
    br = pipeline.run_batch(lines, tmp_path, market, workers=1)
    # every line rejected; those refused by the strict parser (NaN) can't be tagged, but are still rejected
    assert br.status == {"REJECTED": 150} and "PRICED (bad)" not in br.adversarial
    assert br.invariants["R5 adversarial rejected"] == "ok"
