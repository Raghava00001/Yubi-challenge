"""Worker faults must never hang a run or lose or duplicate a line.

Each test arms SIGALRM: if the pool hangs (the old ProcessPoolExecutor did, 3/3, when a
worker died part-way through sending its result), the test fails instead of blocking CI.
"""

import json
import os
import signal
import threading
import time
from datetime import date
from pathlib import Path

import pytest

from src.app import pipeline
from src.app.generator import generate_request

VD = date(2026, 12, 4)
PARENT = os.getpid()
_REAL = pipeline._chunk
LINES = [json.dumps(generate_request(5, i, VD)) for i in range(1500)]


@pytest.fixture(autouse=True)
def alarm():
    def boom(*_):
        raise TimeoutError("run_batch hung")

    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(90)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, old)


def _plain(out: Path) -> list:
    rows = [json.loads(x) for x in (out / "valuations.jsonl").read_text().splitlines()]
    for r in rows:
        r.pop("latency_us", None)
    return rows


@pytest.fixture(scope="module")
def clean(tmp_path_factory):
    out = tmp_path_factory.mktemp("clean")
    pipeline.run_batch(LINES, out, None, workers=1)
    return _plain(out)


def _once(tag: str) -> bool:
    """True exactly once per test session, and only inside a worker process."""
    marker = Path(f"/tmp/caven-fault-{tag}-{PARENT}")
    if os.getpid() == PARENT or marker.exists():
        return False
    marker.touch()
    return True


def _dies_mid_send(items):
    out = _REAL(items)
    if _once("midsend"):
        out[0] = (out[0][0], out[0][1] + " " * 50_000_000, *out[0][2:])  # long send...
        threading.Timer(0.1, lambda: os._exit(1)).start()  # ...killed part-way through
    return out


def _stalls(items):
    if _once("stall"):
        time.sleep(3600)
    return _REAL(items)


def _always_dies_on_first_chunk(items):
    if os.getpid() != PARENT and items[0][0] == 0:
        os._exit(1)
    return _REAL(items)


@pytest.mark.parametrize(
    "fault,kw,expect",
    [
        (_dies_mid_send, {}, "retried on a fresh worker"),
        (_stalls, {"chunk_timeout": 2.0}, "no result in 2 s"),
        (_always_dies_on_first_chunk, {}, "ran it in-process"),
    ],
)
def test_fault_heals_with_identical_output(tmp_path, monkeypatch, clean, fault, kw, expect):
    for f in Path("/tmp").glob(f"caven-fault-*-{PARENT}"):
        f.unlink()
    monkeypatch.setattr(pipeline, "_chunk", fault)
    br = pipeline.run_batch(LINES, tmp_path, None, workers=2, window=600, **kw)
    assert any(expect in d for d in br.degraded), br.degraded
    assert br.ok, (br.invariants, br.errors)
    assert _plain(tmp_path) == clean  # nothing lost, nothing duplicated, same order and values


def _noop_init():
    pass


def _square_or_die(x):
    if os.getpid() != PARENT:
        os._exit(1)  # every worker dies on every chunk
    return x * x


def _lookup_square_or_die():
    return _square_or_die


def test_pool_with_no_respawns_left_finishes_in_process():
    import multiprocessing as mp

    from src.app.workers import SafePool

    pool = SafePool(2, mp.get_context("fork"), _noop_init, (), _lookup_square_or_die, _lookup_square_or_die,
                    chunk_timeout=10, max_respawns=1)  # fmt: skip
    try:
        assert pool.map(list(range(6))) == [x * x for x in range(6)]
    finally:
        pool.close(kill=True)
    assert any("in-process" in e for e in pool.events) and not pool.workers
