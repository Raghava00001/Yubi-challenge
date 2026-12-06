# Benchmarks

Reproduce with `make bench` (or `python benchmarks/run_benchmarks.py`); the correctness table below with `python benchmarks/correctness_checks.py` (writes `benchmarks/correctness.json`). Raw numbers are in [`benchmarks/results.json`](../benchmarks/results.json).

**Environment:** cloud VM with 2 vCPU (x86_64), Python 3.13, numpy 2.5.3. **Workload:** synthetic requests (seed 42) spanning all 7 day counts, frequencies 1/2/4/12, all 4 payment conventions, EOM and stubs, random holidays, 8% zero-coupon bonds, maturities from 0.5 to 40 years, half yield-quoted and half price-quoted, and 2% adversarial requests. Every bond in five carries an ex-coupon rule. Each run includes the R4 determinism re-check (up to 1,000 re-valuations) and the R6 QuantLib parity check (up to 2,000).

| Requests | Workers | Wall (s) | Throughput (/s) | p50 / p99 per valuation (µs) | Peak RSS parent / worker (MB) | Run invariants |
|---:|---:|---:|---:|---:|---:|:---:|
| 10,000 | 2 | 3.7 | 2,723 | 323 / 3,221 | 113 / 111 | hold |
| 100,000 | 1 | 63.1 | 1,586 | 339 / 3,200 | 365 / – | hold |
| 100,000 | 2 | 34.4 | **2,907** | 356 / 3,397 | 176 / 238 | hold |
| **1,000,000 (10×)** | 2 | **363.3** | 2,753 | 364 / 3,440 | **351** / 250 | hold |

## What the numbers show

- **Run-to-run variation on this shared VM is about ±8%.** Repeated 100k runs with 2 workers measured between 2,907 and 3,361/s over the day; the table is one complete pass. When the hang-proof pool replaced `ProcessPoolExecutor`, old and new were run alternately, side by side: 3,131 vs 3,135/s (no measurable cost).
- **Parallel scaling is 1.8–2.0×** from 1 to 2 workers (1,586 → 2,907/s in this pass; 2.0× in earlier passes). Valuations share no state, and serialisation happens in the workers.
- **Memory is bounded** by the 20k-request window, not by input size: 351 MB parent peak at 1M, versus 365 MB for the single-process 100k run.
- **At 1M, throughput is 5% lower** than at 100k in this pass (2,753 vs 2,907/s; 11% in an earlier pass). That is within the VM's variation; it has not been profiled further.
- **Cost model** (100k run, OK valuations): latency ≈ **230 µs + 9.0 µs × remaining cash flows** (least-squares fit). Mean 33 flows per bond, about **100,000 cash flows valued per second** on 2 cores (3,000/s × 33). The p99 tail is the 40-year monthly bonds (480 flows). Cost is linear in flows, so throughput in valuations/s depends on the portfolio's mix.

## Correctness at speed (from the same runs)

| Check | Result |
|---|---|
| QuantLib parity, 2,000 sampled valuations per run | clean 2.1e-12 · accrued 1.2e-14 · modified duration 2.0e-13 · convexity 6.8e-12 · curve dirty 1.4e-12 (per 100) |
| Day counts vs QuantLib, 130k random date pairs per convention (incl. Feb 29, month-ends; ICMA on real coupon periods) | max difference **0.0** for all 7 |
| Yield solver, 5,000 random bonds incl. face 1,000,000 and yields −0.5% to 90% | **0 failures** (converged, price residual ≤ 1e-10 per 100, yield within its reported precision). Agrees with QuantLib's solver to 1.7e-10 where the price pins the yield; 59 deep-discount cases (30-year bonds at 60–90%) pin it only to 1e-5–4e-3, which each result reports as `yield_precision`. **68 µs/solve vs QuantLib 123 µs** (both called from Python; timings vary ±20% run to run) |
| Elasticity estimator, 500 simulated markets, true ε = −6 | 95% CI coverage **94.6%**, mean bias +0.016, 0.3 ms/fit |

## Optimisation log (each change re-verified: QuantLib parity unchanged, same result hashes)

| Change | Why it was slow | Effect |
|---|---|---|
| Vectorised closed-form sums (numpy terms + `math.fsum`) | per-flow Python list building, about 11 calls per valuation | kernel time 2.9 s → 0.96 s per 5k valuations (profiled) |
| Month-length table instead of `calendar.monthrange` | it computed an unused weekday about 290k times | schedule generation faster |
| `slots=True` cash-flow records | dataclass construction overhead per flow | small |
| Serialise results in workers, send summaries to the parent | 1-worker vs 2-worker scaling was poor | 2-worker scaling now 2.0× |
| Overall profiled time, same 5,000 requests | | 9.37 s → 6.81 s (−27%) |

**A measured non-win:** moving serialisation to the workers improved a 2-worker 100k run by only 4% at first. Per-flow work in the workers, not the parent, was the real cost. That's recorded in the AI audit, because the bottleneck assumption was wrong.
