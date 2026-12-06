# Defense guide: Problem 1 (CAVEN bond engine)

## Part 0: bond basics in 10 minutes (learn these first)

| Term | Plain meaning | Example (`examples/request.json`) |
|---|---|---|
| **Bond** | A loan you buy. The issuer pays you interest (coupons) and returns the principal at maturity | GSEC 7.18% 2034 |
| **Face (par)** | The principal repaid at maturity. Prices are quoted **per 100 of face** | 100 |
| **Coupon** | Interest paid each period = face × rate × fraction of a year | 7.18% / 2 = 3.59 every 6 months |
| **Frequency (f)** | Coupons per year | 2 (semiannual) |
| **Day count** | The rule for "what fraction of a year is this period?" | 30/360 Bond Basis: every month counts as 30 days |
| **Schedule** | All coupon dates, generated **backward from maturity** in 6-month steps | 2034-07-22, 2034-01-22, … |
| **Stub** | If the issue date isn't on that grid, the first period is shorter: a short front stub | — |
| **EOM rule** | If maturity is a month-end, keep every coupon on month-ends (Feb 28 → Mar 31, not Mar 28) | — |
| **Settlement** | The day money actually changes hands: trade date + N business days (T+1) | 2026-12-04 → 2026-12-07 |
| **Accrued interest** | Interest earned since the last coupon that the buyer pays the seller | 2.6925 |
| **Clean price** | The quoted price, without accrued interest | 98.75 |
| **Dirty price** | What you actually pay = clean + accrued | 101.4425 |
| **Yield (YTM)** | The single interest rate that makes the discounted value of all future flows equal the dirty price | 7.39% |
| **Discount factor** | Today's value of ₹1 paid at time t: (1 + y/f)^(−f·t) | — |
| **Duration** | How sensitive the price is to yield. Modified duration 5.63 ⇒ +1% yield ≈ −5.63% price | 5.63 |
| **Convexity** | The curvature: the correction duration misses for big moves | 40.4 |
| **DV01** | Price change for a 1 basis point (0.01%) yield move | 0.057 |
| **Zero curve** | Market rates for each maturity; discounting each flow at its own rate gives "fair value" | — |
| **Spread (rich/cheap)** | Quote yield minus curve-implied yield. Positive ⇒ the quote is cheaper than the curve | — |
| **Elasticity of demand** | % change in quantity demanded per 1% change in price. −6 ⇒ pricing 1% cheaper brings about 6% more demand | — |

**The core formula (say it out loud):** "Dirty price is the sum of every remaining cash flow times its discount factor (1 + y/f) to the power minus f times t. Clean price is dirty minus accrued."

## The 60-second pitch
"CAVEN is a deterministic bond pricing engine. A term-sheet gateway refuses missing or ambiguous conventions instead of assuming them. A convention engine implements seven day counts exactly, and generates schedules with stubs, end-of-month rules and holidays. A pure pricing kernel computes price, yield, duration, convexity and curve fair value. Every result passes seven invariants before it is released, and carries a hash of its inputs and outputs. It handles record dates (ex-coupon periods) too. I wrote the engine independently and verify it against QuantLib, the widely used open-source pricing library: it agrees to about 1e-12 per 100 on every run. 100,000 valuations take about 24 seconds on two cores, and a crashed or stuck worker can't hang or corrupt a run."

## Hard questions

**Why not just use QuantLib?**
Wrapping a library proves nothing about my understanding, and it gives no independent check. Two independent implementations that agree to 1e-12 on thousands of random bonds is evidence. QuantLib is only used in tests and in the R6 parity stage; `src/pricing` never imports it.

**Why floats and not Decimal? Isn't that wrong for money?**
For *accounting* (summing cash), Decimal is right. For *pricing* I need `pow()` and root-finding, which Decimal doesn't make more exact, just about 100× slower. The error budget: at most a few hundred terms, each with about 1e-16 relative error, summed with `math.fsum` (exactly rounded, so the order doesn't matter). That's below 1e-11 per 100, about 8 orders of magnitude under a price tick. Rounding happens only at presentation, with banker's rounding (`kernel.present`). QuantLib also uses doubles.

**Why does your yield formula use "stepwise" times?**
For ACT/ACT ICMA, the market measures time to each coupon *in coupon periods*: 1 full period counts exactly 1/f, not 182/365. The time from settlement to the first coupon is the fraction of that period remaining. I compute t_i once per (bond, settlement), and then every price, derivative and scenario is a cheap sum. It's the street convention, it's what QuantLib does, and it's why parity is about 1e-12.

**Walk me through 30/360 Bond Basis vs 30E/360 vs 30/360 US.** (`daycount.py`)
All three treat a month as 30 days and differ only in end-of-month handling. **Bond Basis:** day 31 at the start becomes 30; day 31 at the end becomes 30 only if the start was 30 or 31. **30E/360:** every 31 becomes 30. **US:** Bond Basis plus a February rule, where the last day of February counts as 30. The test cases include Jan 29 → Mar 31, which gives 62 days under Bond Basis but 61 under 30E/360. "30/360" on its own is ambiguous, so I **reject** it.

