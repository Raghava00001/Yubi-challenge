# CAVEN: a high-precision bond pricing engine

**Yubi Engineering Campus Challenge, Problem 1.** A deterministic, high-throughput engine that values fixed-rate bonds from term sheets and market data. It handles seven day-count conventions, real cash-flow schedules (stubs, end-of-month, holidays), clean/dirty prices, yields, risk, curve fair value and price elasticity of demand. Every valuation is verified before it is released and carries a reproducibility hash.

```
make run      # build the image, generate 100k valuation requests, value, verify, report (~27 s on 2 vCPU, plus image build)
```

**What makes it trustworthy:**

- **Independently verified maths.** The engine is written from scratch, and every run re-prices a sample with **QuantLib** (a separate C++ library) and requires agreement within 1e-8. Measured agreement is about **2e-12 per 100 face**.
- **Seven day-count conventions with exact parity** to QuantLib: 0.0 difference on 130,000 random date pairs each.
- **Every result is checked** by invariants V1–V7. A result that fails is withheld, never returned.
- **No silent guessing.** Ambiguous conventions, stale market data, unreachable prices and curve extrapolation are all refused explicitly, with a reason.
- **Record dates (ex-coupon periods)** as on UK gilts and Indian G-secs: the coupon leaves the buyer's flows and accrued turns negative, matched to QuantLib's `exCouponPeriod` across all 7 day counts and 4 frequencies.
- **Measured, reproducible runs.** 100k valuations in about 24 s on 2 vCPU (4,229/s; 1M at 4,108/s), plus ~3 s data generation. A profile-guided pass made it 35% faster with all 100,000 results bit-identical. Results are identical for any worker count (only the measured `latency_us` field differs), proven by a `results_digest` in `report.json`; `verify` re-hashes a run's files to detect later edits.
- **Hostile input is rejected, not crashed on.** A strict JSON parser refuses NaN, Infinity and integers over 15 digits; fuzz tests push mutated requests (1,500 cases) and market files (800) through the engine and allow zero internal errors; every command-line argument is range-checked.
- **A dying worker can't hang a run.** Workers have private pipes and a watchdog; tests kill one mid-send, stall one, and kill one repeatedly, and the output still matches an undisturbed run.
- **Tests:** 221 tests (unit, golden, property-based, metamorphic, differential, fuzz, architecture, system and fault-injection) at 95% line coverage; the worker loop runs in child processes, which coverage does not count. ruff and mypy are clean.

## How a request flows

```
 requests.jsonl / stdin                 market snapshots (primary, secondary, last-good cache)
        │                                        │
        ▼                                        ▼
 infra/strict_json   NaN, Infinity, huge   market/providers   signature (HMAC), freshness vs
        │            ints refused                │            valuation time, curve date; first
        ▼                                        │            good source wins, every refusal logged
 domain/instrument   term-sheet gateway:         │
        │            missing or ambiguous        │
        │            conventions -> REJECTED     │
        ▼                                        ▼
 domain/schedule     backward schedule, stubs, EOM, holidays, record dates
        │
        ▼
 pricing/kernel ──► pricing/solver (Newton -> verified bisection -> NOT_CONVERGED)
        │      └──► pricing/curve_pricing (fair value, rich/cheap spread; same-day curve, no extrapolation)
        ▼
 verify/invariants   V1–V7 on every result; a failure withholds the numbers
        │
        ▼
 app/pipeline        windows of 20k lines -> app/workers (own pipes per worker, watchdog,
        │            retry on a fresh worker, then in-process) -> results in input order
        ▼
 run checks R1–R6    exactly-once, unique ids, re-valuation from scratch, QuantLib sample
        │
        ▼
 out/                valuations.jsonl · report.json (+ provenance hashes) · dashboard.html
```

The layer rules in this picture are enforced by `tests/unit/test_architecture.py`: `domain` imports no other layer, QuantLib is imported only by `verify/parity.py`, and there's no `eval`, bare `except` or stray `print`.

## Every feature checked end to end

`python benchmarks/e2e_scenarios.py` drives the real CLI the way an operator would (subprocesses, files on disk) and checks exit codes and `report.json`. Latest run: **19/19 pass**.

| Scenario | What happens |
|---|---|
| One-command run with signed market data | exit 0, R1–R6 all hold |
| Primary snapshot missing / tampered (HMAC fails) / NaN inside / dated 9999 | refused with the reason logged; secondary used |
| Primary and secondary both missing | last-good cache used |
| Curve dated for another day | refused; DATA_UNAVAILABLE; yields still priced |
| Data older than `--max-age-hours` | STALE_DATA: curve valuations refused; with `--allow-stale` priced and stamped STALE |
| No market data at all | DATA_UNAVAILABLE; run completes, invariants hold |
| Streaming from stdin | same `results_digest` as the file run |
| Worker processes SIGKILLed 3 times mid-run | every line answered once; same `results_digest` as an undisturbed run |
| Ctrl-C mid-run | exit 130, no traceback, no orphan worker processes |
| Output edited after the run | `verify` exits 1 (with `MARKET_DATA_KEY`, also when the recorded hashes were rewritten to match) |
| `price` on a bond; on an ex-coupon settlement; with `"30/360"` | trace sums to the dirty price; negative accrued; refused (exit 2) |
| `elasticity` | estimates with 95% confidence intervals |

