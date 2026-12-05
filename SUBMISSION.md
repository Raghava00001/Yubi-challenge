**Submission Header:** Problem 1: High-Precision Bond Pricing Engine
**Candidate Name:** CH. A S V Raghavendra Rao
**Institution & Roll Identifier:** VIT-AP University | 23BCE7505
**GitHub Repository Link:** https://github.com/Raghava00001/Yubi-challenge-bond
**Target Commit Hash:** 9fa370f103a1

## 1. Problem Definition
Value fixed-rate bonds from term sheets and market data: day counts, schedules (stubs, month-ends, holidays), clean/dirty prices, yields, risk, curve fair value and demand elasticity. Deterministically, fast, and verifiably correct on unseen and hostile inputs, because a wrong price is worse than none.

## 2. Solution Approach
1. Requests (term sheet, trade date, yield or price quote) arrive as JSONL from a file or stdin.
2. The gateway rejects missing or ambiguous conventions with a reason; nothing is assumed.
3. The engine builds the schedule, prices, solves the yield and computes risk, scenarios and curve fair value with a rich/cheap spread.
4. Every result passes invariants V1–V7 and carries SHA-256 hashes of its context and output; failures withhold numbers.
5. Each run re-values a sample from scratch, cross-checks another sample against QuantLib, and exits non-zero on any violation.

**Key trade-off:** a from-scratch engine verified *differentially* against QuantLib, rather than wrapping it. Wrapping proves nothing; two independent implementations agreeing to 1e-12 is evidence.

## 3. User Interface
CLI summary; `price` prints a full calculation trace; static `dashboard.html` shows invariants, parity, market-data provenance, a worked valuation (cash-flow table summing to the dirty price, price-yield chart, scenarios) and elasticity CIs.

## 4. System Architecture & Technical Approach
- **Conventions:** ACT/360, ACT/365F, 30/360 Bond Basis, 30/360 US, 30E/360, ACT/ACT ISDA, ACT/ACT ICMA (with reference periods). Each is a separate algorithm; ambiguous names like "30/360" are refused.
- **Schedules:** generated backward from maturity, with EOM rule, short front stub, unadjusted accrual and adjusted payments.
- **Kernel:** P = Σ CFᵢ·(1+y/f)^(−f·tᵢ) with stepwise ICMA times computed once per (bond, settlement). Every yield-dependent quantity is a vectorised closed-form sum. Binary64 with `math.fsum` (exactly rounded, order-independent); rounding only at presentation.
- **Solver:** Newton, then bisection on a verified bracket, then NOT_CONVERGED with no number. Tolerance is per 100 face, and each result reports its yield precision.
- **Market data:** primary → secondary → last-good cache; freshness measured against the valuation time, never the wall clock; STALE_DATA explicit; optional HMAC signatures; zero curve never extrapolates.
- **Elasticity:** separate module; ln Q = a + ε·ln P + β·benchmark yield, OLS, HC1 errors; NOT_ESTIMABLE when unidentified.
- **Concurrency:** pure functions in a self-healing process pool. Output is byte-identical for any worker count or window size.

## 5. Invariants, Concurrency & Edge Conditions
- **Per valuation:** V1 contiguous schedule, no flow after maturity · V2 one correct redemption · V3 clean + accrued = dirty · V4 price reconciles with independently recomputed discounted flows · V5 price strictly decreasing in yield (when all flows ≥ 0) · V6 0 ≤ accrued ≤ next coupon · V7 solved yield reproduces the quote.
- **Per run:** R1 exactly-once · R2 unique ids · R3 verified · R4 deterministic re-check · R5 adversarial requests rejected · R6 QuantLib parity.

121 tests (95% coverage): golden, property-based and metamorphic, QuantLib differential, leap years, Feb 29, stubs, zero coupons, negative and extreme yields, maturity at settlement, hostile JSON, worker kills, stale data, and checker mutation tests.

## 6. Empirical Benchmarks
2 vCPU, Python 3.13, seed 42, 100k synthetic requests (all conventions, 2% adversarial).
- **100k valuations:** 31.7 s on 2 workers (3,152/s), 63.7 s on 1 (1,571/s): 2.0× scaling.
- **Cost model:** ≈ 273 µs + 10 µs per cash flow; about 90k flows/s.
- **QuantLib parity (2,000/run):** clean 2e-12, accrued 1e-14, duration 2e-13, convexity 1e-11, curve 1e-12.
- **Day counts:** 0.0 difference on 130k date pairs each.
- **Solver:** 0 failures in 5,000 random cases; 44 µs per solve (QuantLib: 72 µs).
- **Elasticity:** 95% CI coverage 94.6% over 500 simulations; bias +0.016.

## 7. Trade-off Analysis & Scalability Limits
- **Scope:** fixed-rate bullets only. Floaters, amortisers, call/put options, ex-coupon periods and long stubs are rejected, not approximated.
- **At 10×:** cost is linear in flows and throughput stays flat; scale horizontally with stateless workers partitioned by bond, cache schedules across runs, compile the per-flow loop.

## 8. AI Assistance Audit Log
Tool: Claude (Anthropic) for code, tests and docs, which I reviewed and directed. Flaws it introduced, caught by tests:
1. **The stub reference period ignored the end-of-month rule**, mispricing EOM stubs by 0.016 per 100; caught by QuantLib parity.
2. **The solver tolerance was absolute in currency.** For 1,000,000-face bonds it was below double resolution, so they never converged; caught by randomised tests. Fixed to per 100.
3. **Implied yields weren't bounds-checked**, so a near-maturity bond quoted at 60 "priced" at about 10¹⁰ %; invariant V5 withheld it.
4. **It assumed the parent process was the bottleneck.** Profiling showed per-flow worker cost dominated.
