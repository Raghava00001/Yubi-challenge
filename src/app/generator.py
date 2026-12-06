"""Synthetic evaluation data: term sheets with valuation requests, market snapshots, demand history.

Everything is seeded and deterministic (one Random stream per record), so any run can
be reproduced exactly. All data is synthetic and contains no real issuers or prices.

The request mix deliberately includes hard cases:
  * every day count, frequency and payment convention; month-end and EOM schedules;
    short front stubs; holidays; zero-coupon bonds; negative and very high yields;
    trades one day before maturity
  * adversarial requests that must be REJECTED, not priced: unknown conventions,
    missing fields, matured bonds, settlement before issue, absurd quotes, NaN
"""

from __future__ import annotations

import calendar
import json
import math
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from ..domain.daycount import REGISTRY
from ..market.providers import sign

DAY_COUNTS = sorted(REGISTRY)
CONVENTIONS = ["Unadjusted", "Following", "ModifiedFollowing", "Preceding"]
IST = timezone(timedelta(hours=5, minutes=30))
TENORS = [0, 1, 3, 6, 12, 24, 36, 60, 84, 120, 180, 240, 360, 480, 600]


def _month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def random_bond(rng: random.Random, i: int, valuation: date) -> dict:
    years = rng.choice([0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 40])
    issue = valuation - timedelta(days=rng.randrange(0, int(365 * min(years, 15)) + 30))
    if rng.random() < 0.25:
        issue = _month_end(issue)
    mat = issue + timedelta(days=int(365.25 * years) + rng.randrange(-45, 45))
    if rng.random() < 0.3:
        mat = _month_end(mat)
    if mat <= valuation + timedelta(days=3):
        mat = valuation + timedelta(days=rng.randrange(10, 4000))
    holidays = sorted({(valuation + timedelta(days=rng.randrange(-400, 4000))).isoformat() for _ in range(rng.randrange(0, 8))})
    return {
        "bond_id": f"SYN-{i:07d}",
        "face": rng.choice([100, 1000, 100_000, 1_000_000]),
        "coupon_rate": 0.0 if rng.random() < 0.08 else round(rng.uniform(0.005, 0.12), 4),
        "frequency": rng.choice([1, 2, 2, 2, 4, 12]),
        "issue_date": issue.isoformat(),
        "maturity_date": mat.isoformat(),
        "day_count": rng.choice(DAY_COUNTS),
        "payment_convention": rng.choice(CONVENTIONS),
        "end_of_month": rng.random() < 0.5,
        "settlement_days": rng.choice([0, 1, 1, 2, 3]),
        "holidays": holidays,
        # a record-date rule on 1 bond in 5 (index-based, so the RNG stream is unchanged)
        **({"ex_coupon_days": (7, 15)[i % 2]} if i % 5 == 3 else {}),
    }


def _plausible_price(rng: random.Random, bond: dict, valuation: date) -> float:
    """A quote near what a market yield implies, from a textbook annuity approximation.

    Deliberately not computed with the engine under test, so the data is not circular.
    """
    yrs = max((date.fromisoformat(bond["maturity_date"]) - valuation).days / 365.0, 0.02)
    y = rng.uniform(0.02, 0.14)
    c = bond["coupon_rate"]
    if rng.random() < 0.02:  # a few off-market quotes, which may legitimately be rejected
        return rng.uniform(40, 160)
    annuity = (1 - (1 + y) ** -yrs) / y
    return max(1.0, 100 * (1 + y) ** -yrs + 100 * c * annuity + rng.uniform(-0.5, 0.5))


