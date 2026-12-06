# CAVEN: Convention-Aware Valuation & Explainability Network

**Design principle:** every valuation is a reproducible calculation with an explicit convention profile, a validated market snapshot, a numerical trace and a provenance record. A number that cannot be verified is not returned.

```
 requests (file / stdin) ──► L1 TERM-SHEET GATEWAY   strict schema, no assumed conventions, caps ──► REJECTED + reason
                                      │
             ┌────────── process pool (self-healing, ordered) ───────────────────────────────┐
             │ L2 CONVENTION ENGINE   7 day counts · EOM rule · calendars · settlement          │
             │ L3 SCHEDULE ENGINE     backward generation · short stub · ICMA reference periods │
             │ L4 PRICING KERNEL      pure · stepwise discounting · closed-form risk · fsum      │
             │ L5 YIELD SOLVER        Newton → verified bisection → NOT_CONVERGED (no number)    │
             │ L6 MARKET/CURVE        zero curve · no extrapolation · rich/cheap spread          │
             │ L7 VALUATION VERIFIER  invariants V1–V7 on every result · manifest (SHA-256)      │
             └──────────────────────────────────────┬───────────────────────────────────────────┘
                                                    │ single writer
 MARKET DATA CHAIN  primary → secondary → last-good cache · freshness vs valuation time · HMAC
 ELASTICITY         separate module: log-log OLS, HC1 errors, NOT_ESTIMABLE, validated coverage
 RUN VERIFIER       R1–R6: exactly-once · unique · verified · deterministic re-check · adversarial · QuantLib parity
 REPORT             report.json · valuations.jsonl · dashboard.html (worked valuation with full trace)
```

The mathematical core (L2–L5) is pure Python plus numpy: no I/O, no clocks, no global state. It is executable and testable on its own, and is safe to run from any number of processes.

## Decision table

| Decision | Alternative considered | Why chosen | Performance | Reliability | Known limitation |
|---|---|---|---|---|---|
| Own pricing engine, **QuantLib only as an independent oracle** | Wrap QuantLib | Proves we understand the maths. The differential check is only meaningful if the implementations are independent | Ours is pure Python; QuantLib is C++ | Two independent implementations must agree to 1e-9 | QuantLib parity is checked on a sample per run (2,000), not every result |
| **IEEE binary64 + `math.fsum`** | `Decimal` everywhere | Price/yield needs `pow` and root-finding; Decimal is ~100× slower and no more exact for those. Error budget < 1e-11 per 100 | Fast | fsum is exactly rounded and order-independent, so results are reproducible across machines | Presentation rounding only, via Decimal half-even |
| **Stepwise discounting** at coupon frequency with ICMA reference periods | Single exponent t = ACT/365(settle, pay) | Matches street convention for ACT/ACT ICMA and matches QuantLib | Times precomputed once per (bond, settlement) | — | Other market quoting conventions (e.g. simple yield in the final period, Japanese simple yield) are not implemented and are rejected, not approximated |
| Newton + **verified bisection** fallback | Brent | Newton converges in 3–6 steps; bisection on a verified bracket cannot fail when flows ≥ 0 | 53 µs per solve (QuantLib: 107 µs) | Residual is checked before any yield is returned | Not applicable to bonds with negative flows (rejected) |
| Modular monolith + process pool | FastAPI + Postgres + Celery | The brief is a batch engine; services add failure modes without adding correctness | 1 process per core | Fewer moving parts | No HTTP API (CLI and stdin streaming instead) |
| Zero curve, **linear in zero rate, no extrapolation** | Splines, extrapolation | Deterministic and matches QuantLib `ZeroCurve(Linear)` | O(log n) lookup | A bond beyond the curve gets CURVE_DOES_NOT_COVER, not a guess | Curve bootstrapping from instruments is out of scope |
| Elasticity as a **separate** estimator | Folding demand into price | Fair value must not silently change with demand | 0.3 ms per fit | Refuses to estimate without enough data | Constant-elasticity model; synthetic history |

## Convention support matrix

