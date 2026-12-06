# Benchmarks

Reproduce with `make bench` (or `python benchmarks/run_benchmarks.py`); the correctness table below with `python benchmarks/correctness_checks.py` (writes `benchmarks/correctness.json`). Raw numbers are in [`benchmarks/results.json`](../benchmarks/results.json).

**Environment:** cloud VM with 2 vCPU (x86_64), Python 3.13, numpy 2.5.3. **Workload:** synthetic requests (seed 42) spanning all 7 day counts, frequencies 1/2/4/12, all 4 payment conventions, EOM and stubs, random holidays, 8% zero-coupon bonds, maturities from 0.5 to 40 years, half yield-quoted and half price-quoted, and 2% adversarial requests. Every bond in five carries an ex-coupon rule. Each run includes the R4 determinism re-check (up to 1,000 re-valuations) and the R6 QuantLib parity check (up to 2,000).

| Requests | Workers | Wall (s) | Throughput (/s) | p50 / p99 per valuation (µs) | Peak RSS parent / worker (MB) | Run invariants |
|---:|---:|---:|---:|---:|---:|:---:|
| 10,000 | 2 | 2.9 | 3,411 | 215 / 2,205 | 110 / 96 | hold |
| 100,000 | 1 | 46.0 | 2,173 | 230 / 2,417 | 339 / – | hold |
| 100,000 | 2 | 23.7 | **4,229** | 228 / 2,382 | 171 / 217 | hold |
| **1,000,000 (10×)** | 2 | **243.4** | 4,108 | 236 / 2,393 | **291** / 226 | hold |

## What the numbers show

- **Run-to-run variation on this shared VM is about ±8%**, so compare passes, not single runs. The table is one complete pass on the final code.
- **The last optimisation pass made it 35% faster with identical results:** 3,136 → 4,229/s at 100k (2 workers) and 2,848 → 4,108/s at 1M. Every one of the 100,000 results kept its hash: the run's `results_digest` is `bd9cbab53e7586e0` before and after. See the log below.
- **Parallel scaling is 1.95×** from 1 to 2 workers (2,173 → 4,229/s). Valuations share no state, and serialisation happens in the workers.
- **At 1M, throughput holds:** 4,108/s, 3% below 100k, inside the VM's variation.
- **Memory grows slowly with input size, and the reason is known.** Requests are read in 20k windows; the only per-request state kept for the whole run is the set of seen request ids (exact duplicate detection for R2: about 86 MB per million ids) plus compact latency and spread arrays (16 bytes per request). Parent peak: 171 MB at 100k, 291 MB at 1M (2 workers); workers stay flat at about 220 MB. A spill-to-disk id set would make it fully constant; it isn't needed at this scale.
- **Cost model** (100k run, OK valuations): latency ≈ **159 µs + 6.6 µs × remaining cash flows** (least-squares fit; was 230 µs + 9.0 µs). Mean 33 flows per bond, about **140,000 cash flows valued per second** on 2 cores.

## Correctness at speed (from the same runs)

| Check | Result |
|---|---|
| QuantLib parity, 2,000 sampled valuations per run | clean 2.1e-12 · accrued 1.2e-14 · modified duration 2.0e-13 · convexity 6.8e-12 · curve dirty 1.4e-12 (per 100) |
| Day counts vs QuantLib, 130k random date pairs per convention (incl. Feb 29, month-ends; ICMA on real coupon periods) | max difference **0.0** for all 7 |
| Yield solver, 5,000 random bonds incl. face 1,000,000 and yields −0.5% to 90% | **0 failures** (converged, price residual ≤ 1e-10 per 100, yield within its reported precision). Agrees with QuantLib's solver to 1.7e-10 where the price pins the yield; 59 deep-discount cases (30-year bonds at 60–90%) pin it only to 1e-5–4e-3, which each result reports as `yield_precision`. **53 µs/solve vs QuantLib 107 µs** (both called from Python; timings vary ±20% run to run) |
| Elasticity estimator, 500 simulated markets, true ε = −6 | 95% CI coverage **94.6%**, mean bias +0.016, 0.3 ms/fit |

## Optimisation log (each change re-verified: QuantLib parity unchanged, same result hashes)

| Change | Why it was slow | Effect |
|---|---|---|
| Vectorised closed-form sums (numpy terms + `math.fsum`) | per-flow Python list building, about 11 calls per valuation | kernel time 2.9 s → 0.96 s per 5k valuations (profiled) |
| Month-length table instead of `calendar.monthrange` | it computed an unused weekday about 290k times | schedule generation faster |
| `slots=True` cash-flow records | dataclass construction overhead per flow | small |
| Serialise results in workers, send summaries to the parent | 1-worker vs 2-worker scaling was poor | 2-worker scaling now 2.0× |
| Overall profiled time, same 5,000 requests | | 9.37 s → 6.81 s (−27%) |
| **Pass 2 (Dec 6), guarded by `results_digest`:** | | |
| Build only the coupons still owed (`cash_flows_after`) | the schedule was generated from issue, including years already paid: 41% of the profile | exact: equals the full schedule's future part (6,000-pair test); V1 now checks the flows actually used |
| One-logarithm overflow bound instead of `np.errstate` | the context manager was entered ~330k times per 10k valuations | same results; overflow still raises |
| Discount factors cached by date on the immutable curve | ~3.3M lookups per 100k run over ~15k distinct dates | same floats, computed once |
| Net effect | | single worker 2,085 → 2,506/s in-process; 100k with 2 workers 3,136 → 4,229/s; digest unchanged |

**A measured non-win:** moving serialisation to the workers improved a 2-worker 100k run by only 4% at first. Per-flow work in the workers, not the parent, was the real cost. That's recorded in the AI audit, because the bottleneck assumption was wrong.
