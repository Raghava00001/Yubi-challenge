"""CAVEN command line.

    python -m src.main run                      # generate data, value 100k requests, verify, report
    python -m src.main run --requests 20000 --seed 7
    python -m src.main evaluate --requests r.jsonl --market-dir m/ --valuation-time 2026-12-04T18:00:00+05:30
    python -m src.main price examples/request.json   # one bond, full calculation trace
    python -m src.main elasticity examples/demand_history.json
    python -m src.main verify                   # re-hash out/ against report.json (tamper check)

Exit codes: 0 ok · 1 a run invariant failed · 2 invalid input / configuration.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from .analytics.elasticity import demand_scenario, estimate_elasticity
from .app import generator, report
from .app.explain import explain
from .app.pipeline import iter_lines, run_batch
from .app.valuation import ENGINE_VERSION, EngineConfig, value_request
from .infra import strict_json
from .market.providers import key_from_env, resolve_market_data, sign


def _segment_series(d: object) -> tuple[list, list, list | None] | None:
    """The history file is untrusted: each segment needs list-valued price/quantity (+ optional benchmark)."""
    if not isinstance(d, dict) or not isinstance(d.get("price"), list) or not isinstance(d.get("quantity"), list):
        return None
    bench = d.get("benchmark_yield", [])
    if not isinstance(bench, list):
        return None
    return d["price"], d["quantity"], [[b] for b in bench] or None


def _elasticity(history: object, seed: int, reps: int = 500) -> dict:
    segs: dict[str, dict] = {}
    if not isinstance(history, dict):
        return {"segments": segs, "validation": None, "error": "demand history must be an object of segments"}
    for seg, d in history.items():
        series = _segment_series(d)
        if series is None:
            segs[str(seg)[:64]] = {"status": "NOT_ESTIMABLE", "reason": "segment needs lists 'price' and 'quantity'"}
            continue
        est = estimate_elasticity(*series)
        sc = demand_scenario(est, -0.5)
        segs[seg] = {"status": est.status, "reason": est.reason, "n": est.n, "elasticity": est.elasticity,
                     "ci95": est.ci95, "std_error": est.std_error, "p_value": est.p_value, "r_squared": est.r_squared,
                     "true_elasticity": d.get("true_elasticity") if isinstance(d, dict) else None,
                     "scenario_minus_half_pct": sc.demand_change_pct if sc else None}  # fmt: skip
    if reps <= 0:
        return {"segments": segs, "validation": None}
    # statistical validation: does the 95% CI really cover the truth 95% of the time?
    rng = np.random.default_rng(seed)
    cover, bias, true_e = 0, [], -6.0
    for _ in range(reps):
        p = 100 * np.exp(rng.normal(0, 0.015, 120))
        bench = rng.normal(0.068, 0.004, 120)
        q = np.exp(
            12 + true_e * np.log(p / 100) - 25 * (bench - 0.068) + rng.normal(0, 1, 120) * 0.04 * (1 + 4 * abs(np.log(p / 100)))
        )
        est = estimate_elasticity(p.tolist(), q.tolist(), [[b] for b in bench])
        if est.ci95:
            cover += est.ci95[0] <= true_e <= est.ci95[1]
            bias.append(est.elasticity - true_e)  # type: ignore[operator]
    return {"segments": segs, "validation": {"replications": reps, "true_elasticity": true_e,
                                             "coverage": cover / reps, "mean_bias": float(np.mean(bias))}}  # fmt: skip


def _market(market_dir: Path, valuation_time: datetime, max_age_h: float) -> tuple:
    md = resolve_market_data(
        [("primary", market_dir / "primary.json"), ("secondary", market_dir / "secondary.json")],
        valuation_time, timedelta(hours=max_age_h), cache=market_dir / "cache" / "last_good.json", key=key_from_env(),
    )  # fmt: skip
    info = {"state": md.state, "events": md.events, "age_hours": md.age_hours,
            "snapshot_id": md.snapshot.snapshot_id if md.snapshot else None,
            "as_of": md.snapshot.as_of.isoformat() if md.snapshot else None,
            "sha256": md.snapshot.content_sha256 if md.snapshot else None,
            "signed": key_from_env() is not None}  # fmt: skip
    return md, info


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _verify(out: Path) -> int:
    """Re-hash a run's files against its report.json (exit 1 on any mismatch, 2 if unreadable).

    Without MARKET_DATA_KEY this detects edits to the outputs. With the key, the provenance
    block is HMAC-signed at the end of the run, so editing the outputs *and* the recorded
    hashes is detected too; an unsigned report then fails.
    """
    try:
        meta = json.loads((out / "report.json").read_text(encoding="utf-8"))["meta"]
        prov = meta["provenance"]
        want_vals, digest = str(prov["valuations_sha256"]), str(prov["results_digest"])
    except (OSError, ValueError, KeyError, TypeError) as ex:
        print(f"cannot read provenance from {out / 'report.json'}: {type(ex).__name__}", file=sys.stderr)
        return 2
    checks = [("valuations.jsonl", out / "valuations.jsonl", want_vals)]
    req = Path(str(meta.get("requests_file", "")))
    if prov.get("requests_sha256"):
        if req.is_file():
            checks.append(("requests", req, str(prov["requests_sha256"])))
        else:
            print(f"skipped  requests  ({req} not found from here)")
    bad = 0
    for name, path, want in checks:
        got = _file_sha256(path) if path.is_file() else "missing"
        ok = got == want
        bad += not ok
        print(f"{'ok      ' if ok else 'MISMATCH'} {name}  {got[:16]}…")
    key = key_from_env()
    if key is not None:
        sig = prov.get("signature")
        ok = isinstance(sig, str) and hmac.compare_digest(sig, sign(prov, key))
        bad += not ok
        print(f"{'ok      ' if ok else 'MISMATCH'} provenance signature (MARKET_DATA_KEY)")
    elif "signature" in prov:
        print("skipped  provenance signature (set MARKET_DATA_KEY to check it)")
    print(f"results_digest {digest[:16]}… (compare across runs: same inputs must give the same digest)")
    return 0 if bad == 0 else 1


def _evaluate(requests: Path, market_dir: Path, vt: datetime, max_age: float, out: Path, workers: int,
              allow_stale: bool, history: object, seed: int) -> int:  # fmt: skip
    t0 = time.perf_counter()
    md, minfo = _market(market_dir, vt, max_age)
    cfg = EngineConfig(allow_stale=allow_stale)
    br = run_batch(iter_lines(requests), out, md, cfg, workers)
    m = report.metrics(br)
    el = _elasticity(history, seed)
    showcase = None
    if br.showcase:
        raw, res = br.showcase
        showcase = {"request": raw, "result": res, "explain": explain(raw, res)}
    prov: dict[str, Any] = {
        "requests_sha256": None if str(requests) == "-" else _file_sha256(requests),
        "market_snapshot_sha256": minfo.get("sha256"),
        "valuations_sha256": br.output_sha256,
        "results_digest": br.results_digest,
        "numpy": np.__version__,
    }
    key = key_from_env()
    if key is not None:  # with a key, the hashes themselves can't be edited without detection
        prov["signature"] = sign(prov, key)
    meta = {"engine": ENGINE_VERSION, "requests_file": str(requests), "valuation_time": vt.isoformat(), "workers": workers,
            "python": sys.version.split()[0], "cpus": os.cpu_count(), "wall_s": round(time.perf_counter() - t0, 2),
            "provenance": prov}  # fmt: skip
    report.write(out, br, m, meta, minfo, el, showcase)
    _summary(br, m, minfo, el, out, meta)
    return 0 if br.ok else 1


def _summary(br, m: dict, minfo: dict, el: dict, out: Path, meta: dict) -> None:
    print("\n=== CAVEN bond valuation run ===")
    print(f"requests {m['requests']:,} | " + " ".join(f"{k}={v:,}" for k, v in sorted(m["status"].items())))
    print(f"throughput {m['throughput_per_s']:,}/s | latency p50 {m['latency_us']['p50']:.0f}us "
          f"p99 {m['latency_us']['p99']:.0f}us | wall {meta['wall_s']}s")  # fmt: skip
    print(f"market data: {minfo['state']} ({minfo['snapshot_id']}) events={minfo['events'] or 'none'}")
    p = br.parity
    if p.get("status") in ("OK", "FAIL"):
        print(
            f"QuantLib parity ({p['status']}, n={p['sample']}): "
            + ", ".join(f"{k} {v:.1e}" for k, v in p["max_abs_diff"].items())
        )
    else:
        print(f"QuantLib parity: {p.get('status')} ({p.get('reason')})")
    v = el["validation"] or {"coverage": 0, "replications": 0, "mean_bias": 0}
    print(
        f"elasticity CI95 coverage {100 * v['coverage']:.1f}% over {v['replications']} simulations (bias {v['mean_bias']:+.4f})"
    )
    print("run invariants: " + ("ALL HOLD " if br.ok else "FAILED ") + " ".join(f"[{k}: {s}]" for k, s in br.invariants.items()))
    for err in br.errors[:10]:
        print("  - " + err)
    for d in br.degraded:
        print("  DEGRADED: " + d)
    print(f"outputs: {out}/dashboard.html, report.json, valuations.jsonl")


def _int_in(lo: int, hi: int):
    def parse(s: str) -> int:
        try:
            v = int(s)
        except ValueError:
            raise argparse.ArgumentTypeError(f"must be an integer in [{lo}, {hi}]") from None
        if not lo <= v <= hi:
            raise argparse.ArgumentTypeError(f"must be an integer in [{lo}, {hi}]")
        return v

    return parse


def _hours(s: str) -> float:
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of hours > 0") from None
    if not math.isfinite(v) or v <= 0:  # NaN used to crash with a traceback
        raise argparse.ArgumentTypeError("must be a finite number of hours > 0")
    return v


def _read_history(path: Path) -> object:
    hist = strict_json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(hist, dict):
        raise ValueError("demand history must be an object of segments")
    return hist


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="caven")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", type=Path, default=Path("out"))
        p.add_argument("--workers", type=_int_in(1, 256), default=os.cpu_count() or 1)
        p.add_argument("--max-age-hours", type=_hours, default=24.0)
        p.add_argument("--allow-stale", action="store_true", help="value against stale market data (results are stamped)")
        p.add_argument("--seed", type=int, default=42)

    r = sub.add_parser("run", help="generate synthetic data, then evaluate it")
    r.add_argument("--requests", type=_int_in(1, 10_000_000), default=100_000)
    r.add_argument("--valuation-date", default="2026-12-04")
    r.add_argument("--data", type=Path, default=Path("data"))
    common(r)

    e = sub.add_parser("evaluate", help="value an existing requests file")
    e.add_argument("--requests", type=Path, required=True, help="JSONL file, or - for stdin")
    e.add_argument("--market-dir", type=Path, required=True)
    e.add_argument("--valuation-time", required=True, help="ISO timestamp with offset; freshness is measured from it")
    e.add_argument("--demand-history", type=Path, default=None)
    common(e)

    p = sub.add_parser("price", help="value one request and print the full calculation trace")
    p.add_argument("request", type=Path)

    el = sub.add_parser("elasticity", help="estimate demand elasticity from a history file")
    el.add_argument("history", type=Path)

    v = sub.add_parser("verify", help="re-hash a finished run's files against its report.json")
    v.add_argument("--out", type=Path, default=Path("out"))

    a = ap.parse_args(argv)
    if a.cmd == "verify":
        return _verify(a.out)
    if a.cmd == "price":
        try:
            raw = strict_json.loads(a.request.read_text())
        except (OSError, ValueError) as ex:
            print(f"cannot read request: {ex}", file=sys.stderr)
            return 2
        try:
            res = value_request(raw, None)
            out = {"result": res}
            if res["status"] == "OK":
                out["trace"] = explain(raw, res)
        except Exception as ex:  # same last line of defence as the batch pipeline
            print(f"internal error: {type(ex).__name__}", file=sys.stderr)
            return 1
        print(json.dumps(out, indent=2, default=str))
        return 0 if res["status"] == "OK" else 2
    if a.cmd == "elasticity":
        try:
            hist = _read_history(a.history)
        except (OSError, ValueError) as ex:
            print(f"cannot read history: {ex}", file=sys.stderr)
            return 2
        print(json.dumps(_elasticity(hist, 0, reps=0)["segments"], indent=2, default=str))
        return 0
    if a.cmd == "run":
        try:
            vd = date.fromisoformat(a.valuation_date)
            if not date(1950, 1, 1) <= vd <= date(2150, 12, 31):  # generated bonds run up to 40 years out
                raise ValueError
        except ValueError:
            print("--valuation-date must be an ISO date between 1950-01-01 and 2150-12-31", file=sys.stderr)
            return 2
        t = time.perf_counter()
        req = generator.write_requests(a.data / "requests.jsonl", a.requests, a.seed, vd)
        generator.write_market(a.data / "market", vd, a.seed, key_from_env())
        hist = generator.demand_history(a.seed)
        (a.data / "demand_history.json").write_text(json.dumps(hist))
        print(f"generated {a.requests:,} requests, market snapshots and demand history in {time.perf_counter() - t:.1f}s")
        vt = datetime(vd.year, vd.month, vd.day, 18, 0, tzinfo=generator.IST)
        return _evaluate(req, a.data / "market", vt, a.max_age_hours, a.out, a.workers, a.allow_stale, hist, a.seed)
    try:
        vt = datetime.fromisoformat(a.valuation_time)
        if vt.tzinfo is None:
            raise ValueError
    except ValueError:
        print("--valuation-time must be ISO 8601 with a UTC offset", file=sys.stderr)
        return 2
    if str(a.requests) != "-" and not a.requests.is_file():
        print(f"--requests: no such file: {a.requests}", file=sys.stderr)
        return 2
    try:
        hist = _read_history(a.demand_history) if a.demand_history else {}
    except (OSError, ValueError) as ex:
        print(f"cannot read --demand-history: {ex}", file=sys.stderr)
        return 2
    return _evaluate(a.requests, a.market_dir, vt, a.max_age_hours, a.out, a.workers, a.allow_stale, hist, a.seed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:  # workers ignore SIGINT; the pool has already killed them
        print("interrupted", file=sys.stderr)
        sys.exit(130)
