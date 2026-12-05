"""Scaling benchmarks: throughput, latency and peak memory vs input size and worker count.

    python benchmarks/run_benchmarks.py                    # 10k, 100k, 1M valuations
    python benchmarks/run_benchmarks.py --sizes 10000 100000

Each configuration runs in a fresh process; results go to benchmarks/results.json.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ONE = r"""
import json, resource, sys, time
from datetime import datetime, timedelta
from pathlib import Path
from src.app.generator import IST
from src.app.pipeline import iter_lines, run_batch
from src.app.report import metrics
from src.market.providers import resolve_market_data
req, mkt, workers, out = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4])
md = resolve_market_data([("primary", mkt / "primary.json")], datetime(2026, 12, 4, 18, 0, tzinfo=IST), timedelta(hours=24))
t = time.perf_counter()
br = run_batch(iter_lines(req), out, md, workers=workers)
wall = time.perf_counter() - t
m = metrics(br)
print(json.dumps({"requests": br.n_input, "wall_s": round(wall, 2), "ok": br.ok, "priced": br.status["OK"],
                  "throughput": round(br.n_input / wall, 1), "p50_us": m["latency_us"]["p50"], "p99_us": m["latency_us"]["p99"],
                  "parent_peak_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
                  "worker_peak_mb": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024)}))
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", type=int, nargs="+", default=[10_000, 100_000, 1_000_000])
    ap.add_argument("--workers", type=int, nargs="+", default=sorted({1, os.cpu_count() or 1}))
    ap.add_argument("--tmp", type=Path, default=Path("/tmp/caven-bench"))
    a = ap.parse_args()
    from src.app.generator import write_market, write_requests

    vd = date(2026, 12, 4)
    write_market(a.tmp / "market", vd, 42)
    rows = []
    for n in a.sizes:
        req = a.tmp / f"req_{n}.jsonl"
        if not req.exists():
            t = time.perf_counter()
            write_requests(req, n, 42, vd)
            print(f"generated {n:,} requests in {time.perf_counter() - t:.1f}s", file=sys.stderr)
        for w in a.workers if n == 100_000 else [max(a.workers)]:
            res = subprocess.run([sys.executable, "-c", ONE, str(req), str(a.tmp / "market"), str(w), str(a.tmp / f"o_{n}_{w}")],
                                 cwd=ROOT, capture_output=True, text=True, check=True)  # fmt: skip
            r = json.loads(res.stdout.strip().splitlines()[-1]) | {"workers": w}
            rows.append(r)
            print(
                f"{n:>9,} req  {w} workers  {r['wall_s']:7.1f}s  {r['throughput']:>8,.0f}/s  ok={r['ok']}",
                file=sys.stderr,
            )
    env = {"python": platform.python_version(), "cpus": os.cpu_count(), "machine": platform.machine()}
    (ROOT / "benchmarks" / "results.json").write_text(json.dumps({"env": env, "runs": rows}, indent=2))
    print("| Requests | Workers | Wall (s) | Throughput (/s) | p50 / p99 (µs) | Peak RSS parent / worker (MB) | Invariants |")
    print("|---:|---:|---:|---:|---:|---:|:---:|")
    for r in rows:
        print(
            f"| {r['requests']:,} | {r['workers']} | {r['wall_s']} | {r['throughput']:,.0f} "
            f"| {r['p50_us']:.0f} / {r['p99_us']:.0f} "
            f"| {r['parent_peak_mb']} / {r['worker_peak_mb']} | {'hold' if r['ok'] else 'FAIL'} |"
        )


if __name__ == "__main__":
    main()
