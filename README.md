# CAVEN: a high-precision bond pricing engine

**Yubi Engineering Campus Challenge, Problem 1.** A deterministic, high-throughput engine that values fixed-rate bonds from term sheets and market data. It handles seven day-count conventions, real cash-flow schedules (stubs, end-of-month, holidays), clean/dirty prices, yields, risk, curve fair value and price elasticity of demand. Every valuation is verified before it is released and carries a reproducibility hash.

```
make run      # build the image, generate 100k valuation requests, value, verify, report (~38 s on 2 vCPU, plus image build)
```

**What makes it trustworthy:**

- **Independently verified maths.** The engine is written from scratch, and every run re-prices a sample with **QuantLib** (a separate C++ library) and requires agreement within 1e-8. Measured agreement is about **2e-12 per 100 face**.
- **Seven day-count conventions with exact parity** to QuantLib: 0.0 difference on 130,000 random date pairs each.
- **Every result is checked** by invariants V1–V7. A result that fails is withheld, never returned.
- **No silent guessing.** Ambiguous conventions, stale market data, unreachable prices and curve extrapolation are all refused explicitly, with a reason.
- **Measured, reproducible runs.** 100k valuations in about 32–34 s (38 s including data generation); output is byte-identical for any worker count; QuantLib parity and a deterministic re-check run on every batch.
- **Tests:** 121 tests at 95% coverage (unit, golden, property-based, metamorphic, differential, system and fault-injection). ruff and mypy are clean.

## Run it

| Command | What it does |
|---|---|
| `make run` | Docker: generate requests, market snapshots and demand history (seed 42), value 100k requests, verify, write `out/` |
| `make test` | Run all tests inside the image |
| `make local` / `make local-test` | The same without Docker (`pip install --no-deps -r requirements.txt`, Python 3.12+) |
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
```

Exit codes: `0` ok · `1` a run invariant failed · `2` invalid input or configuration. Set `MARKET_DATA_KEY` to require HMAC-signed market snapshots.

> **How this was verified:** every command above was run end to end from a fresh clone, in a clean virtualenv built only from the pinned `requirements.txt`. The Docker image is built and exercised by CI on every push (`.github/workflows/ci.yml`: lint, types, tests with coverage, tests in the image, a timed `make run`, and the run's invariants); the repository's Actions tab shows the latest result.

## Outputs (`out/`)

| File | Contents |
|---|---|
| `dashboard.html` | Run invariants, QuantLib parity table, market-data provenance and fallback events, a **worked valuation** (results, risk, scenarios, price-yield chart, full cash-flow trace that sums to the dirty price), elasticity estimates with confidence intervals, and rejection reasons |
| `valuations.jsonl` | One result per request, in input order: status, prices, yield, accrued, duration, convexity, DV01, scenarios, curve fair value and spread, solver diagnostics, manifest (context and result SHA-256) |
| `report.json` | All metrics, run invariants, parity, market-data events, elasticity and validation |

## Request format

```json
{"request_id": "EXAMPLE-1", "trade_date": "2026-12-04",
 "quote": {"type": "clean_price", "value": 98.75},
 "bond": {"bond_id": "GSEC-7.18-2034", "face": 100, "coupon_rate": 0.0718, "frequency": 2,
          "issue_date": "2024-07-22", "maturity_date": "2034-07-22", "day_count": "30/360 BB",
          "payment_convention": "Following", "end_of_month": false, "settlement_days": 1,
          "holidays": ["2026-12-25"], "redemption_pct": 100}}
```

`quote.type` is `yield` (decimal, compounded at the coupon frequency) or `clean_price` (per 100). Every convention field is **required**; nothing is assumed. Day counts: `ACT/360`, `ACT/365F`, `30/360 BB`, `30/360 US`, `30E/360`, `ACT/ACT ISDA`, `ACT/ACT ICMA`.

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
  app/         valuation.py (request → verified result + manifest) · pipeline.py (windows, pool, R1–R6)
               generator.py · explain.py · report.py
  main.py      CLI
tests/         unit · edge_cases · invariants (properties, metamorphic, QuantLib parity, system, test-the-tester)
benchmarks/    run_benchmarks.py, results.json
```

See [SUBMISSION.md](SUBMISSION.md) for the write-up and [docs/BENCHMARKS.md](docs/BENCHMARKS.md) for performance.