**How do you generate the schedule?** (`schedule.py`)
Backward from maturity: maturity − k×6 months, computed from maturity every time so clamping (Aug 31 → Feb 28) never drifts. If the issue date isn't on that grid, the first period is a short stub. Its ICMA reference period is the notional full period ending on the first coupon, and that must also follow the EOM rule. *That was a real bug, caught by QuantLib parity.* Accrual dates stay unadjusted; payment dates roll by the business-day convention.

**What if Newton fails?** (`solver.py`)
Newton converges in 3–6 steps for 99.8% of cases. If it leaves the domain (1 + y/f ≤ 0), stalls or doesn't converge, I bisect on a verified bracket. When all flows are positive, price is strictly decreasing in yield, so the root is unique and bisection can't fail. If no bracket exists, I return NOT_CONVERGED with **no number**. Every yield is verified: re-pricing must reproduce the quote within 1e-10 per 100.

**Why is your tolerance per 100 face?** For a ₹1,000,000 bond, an absolute 1e-10 is below what a double can even represent at that size (about 2e-10), so it never converged. That's AI audit item 2.

**What stops someone feeding you garbage?** The gateway requires every convention field explicitly, validates types and ranges, refuses ambiguous names and caps sizes. Then V1–V7 check the output. There's also the case where invariant V5 caught a bond 5 days from maturity quoted at 60, which implies a yield of about 10¹⁰ %. The fix was to bound implied yields (AI audit item 3).

**Market data: what if it's stale or wrong?** (`providers.py`)
Primary → secondary → last-good cache. Freshness is measured against the *valuation time I'm given*, not the wall clock, so re-running yesterday's valuation reproduces yesterday's answer. If only stale data exists, the state is STALE_DATA and curve valuations are refused unless `--allow-stale`, in which case every result is stamped STALE. Range checks catch fat-finger rates; future-dated snapshots are rejected; `MARKET_DATA_KEY` makes HMAC signatures mandatory. The curve never extrapolates.

**Explain the elasticity model.** (`elasticity.py`)
Regress ln(quantity) on ln(price) plus the benchmark yield as a control (rates move demand for every bond). The slope is the elasticity. I use HC1 robust standard errors because noise varies with price. If there are fewer than 30 points, no price variation, or collinear controls, it returns NOT_ESTIMABLE instead of inventing a number. **Validation:** in 500 simulated markets with a known true elasticity, the 95% CI contained the truth 94.6% of the time. It never changes fair value; it answers "how much more demand if we price 0.5% cheaper?"

**Why is throughput "only" ~4,200/s?** Cost is about 159 µs + 6.6 µs per cash flow, linear in flows; a 40-year monthly bond has 480 flows. That's about 140,000 cash flows per second on 2 cores, with every result also verified (V1–V7), hashed, and a sample re-valued and checked against QuantLib. Scaling is horizontal (1.95× from 1 to 2 workers, measured) because valuations share no state. Next steps: compile the per-flow loop, partition by bond across machines.

**How did you make it faster without breaking it?** Profile first: 41% of the time was building coupons that were already paid, 22% the curve. I built only the coupons still owed (proved equal to the full schedule on 6,000 random cases), replaced numpy's overflow context with a one-logarithm bound, and cached discount factors by date. 3,136 → 4,229/s, and the run's `results_digest` stayed `bd9cbab53e7586e0`: all 100,000 results bit-identical. I also caught that the R4 re-check would have reused the new caches, so it now clears them, and a test checks that.

**What happens at 10×?** I measured 1M valuations (docs/BENCHMARKS.md): 4,108/s, 3% below 100k. Memory: everything is windowed except the set of seen request ids (needed to reject duplicates exactly), about 86 MB per million; parent peak 291 MB at 1M. Beyond that: partition by bond across machines, cache schedules, compiled kernel.

**What is an ex-coupon period?** (`schedule.py`, `CashFlow.trading_ex`)
Issuers fix who gets a coupon some days before paying it (the record date). If you settle on or after payment − N days, the seller still receives that coupon. So the coupon is dropped from the buyer's flows (it still advances the discount clock, exactly as QuantLib does), and accrued becomes **negative**: minus the interest from settlement to the coupon date, because the seller is paid for days they no longer own the bond. Verified against QuantLib's `exCouponPeriod` for every day count and frequency, day by day across the window.

**How do I know a run's output wasn't edited?** `report.json` stores SHA-256 of the requests, the market snapshot and `valuations.jsonl`; `python -m src.main verify` re-hashes them (exit 1 on mismatch). `results_digest` hashes only deterministic fields, so two runs on the same inputs must give the same digest on any worker count. A test runs 1 vs 2 workers and asserts that.

**What did fuzzing find?** A list as `day_count` raised TypeError (unhashable) in the gateway. Earlier probes found 10⁴⁰⁰ as `face` overflowing float conversion and `frequency: 2.0` slipping through because 2.0 == 2. All are now clean REJECTED with reasons, with regression tests, and a strict JSON parser stops NaN/Infinity/huge integers at the door.

