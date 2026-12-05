# Benchmarks

Reproduce with `make bench` (or `python benchmarks/run_benchmarks.py`). Raw numbers are in [`benchmarks/results.json`](../benchmarks/results.json).

**Environment:** cloud VM with 2 vCPU (x86_64), Python 3.13, numpy 2.5.3. **Workload:** synthetic requests (seed 42) spanning all 7 day counts, frequencies 1/2/4/12, all 4 payment conventions, EOM and stubs, random holidays, 8% zero-coupon bonds, maturities from 0.5 to 40 years, half yield-quoted and half price-quoted, and 2% adversarial requests. Each run includes the R4 determinism re-check (up to 1,000 re-valuations) and the R6 QuantLib parity check (up to 2,000).

| Requests | Workers | Wall (s) | Throughput (/s) | p50 / p99 per valuation (µs) | Peak RSS parent / worker (MB) | Run invariants |
|---:|---:|---:|---:|---:|---:|:---:|
| 10,000 | 2 | 3.8 | 2,610 | 343 / 3,311 | 116 / 120 | hold |
| 100,000 | 1 | 63.7 | 1,571 | 343 / 3,324 | 365 / – | hold |
| 100,000 | 2 | 31.7 | **3,152** | 333 / 3,150 | 179 / 251 | hold |
| **1,000,000 (10×)** | 2 | **364.7** | 2,742 | 357 / 4,439 | **348** / 262 | hold |

## What the numbers show

- **Parallel scaling is 2.0×** from 1 to 2 workers (1,571 → 3,152/s). Valuations share no state, and serialisation happens in the workers, so the parent is not a bottleneck.
- **Memory is bounded** by the 20k-request window, not by input size: 348 MB at 1M, the same as at 100k.
- **At 1M, throughput is 13% lower** than at 100k (2,742 vs 3,152/s). Both sit between 10k and 100k behaviour; the cause has not been profiled, so no explanation is offered here.
- **Cost model** (100k run, OK valuations): latency ≈ **273 µs + 10.2 µs × remaining cash flows**. Mean 33 flows per bond, about **90,000 cash flows valued per second** on 2 cores. The p99 tail is the 40-year monthly bonds (480 flows). Cost is linear in flows, so throughput in valuations/s depends on the portfolio's mix.

## Correctness at speed (from the same runs)

| Check | Result |
|---|---|
| QuantLib parity, 2,000 sampled valuations per run | clean 2.1e-12 · accrued 1.2e-14 · modified duration 2.0e-13 · convexity 6.8e-12 · curve dirty 1.4e-12 (per 100) |
| Day counts vs QuantLib, 130k random date pairs per convention (incl. Feb 29, month-ends) | max difference **0.0** for all 7 |
| Yield solver, 5,000 random bonds incl. face 1,000,000 and yields −0.5% to 90% | 0 failures; agrees with QuantLib's own solver to 4e-9; **44 µs/solve vs QuantLib 72 µs** |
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