| Convention | Supported | Algorithm (see `domain/daycount.py`) | Verified against QuantLib |
|---|---|---|---|
| ACT/360 | ✅ | days / 360 | `Actual360`, exact |
| ACT/365F | ✅ | days / 365 | `Actual365Fixed`, exact |
| 30/360 Bond Basis (ISDA 4.16(f)) | ✅ `30/360 BB` | D1 31→30; D2 31→30 only if D1 ≥ 30 | `Thirty360(BondBasis)`, exact |
| 30/360 US (SIA, with February rule) | ✅ `30/360 US` | Bond Basis + last-of-Feb → 30 | `Thirty360(USA)`, exact |
| 30E/360 Eurobond (4.16(g)) | ✅ `30E/360` | every 31st → 30 | `Thirty360(European)`, exact |
| ACT/ACT ISDA | ✅ | split at year ends, /365 or /366 | `ActualActual(ISDA)`, exact |
| ACT/ACT ICMA | ✅ | days / (reference period days × f); long periods split | `ActualActual(ISMA)`, exact |
| "ACT/ACT", "30/360", "ACT/365" (ambiguous) | ❌ **rejected** | names that map to several algorithms are refused | — |
| Frequencies | 1, 2, 4, 12 | — | — |
| Business-day conventions | Unadjusted, Following, ModifiedFollowing, Preceding | payment dates only; accrual stays unadjusted | ✅ |
| Schedules | backward from maturity, EOM rule, short front stub | — | ✅ dates identical |
| Ex-coupon (record date) | `ex_coupon_days` (calendar days before the payment date; must be shorter than the coupon period) | settling on/after the ex-date: coupon dropped from the buyer's flows, accrued negative | ✅ `exCouponPeriod`, 7 day counts × 4 frequencies, inside and around the window, yield and curve |
| Not supported (rejected) | floating/inflation/amortising bonds, business-day ex-coupon periods, long front stubs, call/put | — | — |

The differential test compared 130,000 random date pairs per day count and found max difference 0, and thousands of random bonds agreed to ~1e-12 per 100.

## Fallback matrix

| Component | Failure | Fallback | Traceable as |
|---|---|---|---|
| Market data | primary missing, invalid, forged, future-dated or for another date | secondary, then last-good cache | `market_data.events` |
| Market data | a source fails in an unexpected way | logged as a rejection of that source; the chain continues (a fuzz test asserts this guard is never actually needed) | `market_data.events` |
| Market data | only stale data | **STALE_DATA**: curve valuations refused (yields still priced) unless `--allow-stale`, then stamped STALE | state + per-result `curve.state` |
| Market data | nothing usable | DATA_UNAVAILABLE: curve block omitted, yield valuations continue | state |
| Curve | bond beyond last pillar | CURVE_DOES_NOT_COVER (no extrapolation) | per-result |
| Curve | request dated a different day from the curve | CURVE_DATE_MISMATCH: curve fair value refused, yield valuation still returned | per-result |
| Solver | Newton leaves domain or stalls | verified bisection | `solver.method`, `fallback_used` |
| Solver | Newton step or bisection mid-point overflows (deep negative yields on long bonds) | treated as price = +∞, which keeps the bracket ordered | `solver.method` |
| Solver | no bracket / no verified root | NOT_CONVERGED, **no number** | status |
| Verification | any V1–V7 fails | INVARIANT_VIOLATION, numbers withheld | status + violations |
| Worker process | killed (OOM, segfault, even mid-message) or stalled past `chunk_timeout` | its chunk re-runs on a fresh worker; if that dies too, or respawns run out, in-process | `degraded` |
| Run check with nothing to check | e.g. no OK valuation was sampled | reported **skipped**, never ok | `run_invariants` |
| Ctrl-C | operator interrupt | workers ignore SIGINT; the parent kills them and exits 130 | exit code |
| Unexpected exception | in one request | REJECTED "internal error", run continues | reason |
| QuantLib | not importable | parity reported **SKIPPED**, never passed | R6 |

## Threat model

