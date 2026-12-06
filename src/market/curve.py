"""Market snapshot model, validation and the zero curve.

A snapshot is a zero curve (continuously compounded zero rates at month tenors from
the valuation date) plus provenance: source, as-of timestamp and a content hash.

The curve interpolates linearly in zero rate against ACT/365F time, and refuses to
extrapolate. A cash flow beyond the last pillar makes the curve valuation
CURVE_DOES_NOT_COVER, never a guessed number.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import pairwise
from typing import Any

from ..domain.dates import add_months
from ..domain.instrument import MAX_DATE, MIN_DATE

MIN_RATE, MAX_RATE = -0.05, 0.50
MAX_PILLARS = 200


class InvalidSnapshot(ValueError):
    pass


@dataclass(frozen=True)
class ZeroCurve:
    valuation_date: date
    times: tuple[float, ...]
    rates: tuple[float, ...]
    # Discount factors by date. Bonds share payment dates (a 100k run makes ~3.3M lookups
    # over ~15k distinct dates), and the curve is immutable, so a cached value is the same
    # float the formula would give again. Excluded from equality, hashing and repr.
    _df_cache: dict[date, float] = field(default_factory=dict, compare=False, hash=False, repr=False)

    @property
    def max_time(self) -> float:
        return self.times[-1]

    def time(self, d: date) -> float:
        return (d - self.valuation_date).days / 365.0

    def zero_rate(self, t: float) -> float:
        if t < 0 or t > self.times[-1] + 1e-12:
            raise ValueError("outside curve range")
        i = bisect.bisect_right(self.times, t)
        if i >= len(self.times):
            return self.rates[-1]
        if i == 0:
            return self.rates[0]
        t0, t1 = self.times[i - 1], self.times[i]
        r0, r1 = self.rates[i - 1], self.rates[i]
        return r0 + (r1 - r0) * (t - t0) / (t1 - t0)

    def df(self, d: date) -> float:
        v = self._df_cache.get(d)
        if v is None:
            t = self.time(d)
            v = self._df_cache[d] = math.exp(-self.zero_rate(t) * t)
        return v


@dataclass(frozen=True)
class MarketSnapshot:
    snapshot_id: str
    source: str
    as_of: datetime
    curve: ZeroCurve
    content_sha256: str


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _label(v: Any) -> str:
    """Identifiers are echoed to the terminal and dashboard: keep them printable and short."""
    return "".join(ch for ch in str(v) if ch.isprintable())[:64] or "?"


def parse_snapshot(raw: Any) -> MarketSnapshot:
    """Strict validation. Every rejection says why; nothing is repaired or guessed."""
    if not isinstance(raw, dict):
        raise InvalidSnapshot("snapshot is not an object")
    for k in ("snapshot_id", "source", "as_of", "valuation_date", "pillars"):
        if k not in raw:
            raise InvalidSnapshot(f"missing {k}")
    try:
        as_of = datetime.fromisoformat(raw["as_of"])
        val = date.fromisoformat(raw["valuation_date"])
    except (TypeError, ValueError):
        raise InvalidSnapshot("as_of / valuation_date are not ISO formatted") from None
    if as_of.tzinfo is None:
        raise InvalidSnapshot("as_of must carry a timezone offset")
    if not (MIN_DATE <= val <= MAX_DATE and MIN_DATE <= as_of.date() <= MAX_DATE):
        # 9999-12-31 + 1200 months overflowed date arithmetic and crashed the run (found by fuzzing)
        raise InvalidSnapshot(f"dates must be between {MIN_DATE} and {MAX_DATE}")
    pillars = raw["pillars"]
    if not isinstance(pillars, list) or not 2 <= len(pillars) <= MAX_PILLARS:
        raise InvalidSnapshot(f"need 2..{MAX_PILLARS} pillars")
    tenors, rates = [], []
    for p in pillars:
        if not isinstance(p, dict):
            raise InvalidSnapshot("pillar is not an object")
        m, r = p.get("tenor_months"), p.get("zero_rate")
        if isinstance(m, bool) or not isinstance(m, int) or m < 0 or m > 1200:
            raise InvalidSnapshot("tenor_months must be an integer in [0, 1200]")
        if isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r):
            raise InvalidSnapshot("zero_rate must be a finite number")
        if not MIN_RATE <= r <= MAX_RATE:
            raise InvalidSnapshot(f"zero_rate outside plausible range [{MIN_RATE}, {MAX_RATE}]")
        tenors.append(m)
        rates.append(float(r))
    if tenors[0] != 0:
        raise InvalidSnapshot("first pillar must be tenor 0 (the valuation date)")
    if any(b <= a for a, b in pairwise(tenors)):
        raise InvalidSnapshot("tenors must be strictly increasing")
    times = tuple((add_months(val, m) - val).days / 365.0 for m in tenors)
    body = {k: v for k, v in raw.items() if k != "signature"}
    return MarketSnapshot(
        _label(raw["snapshot_id"]),
        _label(raw["source"]),
        as_of,
        ZeroCurve(val, times, tuple(rates)),
        hashlib.sha256(canonical(body)).hexdigest(),
    )
