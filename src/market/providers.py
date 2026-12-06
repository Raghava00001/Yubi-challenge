"""Market-data provider chain with explicit freshness states.

Order: primary -> secondary -> last-good cache. The first snapshot that is valid,
authentic (if signing is configured) and fresh wins. Every step that fails is
recorded as a fallback event with its reason.

Freshness is measured against the *valuation timestamp* passed in by the caller,
never the wall clock, so re-running yesterday's valuation reproduces yesterday's
answer. If only stale data exists, the state is STALE_DATA and curve-based
valuations are refused unless the caller explicitly opts in with allow_stale. Then
every result is stamped STALE. Stale data is never substituted silently.

Authenticity: with MARKET_DATA_KEY set, snapshots must carry
signature = HMAC-SHA256(key, canonical JSON without the signature field).
An unsigned or forged snapshot is rejected like any other invalid source.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ..infra import strict_json
from .curve import InvalidSnapshot, MarketSnapshot, canonical, parse_snapshot

OK, STALE_DATA, DATA_UNAVAILABLE = "OK", "STALE_DATA", "DATA_UNAVAILABLE"
MAX_FILE_BYTES = 1_000_000


@dataclass
class MarketData:
    state: str
    snapshot: MarketSnapshot | None
    events: list[str] = field(default_factory=list)
    age_hours: float | None = None


def sign(raw: dict, key: bytes) -> str:
    body = {k: v for k, v in raw.items() if k != "signature"}
    return hmac.new(key, canonical(body), hashlib.sha256).hexdigest()


def _load(path: Path, key: bytes | None) -> MarketSnapshot:
    if not path.exists():
        raise InvalidSnapshot("file not found")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise InvalidSnapshot("file larger than 1 MB")
    try:
        raw = strict_json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise InvalidSnapshot("not valid JSON (strict: no NaN/Infinity/huge integers)") from None
    if key is not None:
        sig = raw.get("signature") if isinstance(raw, dict) else None
        if not isinstance(sig, str) or not hmac.compare_digest(sig, sign(raw, key)):
            raise InvalidSnapshot("signature missing or invalid")
    return parse_snapshot(raw)


def resolve_market_data(
    sources: list[tuple[str, Path]],
    valuation_time: datetime,
    max_age: timedelta,
    cache: Path | None = None,
    key: bytes | None = None,
) -> MarketData:
    events: list[str] = []
    stale: MarketSnapshot | None = None
    candidates = list(sources) + ([("cache", cache)] if cache else [])
    for name, path in candidates:
        try:
            snap = _load(path, key)
        except InvalidSnapshot as e:
            events.append(f"{name}: rejected ({e})")
            continue
        except Exception as e:  # defence in depth: one bad source must never stop the run
            events.append(f"{name}: rejected (unexpected {type(e).__name__})")
            continue
        age = valuation_time - snap.as_of
        if age < timedelta(0):
            events.append(f"{name}: rejected (as_of is after the valuation time)")
            continue
        if snap.curve.valuation_date != valuation_time.date():
            events.append(f"{name}: rejected (curve date {snap.curve.valuation_date} != valuation date)")
            continue
        if age > max_age:
            events.append(f"{name}: stale ({age.total_seconds() / 3600:.1f} h old > {max_age.total_seconds() / 3600:.1f} h)")
            stale = stale or snap
            continue
        if name != "cache" and cache is not None:
            try:  # refresh the last-good cache only with validated, fresh data
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(path.read_bytes())
            except OSError as e:
                events.append(f"cache: not updated ({e.strerror})")
        if name != candidates[0][0]:
            events.append(f"using {name}")
        return MarketData(OK, snap, events, age.total_seconds() / 3600)
    if stale is not None:
        stale_hours = (valuation_time - stale.as_of).total_seconds() / 3600
        return MarketData(STALE_DATA, stale, events, stale_hours)
    return MarketData(DATA_UNAVAILABLE, None, events)


def key_from_env(var: str = "MARKET_DATA_KEY") -> bytes | None:
    v = os.environ.get(var, "")
    return v.encode() if v else None
