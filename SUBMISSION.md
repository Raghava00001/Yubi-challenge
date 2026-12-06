**Submission Header:** Problem 1: High-Precision Bond Pricing Engine
**Candidate Name:** CH. A S V Raghavendra Rao
**Institution & Roll Identifier:** VIT-AP University | 23BCE7505
**GitHub Repository Link:** https://github.com/Raghava00001/Yubi-challenge-bond
**Target Commit Hash:** 66b33e840c78

## 1. Problem Definition
Value fixed-rate bonds from term sheets and market data: day counts, schedules, clean/dirty prices, yields, risk, curve fair value and demand elasticity. Deterministically, fast, and verifiably correct on unseen and hostile inputs, because a wrong price is worse than none.

## 2. Solution Approach
1. Requests (term sheet, trade date, yield or price quote) arrive as JSONL (file or stdin).
2. The gateway rejects missing or ambiguous conventions with a reason.
3. The engine builds the schedule, prices, solves the yield, and computes risk, scenarios and curve fair value (rich/cheap spread).
4. Every result passes invariants V1–V7 and carries SHA-256 hashes of its context and output; failures withhold numbers.
5. Each run re-values a sample, cross-checks another against QuantLib, and exits non-zero on any violation.

**Key trade-off:** a from-scratch engine verified *differentially* against QuantLib, rather than wrapping it. Independent implementations agreeing to 1e-12 is evidence.

## 3. User Interface
CLI summary; `price` prints a calculation trace; static `dashboard.html` shows invariants, QuantLib parity, provenance, a worked valuation with its cash-flow trace, and elasticity CIs.

## 4. System Architecture & Technical Approach
- **Conventions:** ACT/360, ACT/365F, 30/360 Bond Basis and US, 30E/360, ACT/ACT ISDA and ICMA, each a separate algorithm; ambiguous names like "30/360" are refused.
- **Schedules:** generated backward from maturity, with EOM rule, short front stub, unadjusted accrual, adjusted payments and ex-coupon record dates (negative accrued).
- **Kernel:** P = Σ CFᵢ·(1+y/f)^(−f·tᵢ) with stepwise ICMA times computed once per (bond, settlement). Closed-form vectorised risk. Binary64 with exactly rounded `math.fsum`; rounding only at presentation.
- **Solver:** Newton, then bisection on a verified bracket, then NOT_CONVERGED (no number). Tolerance per 100 face.
- **Market data:** primary → secondary → last-good cache; freshness measured against valuation time; STALE_DATA explicit; optional HMAC signatures; zero curve never extrapolates.
- **Elasticity:** ln Q = a + ε·ln P + β·benchmark yield, OLS, HC1 errors; NOT_ESTIMABLE when unidentified.
- **Concurrency:** pure functions in a hang-proof process pool (per-worker pipes, watchdog, retry). Results are identical for any worker count, proven by a `results_digest`.
- **Security:** strict JSON parser, range-checked CLI, hashed outputs with `verify`, non-root network-less container.

## 5. Invariants, Concurrency & Edge Conditions
- **Per valuation:** V1 contiguous schedule, no flow after maturity; V2 one correct redemption; V3 clean + accrued = dirty; V4 price equals independently recomputed discounted flows; V5 price strictly decreasing in yield (flows ≥ 0); V6 accrued within [0, next coupon], or [−next coupon, 0] ex-coupon; V7 solved yield reproduces the quote.
- **Per run:** R1 exactly-once; R2 unique ids; R3 verified; R4 deterministic re-check; R5 adversarial requests rejected; R6 QuantLib parity.

198 tests (95% coverage): golden, property-based, metamorphic, QuantLib differential (incl. ex-coupon), leap years, stubs, extreme yields, request and market-file fuzzing, worker kills, stale data, and checker mutation tests.

## 6. Empirical Benchmarks
2 vCPU, Python 3.13, seed 42; synthetic requests across all conventions, 2% adversarial.
- **100k valuations:** 31.9 s on 2 workers (3,136/s), 59.5 s on 1 (1,682/s); ±8% between runs.
- **Cost model:** ≈ 230 µs + 9 µs per cash flow; about 100k flows/s.
- **QuantLib parity (2,000/run):** clean 2e-12, accrued 1e-14, duration 2e-13, convexity 1e-11, curve 1e-12.
- **Day counts:** 0.0 difference on 130k date pairs each.
- **Solver:** 0 failures in 5,000 random cases; 68 µs per solve (QuantLib: 123 µs).
- **Elasticity:** 95% CI coverage 94.6% over 500 simulations.

## 7. Trade-off Analysis & Scalability Limits
- **Scope:** fixed-rate bullets. Floaters, amortisers, callables and long stubs are rejected, not approximated.
- **At 10× (1M measured):** 2,848/s; parent memory 286 MB, growing only with the seen-id set. Next: partition by bond, cache schedules, compile the per-flow loop.

## 8. AI Assistance Audit Log
Tool: Claude (Anthropic) for code, tests and docs, reviewed and directed by me. Flaws it introduced, caught by testing or review:
1. **The stub reference period ignored the end-of-month rule**, mispricing EOM stubs by 0.016 per 100; caught by QuantLib parity.
2. **The solver tolerance was absolute in currency.** 1,000,000-face bonds never converged; caught by randomised tests.
3. **Implied yields weren't bounds-checked:** a near-maturity bond quoted at 60 implied 10¹⁰ %; V5 withheld it.
4. **Its "self-healing" pool could hang forever:** `ProcessPoolExecutor` stalls if a worker dies mid-send (an end-to-end kill test hung 3/3). Replaced; tests now kill and stall workers.
5. **Hostile input crashed it:** `face: 10^400`, `frequency: 2.0`, `day_count: []`, a market file dated 9999, `--max-age-hours nan`. Found by probes and fuzzing; now clean rejections.
6. **Overclaims:** "byte-identical" output (latency differs), a documented rounding function never called, and run checks saying "ok" after examining nothing. Corrected.
