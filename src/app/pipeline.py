"""Batch valuation: bounded-memory windows, a self-healing process pool, run-level invariants.

Concurrency: each valuation is a pure function of (request, market snapshot, config),
so windows of requests are split into chunks and valued in a process pool with no
shared mutable state. The pool (`workers.SafePool`) returns chunks in order, and the
single parent does everything order-sensitive: duplicate detection, writing, statistics.
Results are identical for any worker count or window size (only measured latency differs).

Fallbacks: if a worker process dies (even mid-message) or stalls, its chunk is re-run on
a fresh worker, then in-process. An unexpected exception on one request becomes a REJECTED
record, never a lost one.

Run-level invariants (exit code 1 if any fails):
R1 exactly-once   every non-blank input line yields exactly one result line, in order
R2 unique         a duplicate request_id is rejected; the first occurrence wins
R3 verified       every OK result passed per-valuation invariants V1-V7
R4 deterministic  a sample of OK results is re-valued from scratch (caches cleared)
                  and must reproduce the same result hash
R5 adversarial    every request the generator marked as must-reject was rejected
R6 parity         a sample agrees with QuantLib within tolerance

A check that had nothing to examine (QuantLib missing, nothing sampled, no adversarial
lines in the input) is reported "skipped", never "ok".
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import time
from array import array
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import IO, Any

from ..domain.schedule import cash_flows, cash_flows_after
from ..infra import strict_json
from ..market.providers import MarketData
from ..pricing.kernel import flow_times
from ..verify import parity
from .valuation import DEFAULT_CONFIG, EngineConfig, value_request
from .workers import SafePool

CHUNK = 250
DEFAULT_WINDOW = 20_000
MAX_LINE = 1_000_000
PARITY_TOL = 1e-8
PARITY_SAMPLE = 2000
DETERMINISM_SAMPLE = 1000

_market: MarketData | None = None
_cfg: EngineConfig = DEFAULT_CONFIG


def _init(market: MarketData | None, cfg: EngineConfig) -> None:
    global _market, _cfg
    _market, _cfg = market, cfg


def _one(line: str) -> tuple[dict, dict | None]:
    if len(line) > MAX_LINE:
        return {"request_id": None, "status": "REJECTED", "reason": "request larger than 1 MB"}, None
    try:
        raw = strict_json.loads(line)
    except strict_json.StrictJSONError as e:
        return {"request_id": None, "status": "REJECTED", "reason": str(e)}, None
    t = time.perf_counter_ns()
    try:
        res = value_request(raw, _market, _cfg)
    except Exception as e:  # last line of defence: a bug becomes a visible rejection
        res = {"request_id": None, "status": "REJECTED", "reason": f"internal error: {type(e).__name__}"}
    res["latency_us"] = (time.perf_counter_ns() - t) // 1000
    return res, raw if isinstance(raw, dict) else None


def _chunk_fn() -> Any:
    """Looked up at call time (not bound at import) so tests can substitute `_chunk`."""
    return _chunk


def _sampled(idx: int) -> bool:
    """Deterministic sample by input line, decided in the worker (no parent round-trip)."""
    return idx == 0 or idx % 13 == 1 or idx % 37 == 1


def _summary(res: dict) -> dict:
    s = {"rid": res.get("request_id"), "status": res["status"], "latency": int(res.get("latency_us", 0))}
    if res["status"] != "OK":
        s["reason"] = str(res.get("reason") or res.get("violations"))[:90]
        return s
    c = res.get("curve", {})
    s.update(solver=res["solver"]["method"], curve=c.get("state", "?"), spread=c.get("spread_bp"),
             hash=res["manifest"]["result_sha256"])  # fmt: skip
    return s


def _chunk(items: list[tuple[int, str]]) -> list[tuple[int, str, dict, dict | None, dict | None]]:
    """Value, serialise and summarise in the worker: the parent only writes strings.

    Returns (line, result_json, summary, raw_request_if_sampled, result_if_sampled).
    Moving serialisation out of the single parent removed the run's serial bottleneck.
    """
    out = []
    for i, line in items:
        res, raw = _one(line)
        keep = _sampled(i) and raw is not None
        expect = raw.get("_expect") if isinstance(raw, dict) else None
        summ = _summary(res) | ({"expect": expect} if expect else {})
        out.append((i, json.dumps(res, sort_keys=True), summ, raw if keep else None, res if keep else None))
    return out


@dataclass
class BatchResult:
    n_input: int = 0
    status: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    solver: Counter = field(default_factory=Counter)
    curve: Counter = field(default_factory=Counter)
    # compact typed arrays: 4-8 bytes per request instead of ~36 for a list of Python numbers
    latencies: array = field(default_factory=lambda: array("q"))
    spreads: array = field(default_factory=lambda: array("d"))
    invariants: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    parity: dict[str, Any] = field(default_factory=dict)
    degraded: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    showcase: tuple[dict, dict] | None = None
    adversarial: Counter = field(default_factory=Counter)
    # provenance: output_sha256 is the exact bytes written (tamper evidence for this run);
    # results_digest covers only deterministic fields (id, status, result hash or reason), so two
    # runs on the same inputs must agree on it whatever the worker count or machine speed.
    output_sha256: str = ""
    results_digest: str = ""

    @property
    def ok(self) -> bool:
        return all(v in ("ok", "skipped") for v in self.invariants.values())


def run_batch(
    lines: Iterable[str],
    out_dir: Path,
    market: MarketData | None,
    cfg: EngineConfig = DEFAULT_CONFIG,
    workers: int | None = None,
    window: int = DEFAULT_WINDOW,
    chunk_timeout: float = 60.0,
) -> BatchResult:
    workers = max(1, workers or os.cpu_count() or 1)
    out_dir.mkdir(parents=True, exist_ok=True)
    br = BatchResult()
    ctx = mp.get_context("fork") if "fork" in mp.get_all_start_methods() else mp.get_context()
    _init(market, cfg)

    pool = SafePool(workers, ctx, _init, (market, cfg), _chunk_fn, _chunk_fn, chunk_timeout) if workers > 1 else None

    def detect(win: list[tuple[int, str]]) -> list[list[tuple]]:
        chunks = [win[i : i + CHUNK] for i in range(0, len(win), CHUNK)]
        if pool is None:
            return [_chunk(c) for c in chunks]
        out = pool.map(chunks, label=lambda c: f"lines {chunks[c][0][0]}-{chunks[c][-1][0]}")
        br.degraded.extend(pool.events)
        pool.events.clear()
        return out

    seen: set[str] = set()
    out_h, digest_h = hashlib.sha256(), hashlib.sha256()
    expect_next = 0
    recheck: list[tuple[dict, str]] = []
    parity_pairs: list[tuple[dict, dict]] = []
    t0 = time.perf_counter()
    try:
        with open(out_dir / "valuations.jsonl", "w", encoding="utf-8") as fh:
            it: Iterator[str] = iter(lines)
            while True:
                win = [(br.n_input + i, line) for i, line in enumerate(islice(it, window))]
                if not win:
                    break
                br.n_input += len(win)
                for chunk in detect(win):
                    for idx, text, summ, raw, res in chunk:
                        if idx != expect_next:
                            br.errors.append(f"R1: expected line {expect_next}, got {idx}")
                        expect_next = idx + 1
                        rid = summ["rid"]
                        if isinstance(rid, str):
                            if rid in seen:  # exactly-once: first occurrence wins
                                dup = {"request_id": rid, "status": "REJECTED", "reason": "duplicate request_id",
                                       "latency_us": summ["latency"]}  # fmt: skip
                                text = json.dumps(dup, sort_keys=True)
                                summ = {"rid": rid, "status": "REJECTED", "reason": "duplicate request_id",
                                        "latency": summ["latency"], "expect": summ.get("expect")}  # fmt: skip
                                raw = res = None
                            seen.add(rid)
                        _account(br, summ, raw, res, recheck, parity_pairs)
                        fh.write(text + "\n")
                        out_h.update(text.encode() + b"\n")
                        key = summ.get("hash") or summ.get("reason")
                        digest_h.update(f"{idx}\t{rid}\t{summ['status']}\t{key}\n".encode())
    except BaseException:
        if pool is not None:
            pool.close(kill=True)  # never message a worker that may be blocked mid-send
            pool = None
        raise
    finally:
        if pool is not None:
            pool.close()
    br.timings["value_s"] = time.perf_counter() - t0
    br.output_sha256, br.results_digest = out_h.hexdigest(), digest_h.hexdigest()
    _run_invariants(br, expect_next, recheck, parity_pairs, market, cfg)
    return br


def _account(br: BatchResult, s: dict, raw: dict | None, res: dict | None, recheck: list, parity_pairs: list) -> None:
    st = s["status"]
    br.status[st] += 1
    br.latencies.append(s["latency"])
    if st != "OK":
        br.reasons[s["reason"]] += 1
    if s.get("expect") == "REJECTED":
        br.adversarial["rejected" if st == "REJECTED" else "PRICED (bad)"] += 1
    if st != "OK":
        return
    br.solver[s["solver"]] += 1
    br.curve[s["curve"]] += 1
    if s["spread"] is not None:
        br.spreads.append(s["spread"])
    if raw is not None and res is not None:
        if len(recheck) < DETERMINISM_SAMPLE:
            recheck.append((raw, s["hash"]))
        if len(parity_pairs) < PARITY_SAMPLE:
            parity_pairs.append((raw, res))
        near_market = s["spread"] is not None and abs(s["spread"]) < 50  # a representative example, not an outlier
        if br.showcase is None and s["curve"] == "OK" and s["solver"] == "newton" and near_market:
            br.showcase = (raw, res)


def _clear_caches(market: MarketData | None) -> None:
    cash_flows.cache_clear()
    cash_flows_after.cache_clear()
    flow_times.cache_clear()
    if market is not None and market.snapshot is not None:
        market.snapshot.curve._df_cache.clear()


def _run_invariants(br: BatchResult, n_out: int, recheck: list, parity_pairs: list,
                    market: MarketData | None, cfg: EngineConfig) -> None:  # fmt: skip
    inv = br.invariants
    inv["R1 exactly-once"] = "ok" if n_out == br.n_input and not br.errors else "FAIL"
    inv["R2 unique ids"] = "ok"  # enforced inline: duplicates are converted to REJECTED
    inv["R3 verified"] = "ok" if br.status["INVARIANT_VIOLATION"] == 0 else "FAIL"
    t = time.perf_counter()
    _clear_caches(market)  # R4 must re-derive everything, so every cache goes
    _init(market, cfg)
    mism = sum(value_request(raw, market, cfg).get("manifest", {}).get("result_sha256") != h for raw, h in recheck)
    # a check that examined nothing is reported as skipped, never as passed
    inv["R4 deterministic"] = "FAIL" if mism else ("ok" if recheck else "skipped")
    if mism:
        br.errors.append(f"R4: {mism} of {len(recheck)} re-valuations changed their result hash")
    br.timings["determinism_s"] = time.perf_counter() - t
    bad = br.adversarial.get("PRICED (bad)", 0)
    inv["R5 adversarial rejected"] = "FAIL" if bad else ("ok" if br.adversarial else "skipped")
    t = time.perf_counter()
    if not parity.AVAILABLE or not parity_pairs:
        inv["R6 QuantLib parity"] = "skipped"
        why = "QuantLib not importable" if not parity.AVAILABLE else "no OK valuation was sampled"
        br.parity = {"status": "SKIPPED", "reason": why}
    else:
        worst: dict[str, float] = {}
        curve = market.snapshot.curve if market and market.snapshot else None
        for raw, res in parity_pairs:
            for k, v in parity.check(raw, res, curve).items():
                worst[k] = max(worst.get(k, 0.0), v)
        ok = all(v <= PARITY_TOL for v in worst.values())
        inv["R6 QuantLib parity"] = "ok" if ok else "FAIL"
        br.parity = {"status": "OK" if ok else "FAIL", "sample": len(parity_pairs), "tolerance": PARITY_TOL,
                     "max_abs_diff": worst}  # fmt: skip
    br.timings["parity_s"] = time.perf_counter() - t


def iter_lines(path: Path | str) -> Iterator[str]:
    """Yield the non-blank lines of a JSONL file or stdin, never holding more than MAX_LINE + 1
    characters of one line in memory. A longer line is yielded truncated to MAX_LINE + 1, so it
    still gets exactly one result ("request larger than 1 MB"); the rest of it is skipped in
    bounded pieces. (Plain `for line in fh` loaded a whole 200 MB line first: 893 MB peak RSS.)
    """
    import sys

    fh: IO[str] = sys.stdin if str(path) == "-" else open(path, encoding="utf-8", errors="replace")  # noqa: SIM115
    try:
        while True:
            line = fh.readline(MAX_LINE + 1)
            if not line:
                return
            if len(line) > MAX_LINE and not line.endswith("\n"):
                rest = line
                while rest and not rest.endswith("\n"):  # discard the remainder, 1 MB at a time
                    rest = fh.readline(MAX_LINE)
            if line.strip():
                yield line
    finally:
        if fh is not sys.stdin:
            fh.close()
