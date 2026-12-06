"""Reproduce the correctness numbers quoted in the docs (needs QuantLib).

    python benchmarks/correctness_checks.py            # writes benchmarks/correctness.json

1. Day counts: our year fraction vs QuantLib on N random date pairs per convention
   (month-ends and Feb 29 over-sampled), plus ACT/ACT ICMA on real coupon periods.
2. Yield solver: random bonds and yields (face up to 1,000,000), solve from the price.
   A failure is: not converged, price residual > 1e-10 per 100, or a yield outside the
   precision the result reports. Compared to QuantLib's BondFunctions.bondYield; both timed.
"""

from __future__ import annotations

import json
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import QuantLib as ql  # noqa: E402

from src.app.generator import random_bond  # noqa: E402
from src.domain.daycount import REGISTRY, year_fraction  # noqa: E402
from src.domain.instrument import bond_from_dict  # noqa: E402
from src.domain.schedule import cash_flows, settlement_date  # noqa: E402
from src.pricing.kernel import flow_times, npv_from_yield  # noqa: E402
from src.pricing.solver import solve_yield  # noqa: E402
from src.verify.parity import _FREQ, _dc, _qd, ql_bond  # noqa: E402


def _rand_date(rng: random.Random) -> date:
    d = date(1990, 1, 1) + timedelta(days=rng.randrange(365 * 60))
    r = rng.random()
    if r < 0.15:  # month-end
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        d = nxt - timedelta(days=1)
    elif r < 0.20:  # Feb 28/29
        y = rng.choice([1996, 2000, 2004, 2023, 2024, 2100 - 1])
        d = date(y, 2, 29) if y % 4 == 0 and (y % 100 or y % 400 == 0) else date(y, 2, 28)
    return d


def day_counts(n: int, rng: random.Random) -> dict:
    out = {}
    for name in sorted(REGISTRY):
        worst = 0.0
        qdc = _dc(name)
        count = 0
        if name == "ACT/ACT ICMA":  # needs a reference period: use real coupon periods
            while count < n:
                spec = random_bond(rng, count, date(2000, 1, 1) + timedelta(days=rng.randrange(9000)))
                spec["day_count"] = name
                b = bond_from_dict(spec)
                for cf in cash_flows(b):
                    if not cf.is_coupon:
                        continue
                    assert cf.accrual_start and cf.accrual_end and cf.ref_start and cf.ref_end
                    d1 = cf.accrual_start
                    d2 = d1 + timedelta(days=rng.randrange(0, (cf.accrual_end - d1).days + 1))
                    ours = year_fraction(name, d1, d2, cf.ref_start, cf.ref_end)
                    theirs = qdc.yearFraction(_qd(d1), _qd(d2), _qd(cf.ref_start), _qd(cf.ref_end))
                    worst = max(worst, abs(ours - theirs))
                    count += 1
        else:
            for _ in range(n):
                d1, d2 = sorted((_rand_date(rng), _rand_date(rng)))
                worst = max(worst, abs(year_fraction(name, d1, d2) - qdc.yearFraction(_qd(d1), _qd(d2))))
                count += 1
        out[name] = {"pairs": count, "max_abs_diff": worst}
    return out


def solver(n: int, rng: random.Random) -> dict:
    fails = done = loose = 0
    worst_conditioned = 0.0
    worst_vs_ql = 0.0
    ours_s = ql_s = 0.0
    while done < n:
        val = date(2001, 1, 1) + timedelta(days=rng.randrange(9000))
        spec = random_bond(rng, done, val)
        spec["face"] = rng.choice([100, 1000, 1_000_000])
        b = bond_from_dict(spec)
        settle = settlement_date(b, val)
        ft = flow_times(b, settle)
        if not ft.amounts or not any(ft.amounts):
            continue
        y_true = rng.uniform(-0.005, 0.90)
        try:
            npv = npv_from_yield(ft, y_true, b.frequency)
        except (OverflowError, ValueError):
            continue
        t = time.perf_counter()
        res = solve_yield(ft, npv, b.frequency, face=b.face, guess=0.05)
        ours_s += time.perf_counter() - t
        done += 1
        # The contract: status OK, price residual within tolerance, and the yield within the
        # precision the result itself reports (deep-discount bonds pin the yield only loosely).
        if res.status != "OK" or res.yield_ is None:
            fails += 1
            continue
        resid100 = abs(npv_from_yield(ft, res.yield_, b.frequency) - npv) * 100.0 / b.face
        if resid100 > 1e-10 or abs(res.yield_ - y_true) > max(1e-9, 2 * (res.yield_precision or 0.0)):
            fails += 1
            continue
        loose += (res.yield_precision or 0.0) > 1e-9
        qb = ql_bond(b)
        dirty100 = npv * 100.0 / b.face
        t = time.perf_counter()
        try:
            price = ql.BondPrice(dirty100, ql.BondPrice.Dirty)
            freq = getattr(ql, _FREQ[b.frequency])
            yq = ql.BondFunctions.bondYield(qb, price, _dc(b.day_count), ql.Compounded, freq, _qd(settle), 1e-12, 200, 0.05)
        except RuntimeError:
            ql_s += time.perf_counter() - t
            continue
        ql_s += time.perf_counter() - t
        worst_vs_ql = max(worst_vs_ql, abs(yq - res.yield_))
        if (res.yield_precision or 0.0) <= 1e-9:
            worst_conditioned = max(worst_conditioned, abs(yq - res.yield_))
    return {"cases": done, "failures": fails, "loosely_pinned_yields": loose,
            "max_abs_diff_vs_quantlib_yield": worst_vs_ql,
            "max_abs_diff_vs_quantlib_yield_well_conditioned": worst_conditioned,
            "ours_us_per_solve": 1e6 * ours_s / done, "quantlib_us_per_solve": 1e6 * ql_s / done}  # fmt: skip


def main() -> None:
    rng = random.Random(2026)
    n_dc = int(sys.argv[1]) if len(sys.argv) > 1 else 130_000
    n_solve = int(sys.argv[2]) if len(sys.argv) > 2 else 5_000
    res = {"day_counts": day_counts(n_dc, rng), "solver": solver(n_solve, rng)}
    (ROOT / "benchmarks" / "correctness.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