| Threat | Mitigation |
|---|---|
| Malformed term sheets | strict schema; missing conventions rejected; dates, ranges and types validated; 100-year tenor cap |
| Malicious input files | strict parser on every untrusted file (NaN/Infinity/>15-digit integers refused before any float conversion), dates bounded to 1900–2200, 1 MB per-line cap enforced while reading (an oversized line never sits in memory), JSON depth errors caught, IDs and snapshot labels printable and length-capped (no terminal escape sequences), no `eval` (enforced by a test), no formulas executed |
| Bad command-line arguments | every numeric option range-checked (NaN, negatives, zero workers refused); missing files are a clean exit 2, never a traceback |
| Manipulated market data | range checks (−5%…50%), strictly increasing tenors, tz-aware `as_of`, future-dated rejected, optional **HMAC signature** (`MARKET_DATA_KEY`) |
| Stale data silently used | freshness measured against the valuation time; STALE_DATA explicit |
| Resource exhaustion | requests are read in 20k windows; the only per-request state kept for the whole run is the seen-id set (exact duplicate detection) and two compact arrays; per-call cost O(flows), holiday list ≤ 5,000, tenor ≤ 100 years |
| Dependency compromise | full transitive pin, `--no-deps` install, `pip check`, minimal image, non-root, `--network none --cap-drop ALL` |
| Output tampering | each result carries context and result SHA-256; the run re-values a sample and compares hashes; `report.json` records SHA-256 of inputs and outputs and `verify` re-checks them. With `MARKET_DATA_KEY` set, that provenance block is HMAC-signed, so rewriting outputs *and* their recorded hashes is caught too |
| Information leakage | dashboard is static with a CSP `default-src 'none'`; values are HTML-escaped |

## Invariants

**Per valuation (V1–V7):** see `src/verify/invariants.py`; each states the assumptions it applies under. For example, V5 "price strictly decreases in yield" applies only when all remaining flows are ≥ 0.

**Per run (R1–R6):** see `src/app/pipeline.py`. The process exits 1 if any fails.

| Invariant from the brief | Where | Proof |
|---|---|---|
| Cash-flow dates follow the contractual schedule | V1, `schedule.py` | `test_schedule.py`, QuantLib date-for-date |
| No cash flow beyond maturity | V1 | property test |
| The fast schedule (only coupons still owed) equals the full one | `cash_flows_after`, V1 checks the flows actually used (none missing at the front) | `test_schedule.py` (6,000 random bond/settlement pairs, all conventions, dense holidays), `test_checker_catches_violations.py` (missing front coupon) |
| Principal redemption per terms | V2 | property test, `test_checker_catches_violations.py` |
| Clean + accrued = dirty | V3 | property test |
| PV reconciles with sum of discounted flows | V4 (independent recomputation) | dashboard trace, mutation test |
| Price decreases as yield increases (positive flows) | V5 | metamorphic test |
| Solver satisfies residual tolerance | V7, solver | `test_solver.py` |
| Unsupported conventions never default | Gateway | `test_daycount.py`, edge cases |
| Market freshness enforced | provider chain | `test_market.py` |
| Identical contexts → identical results | R4, manifest | property test, run re-check |
| Concurrent valuations don't corrupt state | pure kernel, R1 | `test_system.py` (1 vs 2 workers, any window), `test_worker_faults.py` (killed mid-send, stalled, killed twice, respawns exhausted) |
| Invalid inputs fail safely | strict parser, gateway, catch-all, range-checked CLI | `test_hostile_inputs.py` (regressions + 1,500-case request fuzz), `test_market.py` (800-case market-file fuzz), `test_cli.py` (bad arguments); zero internal errors allowed |

## Assumptions register (decisions that would need confirmation in production)

1. Quoted yields follow the stepwise ICMA/street convention at coupon frequency (documented in `kernel.py`).
2. Accrual dates are unadjusted and payments adjusted. Some markets adjust accrual too; that is not supported and is not inferred.
3. Settlement counts business days from the trade date on the bond's own calendar (weekends plus listed holidays).
4. The market curve is supplied as continuously compounded zero rates at month tenors starting at tenor 0.
5. "Quantity demanded" means face amount bid or allotted per auction or segment. The demand data is synthetic, generated with known true elasticities so the estimator can be validated.