`python benchmarks/correctness_checks.py` regenerates the day-count and solver numbers quoted below.

## Run it

| Command | What it does |
|---|---|
| `make run` | Docker: generate requests, market snapshots and demand history (seed 42), value 100k requests, verify, write `out/` |
| `make test` | Run all tests inside the image |
| `make local` / `make local-test` | The same without Docker (`pip install --no-deps -r requirements.txt`, Python 3.12+) |
| `make verify` | Re-hash `out/` against the provenance in `report.json` (tamper check) |
| `make lint` · `make bench` | ruff + mypy · scaling benchmarks 10k / 100k / 1M ([results](docs/BENCHMARKS.md)) |

```bash
# one bond, full calculation trace (every flow, discount factor, PV and share of price)
python -m src.main price examples/request.json

# your own requests and market data; freshness is measured from --valuation-time, never the clock
python -m src.main evaluate --requests my.jsonl --market-dir my_market/ --valuation-time 2026-12-04T18:00:00+05:30

# streaming: value a live feed from stdin
tail -f feed.jsonl | python -m src.main evaluate --requests - --market-dir m/ --valuation-time 2026-12-04T18:00:00+05:30

# price elasticity of demand from a history file
python -m src.main elasticity examples/demand_history.json

# tamper check: re-hash out/ against the provenance recorded in report.json (exit 1 on mismatch)
python -m src.main verify
```

Exit codes: `0` ok · `1` a run invariant failed · `2` invalid input or configuration. Set `MARKET_DATA_KEY` to require HMAC-signed market snapshots.

> **How this was verified:** every command above was run end to end from a fresh clone, in a clean virtualenv built only from the pinned `requirements.txt`. The Docker image is built and exercised by CI on every push (`.github/workflows/ci.yml`: lint, types, tests with coverage, tests in the image, a timed `make run`, and the run's invariants); the repository's Actions tab shows the latest result.

## Outputs (`out/`)

| File | Contents |
|---|---|
| `dashboard.html` | Run invariants, QuantLib parity table, market-data provenance and fallback events, a **worked valuation** (results, risk, scenarios, price-yield chart, full cash-flow trace that sums to the dirty price), elasticity estimates with confidence intervals, and rejection reasons |
| `valuations.jsonl` | One result per request, in input order: status, prices, yield, accrued, duration, convexity, DV01, scenarios, curve fair value and spread, solver diagnostics, manifest (context and result SHA-256) |
| `report.json` | All metrics, run invariants, parity, market-data events, elasticity and validation; `meta.provenance` holds SHA-256 of the requests, market snapshot and valuations file, plus the worker-independent `results_digest` |

## Request format

```json
{"request_id": "EXAMPLE-1", "trade_date": "2026-12-04",
 "quote": {"type": "clean_price", "value": 98.75},
 "bond": {"bond_id": "GSEC-7.18-2034", "face": 100, "coupon_rate": 0.0718, "frequency": 2,
          "issue_date": "2024-07-22", "maturity_date": "2034-07-22", "day_count": "30/360 BB",
          "payment_convention": "Following", "end_of_month": false, "settlement_days": 1,
          "holidays": ["2026-12-25"], "redemption_pct": 100, "ex_coupon_days": 0}}
```

`quote.type` is `yield` (decimal, compounded at the coupon frequency) or `clean_price` (per 100). Every convention field is **required**; nothing is assumed. Optional: `holidays`, `redemption_pct` (default 100), `ex_coupon_days` (calendar days before payment, 0–31 and shorter than the coupon period; default 0 = no record date). Day counts: `ACT/360`, `ACT/365F`, `30/360 BB`, `30/360 US`, `30E/360`, `ACT/ACT ISDA`, `ACT/ACT ICMA`.

Market snapshots (`primary.json`, `secondary.json`) hold continuously compounded zero rates at month tenors from tenor 0, with a tz-aware `as_of`. See `src/market/curve.py`.

## Architecture

The engine is a layered modular monolith; full detail is in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** (decision table, convention matrix, fallback matrix, threat model, invariant matrix, assumptions register).

```
src/
  domain/      dates.py (calendars, EOM) · daycount.py (7 conventions) · instrument.py (term-sheet gateway)
               schedule.py (backward generation, stubs, ICMA reference periods, accrued)
  pricing/     kernel.py (pure pricing + closed-form risk) · solver.py (Newton → verified bisection)
               curve_pricing.py (curve fair value)
  market/      curve.py (snapshot validation, zero curve) · providers.py (fallback chain, freshness, HMAC)
  analytics/   elasticity.py (log-log OLS, HC1, NOT_ESTIMABLE)
  verify/      invariants.py (V1–V7) · parity.py (QuantLib differential check)
  infra/       strict_json.py (parser for every untrusted input: no NaN/Infinity/huge integers)
  app/         valuation.py (request → verified result + manifest) · pipeline.py (windows, R1–R6)
               workers.py (hang-proof process pool: per-worker pipes, watchdog, retry)
               generator.py · explain.py · report.py
  main.py      CLI
tests/         unit · edge_cases · invariants (properties, metamorphic, QuantLib parity, system, test-the-tester)
benchmarks/    run_benchmarks.py, results.json
```

See [SUBMISSION.md](SUBMISSION.md) for the write-up and [docs/BENCHMARKS.md](docs/BENCHMARKS.md) for performance.
