"""One valuation request -> one fully explained, verified result.

Request (one JSON object):
    {"request_id": "...", "trade_date": "YYYY-MM-DD",
     "quote": {"type": "yield" | "clean_price", "value": <number>},
     "bond": { ...term sheet, see domain/instrument.py... }}

Result statuses:
    OK                   all numbers verified by invariants V1-V7
    REJECTED             input could not be valued safely (reason given)
    NOT_CONVERGED        no verified yield exists for the quoted price
    INVARIANT_VIOLATION  a computed number failed verification; numbers withheld

Every result carries a manifest: SHA-256 of its full valuation context (term sheet,
trade/settlement dates, quote, market snapshot hash, engine version, tolerances) and
of its numeric output. The same context always gives the same result hash; the run
re-checks this on a sample.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from ..domain.dates import ConventionError
from ..domain.instrument import MAX_DATE, MIN_DATE, BondSpec, InvalidTermSheet, bond_from_dict, bond_to_dict, finite_number
from ..domain.schedule import settlement_date
from ..market.providers import OK as MD_OK
from ..market.providers import STALE_DATA, MarketData
from ..pricing.curve_pricing import CurveDoesNotCover, curve_dirty_price
from ..pricing.kernel import accrued_per100, flow_times, npv_from_yield, per100, risk_measures
from ..pricing.solver import solve_yield
from ..verify.invariants import check_valuation

ENGINE_VERSION = "caven-1.0.0"
FORMULA_ID = "stepwise-compounded-at-coupon-frequency/icma-reference-periods"
YIELD_BOUNDS = (-0.20, 2.00)
SCENARIOS_BP = (-200, -100, -50, 50, 100, 200)
PRICE_TOL = 1e-10


@dataclass(frozen=True)
class EngineConfig:
    allow_stale: bool = False
    price_tol: float = PRICE_TOL


DEFAULT_CONFIG = EngineConfig()


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _r(x: float) -> float:
    """Canonical float for hashing: 12 significant digits removes last-bit platform noise."""
    return float(f"{x:.12g}")


def _reject(rid: Any, reason: str, bond_id: str | None = None) -> dict:
    return {
        "request_id": rid if isinstance(rid, str) else None,
        "bond_id": bond_id,
        "status": "REJECTED",
        "reason": reason,
    }


def value_request(raw: Any, market: MarketData | None, cfg: EngineConfig = DEFAULT_CONFIG) -> dict:
    if not isinstance(raw, dict):
        return _reject(None, "request is not an object")
    rid = raw.get("request_id")
    if not isinstance(rid, str) or not rid.strip() or len(rid) > 64 or not rid.isprintable():
        return _reject(None, "request_id must be a printable string of at most 64 characters")
    try:
        bond = bond_from_dict(raw.get("bond"))
    except (InvalidTermSheet, ConventionError) as e:
        return _reject(rid, f"term sheet: {e}")
    try:
        trade = date.fromisoformat(raw.get("trade_date"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return _reject(rid, "trade_date must be an ISO date", bond.bond_id)
    quote = raw.get("quote")
    if not isinstance(quote, dict) or quote.get("type") not in ("yield", "clean_price"):
        return _reject(rid, "quote.type must be 'yield' or 'clean_price'", bond.bond_id)
    qv = finite_number(quote.get("value"))
    if qv is None:
        return _reject(rid, "quote.value must be a finite number of magnitude <= 1e15", bond.bond_id)
    if not MIN_DATE <= trade <= MAX_DATE:
        return _reject(rid, f"trade_date must be between {MIN_DATE} and {MAX_DATE}", bond.bond_id)
    return _value(rid, bond, trade, quote["type"], qv, market, cfg)


def _value(rid: str, bond: BondSpec, trade: date, qtype: str, qv: float, market: MarketData | None, cfg: EngineConfig) -> dict:
    settle = settlement_date(bond, trade)
    if settle < bond.issue_date:
        return _reject(rid, "settlement date is before the issue date", bond.bond_id)
    if settle >= bond.maturity_date:
        return _reject(rid, "bond has matured or settles on/after maturity", bond.bond_id)
    ft = flow_times(bond, settle)
    if not ft.amounts:
        return _reject(rid, "no remaining cash flows after settlement", bond.bond_id)
    f = bond.frequency
    accrued = accrued_per100(bond, settle)
    solver: dict[str, Any] = {"method": "none (yield quoted)"}
    quoted_clean = None
    if qtype == "yield":
        if not YIELD_BOUNDS[0] <= qv <= YIELD_BOUNDS[1] or 1 + qv / f <= 0:
            return _reject(rid, f"quoted yield outside [{YIELD_BOUNDS[0]}, {YIELD_BOUNDS[1]}]", bond.bond_id)
        y = qv
    else:
        if not 0 < qv < 10_000:
            return _reject(rid, "quoted clean price must be in (0, 10000) per 100", bond.bond_id)
        quoted_clean = qv
        target = (qv + accrued) * bond.face / 100.0
        res = solve_yield(ft, target, f, face=bond.face, guess=bond.coupon_rate or 0.05, price_tol=cfg.price_tol)
        solver = {
            "method": res.method,
            "iterations": res.iterations,
            "fallback_used": res.fallback_used,
            "residual_per100": None if res.residual is None else per100(bond, res.residual),
            "yield_precision": res.yield_precision,
            "tolerance_per100": cfg.price_tol,
        }
        if res.status != "OK" or res.yield_ is None:
            return {"request_id": rid, "bond_id": bond.bond_id, "status": "NOT_CONVERGED",
                    "reason": "no yield reproduces the quoted price within tolerance", "solver": solver}  # fmt: skip
        y = res.yield_
        if not YIELD_BOUNDS[0] <= y <= YIELD_BOUNDS[1]:
            # The same plausibility bound as a quoted yield. Without it a near-maturity bond
            # quoted at 60 "prices" at a ~1e10 % yield (found by invariant V5 on a batch run).
            return _reject(rid, f"quoted price implies a yield outside [{YIELD_BOUNDS[0]}, {YIELD_BOUNDS[1]}]", bond.bond_id)
    dirty = per100(bond, npv_from_yield(ft, y, f))
    clean = dirty - accrued
    violations = check_valuation(bond, settle, ft, y, clean, dirty, accrued, quoted_clean, cfg.price_tol)
    if violations:
        return {"request_id": rid, "bond_id": bond.bond_id, "status": "INVARIANT_VIOLATION", "violations": violations}
    risk = risk_measures(bond, settle, y)
    scenarios = []
    for bp in SCENARIOS_BP:
        y2 = y + bp * 1e-4
        if 1 + y2 / f <= 0:
            continue
        full = per100(bond, npv_from_yield(ft, y2, f))
        dy = bp * 1e-4
        approx = dirty * (1 - risk.modified_duration * dy + 0.5 * risk.convexity * dy * dy)
        scenarios.append({"shift_bp": bp, "dirty": full, "change": full - dirty, "dur_cvx_error": approx - full})
    curve = _curve_block(bond, trade, settle, y, market, cfg)
    result = {
        "settlement_date": settle.isoformat(),
        "yield": y,
        "clean_price": clean,
        "dirty_price": dirty,
        "accrued": accrued,
        "macaulay_duration": risk.macaulay_duration,
        "modified_duration": risk.modified_duration,
        "convexity": risk.convexity,
        "dv01_per100": risk.dv01,
        "remaining_flows": len(ft.amounts),
    }
    context = {
        "bond": bond_to_dict(bond),
        "trade_date": trade.isoformat(),
        "quote": {"type": qtype, "value": qv},
        "market_snapshot_sha256": (market.snapshot.content_sha256 if market and market.snapshot else None),
        "engine": ENGINE_VERSION,
        "formula": FORMULA_ID,
        "price_tol": cfg.price_tol,
        "allow_stale": cfg.allow_stale,
    }
    numeric = {k: (_r(v) if isinstance(v, float) else v) for k, v in result.items()}
    numeric["curve"] = {k: (_r(v) if isinstance(v, float) else v) for k, v in curve.items()}
    return {
        "request_id": rid,
        "bond_id": bond.bond_id,
        "status": "OK",
        **result,
        "solver": solver,
        "scenarios": scenarios,
        "curve": curve,
        "invariants": "V1-V7 hold",
        "manifest": {
            "engine": ENGINE_VERSION,
            "formula": FORMULA_ID,
            "day_count": bond.day_count,
            "frequency": f,
            "payment_convention": bond.payment_convention.value,
            "context_sha256": _sha(context),
            "result_sha256": _sha(numeric),
        },
    }


def _curve_block(bond: BondSpec, trade: date, settle: date, y: float, market: MarketData | None, cfg: EngineConfig) -> dict:
    if market is None or market.snapshot is None:
        return {"state": "DATA_UNAVAILABLE"}
    if market.state == STALE_DATA and not cfg.allow_stale:
        return {"state": "STALE_DATA", "note": "curve valuation refused: stale market data (allow_stale is off)"}
    if market.state not in (MD_OK, STALE_DATA):
        return {"state": market.state}
    if trade != market.snapshot.curve.valuation_date:
        # the run-level check ties the curve to the valuation date; a request dated another day
        # would otherwise be valued off a curve from a different day without any flag
        return {"state": "CURVE_DATE_MISMATCH", "note": f"curve is for {market.snapshot.curve.valuation_date}, trade is {trade}"}
    try:
        cd = curve_dirty_price(bond, settle, market.snapshot.curve)
    except CurveDoesNotCover as e:
        return {"state": "CURVE_DOES_NOT_COVER", "note": str(e)}
    acc = accrued_per100(bond, settle)
    ft = flow_times(bond, settle)
    res = solve_yield(ft, cd * bond.face / 100.0, bond.frequency, face=bond.face, guess=y)
    block: dict[str, Any] = {
        "state": "STALE" if market.state == STALE_DATA else "OK",
        "snapshot_id": market.snapshot.snapshot_id,
        "dirty": cd,
        "clean": cd - acc,
    }
    if res.status == "OK" and res.yield_ is not None:
        block["implied_yield"] = res.yield_
        block["spread_bp"] = (y - res.yield_) * 1e4  # > 0: quote is cheaper than the curve
    return block