## Live-change questions
- **Add a day count:** a function in `daycount.py` plus a `REGISTRY` entry, a golden test, and a QuantLib mapping in `verify/parity.py`.
- **Change settlement to T+2:** it's a per-bond field (`settlement_days`).
- **Price off a different curve:** `--market-dir` with new snapshot files.
- **Tighten solver tolerance:** `EngineConfig.price_tol`.

## The AI question: answer straight
"I used Claude to write most of the code, tests and docs. I chose the approach: an independent engine verified against QuantLib instead of wrapping it, explicit refusal instead of defaults, invariants on every result. I drove each step, and I verified it with differential tests, property tests and measured benchmarks. Section 8 lists real bugs those tests caught in the AI's code. I can walk you through any file."

## Bugs found during development (tell these as stories)
1. **EOM stub reference period:** QuantLib parity showed 0.016 per 100 errors only on ACT/ACT ICMA month-end stubs. The stub's notional period must follow the EOM rule.
2. **Absolute solver tolerance:** 5 large-face bonds never converged. The tolerance needed to be per 100.
3. **Unbounded implied yield:** invariant V5 withheld a 10¹⁰ % "price"; implied yields are now bounded.
4. **Settlement from a Saturday:** stepping must start from the raw date (Sat + 1 business day = Monday, not Tuesday).
5. **Wrong bottleneck guess:** moving serialisation off the parent gave only +4%; per-flow worker cost dominated, as measured.
6. **CLI division by zero** in the elasticity command, caught by a CLI test.
7. **Hostile numbers:** `face: 10^400` overflowed during float conversion and `frequency: 2.0` passed the `in {1,2,4,12}` check. Found by a hostile-input probe; now range-checked before conversion, and frequency must be a real int.
8. **Fuzz find:** `"day_count": []` crashed with TypeError (a list can't be looked up in a dict). The fuzz test allows zero internal errors.
9. **Overstated doc claim:** the docs said output was "byte-identical" for any worker count. Hashing showed `valuations.jsonl` differs by the measured latency field. The claim was corrected, and `results_digest` now proves the part that is identical.
10. **The pool could hang forever.** An end-to-end test that SIGKILLs a worker mid-run hung for 10+ minutes. A stack dump showed the cause: `ProcessPoolExecutor` shares one result pipe, so a worker killed while sending a result leaves the parent waiting for the rest of the message. Reproduced 3/3, then fixed with `app/workers.py`: each worker has its own pipes (death reads as end-of-file), plus a watchdog for stalls. A first attempt that queued two chunks per worker deadlocked (both sides blocked writing), so it stays one at a time; measured side by side, speed is within 2% of the old pool. Tests now kill workers mid-send, stall one, and kill one twice, each under an alarm so a regression fails instead of hanging.
11. **A documented feature that wasn't wired:** the docs said displayed numbers use banker's rounding via `kernel.present`, but nothing called it. A dead-code scan found it; the dashboard now uses it, and three really dead functions were deleted.
12. **A hostile market file crashed the whole run:** `valuation_date: 9999-12-31` made month arithmetic overflow outside the validation code. A market-file fuzz test found it; snapshot dates are now bounded, and an unexpected failure in one source is logged as that source's rejection (the fuzz test asserts that guard is never needed).
13. **The command line crashed or accepted nonsense:** `--max-age-hours nan` and `--valuation-date 9999-12-31` gave tracebacks, a missing requests file crashed, a malformed demand-history file crashed after all the valuation work, and `--workers 0` / negative counts were silently accepted. Every argument is range-checked now (exit 2 with a message), with a test per case.
14. **Checks that passed without checking anything:** a 1-request run reported R4 and R6 as "ok" with 0 valuations examined. They now say "skipped"; line 0 is always sampled so small runs are really checked.
15. **The solver could throw on extreme prices.** Its bisection fallback priced deep-negative yields without an overflow guard, so 1.2% of a 20,000-case random sweep (long monthly bonds at extreme prices) raised `OverflowError`: an "internal error" in a batch, a traceback from `price`. Overflow now counts as price = +∞, which keeps the bracket ordered; numpy overflow in the derivatives raises instead of quietly returning inf. A 2,000-case sweep test runs with warnings as errors.
16. **The 1 MB line cap didn't cap memory.** The reader loaded a whole line before checking its size: one 200 MB line took the run to 893 MB. It now reads at most 1 MB + 1 characters per line and skips the rest in pieces: 141 MB, still exactly one result for that line.
17. **Smaller flow bugs:** a record-date window as long as a monthly coupon period silently removed two coupons (now refused); a request dated a different day from the curve was valued off that curve without a flag (now `CURVE_DATE_MISMATCH`); `verify` crashed on a malformed `report.json` and could be fooled by rewriting the hashes (now exit 2, and HMAC-signed with a key); `price` had no last-resort guard. Each has a test that fails on the old code.