ADVERSARIAL = [
    ("unknown day count", lambda r: r["bond"].__setitem__("day_count", "ACT/ACT XYZ")),
    ("missing convention", lambda r: r["bond"].pop("payment_convention")),
    ("matured bond", lambda r: r["bond"].update(maturity_date="2001-01-01", issue_date="1990-01-01")),
    ("negative face", lambda r: r["bond"].__setitem__("face", -100)),
    ("absurd price", lambda r: r.__setitem__("quote", {"type": "clean_price", "value": 1e9})),
    ("NaN yield", lambda r: r.__setitem__("quote", {"type": "yield", "value": float("nan")})),
    ("unsupported frequency", lambda r: r["bond"].__setitem__("frequency", 3)),
    ("maturity before issue", lambda r: r["bond"].update(maturity_date="2000-01-01")),
]


def generate_request(seed: int, i: int, valuation: date, adversarial_rate: float = 0.02) -> dict:
    rng = random.Random(seed * 1_000_003 + i)
    bond = random_bond(rng, i, valuation)
    if rng.random() < 0.5:
        quote = {"type": "yield", "value": round(rng.choice([rng.uniform(-0.005, 0.15), rng.uniform(0.15, 0.6)]), 6)}
    else:
        quote = {"type": "clean_price", "value": round(_plausible_price(rng, bond, valuation), 4)}
    req = {"request_id": f"REQ-{seed}-{i:07d}", "trade_date": valuation.isoformat(), "quote": quote, "bond": bond}
    if rng.random() < adversarial_rate:
        name, mutate = rng.choice(ADVERSARIAL)
        mutate(req)
        req["_expect"] = "REJECTED"
        req["_case"] = name
    return req


def write_requests(path: Path, n: int, seed: int, valuation: date) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for i in range(n):
            fh.write(json.dumps(generate_request(seed, i, valuation), allow_nan=True) + "\n")
    return path


def snapshot(valuation: date, as_of: datetime, source: str, seed: int, key: bytes | None = None) -> dict:
    rng = random.Random(seed)
    level = rng.uniform(0.055, 0.07)
    pillars = [
        {
            "tenor_months": m,
            "zero_rate": round(level + 0.012 * (1 - math.exp(-m / 48)) + rng.uniform(-0.0005, 0.0005), 6),
        }
        for m in TENORS
    ]
    snap = {"snapshot_id": f"{source}-{valuation.isoformat()}", "source": source, "as_of": as_of.isoformat(),
            "valuation_date": valuation.isoformat(), "pillars": pillars}  # fmt: skip
    if key:
        snap["signature"] = sign(snap, key)
    return snap


def write_market(dir_: Path, valuation: date, seed: int, key: bytes | None = None) -> dict[str, Path]:
    dir_.mkdir(parents=True, exist_ok=True)
    as_of = datetime(valuation.year, valuation.month, valuation.day, 17, 30, tzinfo=IST)
    paths = {}
    for name, s in (("primary", seed), ("secondary", seed + 1)):
        p = dir_ / f"{name}.json"
        p.write_text(json.dumps(snapshot(valuation, as_of, name, s, key), indent=1))
        paths[name] = p
    return paths


SEGMENTS = {"GSEC-5Y": -9.0, "SDL-10Y": -6.0, "CORP-AAA-3Y": -4.0, "CORP-A-5Y": -2.5}


def demand_history(seed: int, n_per_segment: int = 150) -> dict[str, dict]:
    """Auction-style (price, quantity, benchmark-yield) observations with a known true elasticity."""
    rng = np.random.default_rng(seed)
    out = {}
    for seg, true_e in SEGMENTS.items():
        p = 100 * np.exp(rng.normal(0, 0.015, n_per_segment))
        bench = rng.normal(0.068, 0.004, n_per_segment)
        noise = rng.normal(0, 1, n_per_segment) * 0.04 * (1 + 4 * np.abs(np.log(p / 100)))
        q = np.exp(12 + true_e * np.log(p / 100) - 25 * (bench - 0.068) + noise)
        out[seg] = {
            "true_elasticity": true_e,
            "price": p.tolist(),
            "quantity": q.tolist(),
            "benchmark_yield": bench.tolist(),
        }
    return out
