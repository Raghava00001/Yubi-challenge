"""Price elasticity of demand: a separate analytics module, never mixed into fair value.

Definition. For a bond segment (for example "5Y AAA corporate"), quantity demanded Q
is the face amount bid (or allotted) at a given clean price P. The constant-elasticity
model is

    ln Q = a + e * ln P + b' x + u

estimated by OLS, where x are optional controls (for example the benchmark yield level,
which moves demand for every bond regardless of its own price). e is the elasticity:
a 1% higher price changes demand by about e%.

Inference uses heteroskedasticity-robust (HC1) standard errors: demand noise is
rarely constant across price levels. The confidence interval uses Student-t with
n - k degrees of freedom.

Refusals. The estimator returns NOT_ESTIMABLE, never a number, when:
  * fewer than MIN_OBS usable observations remain (P > 0, Q > 0, finite), or
  * ln P barely varies (std below MIN_LOG_PRICE_STD), so e is not identified, or
  * the design matrix is rank-deficient (controls collinear with price).

Use in pricing. `demand_scenario` answers "if we price x% cheaper, how much more
demand do we expect?", with the CI carried through. It never changes the
discounted-cash-flow value; it is decision support alongside it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import stats

MIN_OBS = 30
MIN_LOG_PRICE_STD = 1e-3


@dataclass(frozen=True)
class ElasticityEstimate:
    status: str  # "OK" | "NOT_ESTIMABLE"
    reason: str | None
    n: int
    elasticity: float | None = None
    std_error: float | None = None
    ci95: tuple[float, float] | None = None
    p_value: float | None = None
    r_squared: float | None = None
    dropped_rows: int = 0


def _real(v: object) -> bool:
    """A JSON number that float maths can take: not a bool, not an int beyond float range."""
    return isinstance(v, float) or (isinstance(v, int) and not isinstance(v, bool) and abs(v) < 1e300)


def estimate_elasticity(
    prices: list[float], quantities: list[float], controls: list[list[float]] | None = None
) -> ElasticityEstimate:
    if len(prices) != len(quantities) or (controls is not None and len(controls) != len(prices)):
        return ElasticityEstimate("NOT_ESTIMABLE", "price, quantity and control series differ in length", 0)
    k_ctrl = len(controls[0]) if controls and isinstance(controls[0], list) else 0
    rows = []
    for i, (p, q) in enumerate(zip(prices, quantities, strict=True)):
        x = controls[i] if controls else []
        ok = (
            _real(p)
            and _real(q)
            and isinstance(x, list)
            and math.isfinite(p)
            and math.isfinite(q)
            and p > 0
            and q > 0
            and len(x) == k_ctrl
            and all(_real(v) and math.isfinite(v) for v in x)
        )
        if ok:
            rows.append((math.log(p), math.log(q), x))
    dropped = len(prices) - len(rows)
    n = len(rows)
    if n < MIN_OBS:
        return ElasticityEstimate("NOT_ESTIMABLE", f"only {n} usable observations (< {MIN_OBS})", n, dropped_rows=dropped)
    lp = np.array([r[0] for r in rows])
    lq = np.array([r[1] for r in rows])
    if lp.std() < MIN_LOG_PRICE_STD:
        return ElasticityEstimate("NOT_ESTIMABLE", "price does not vary enough to identify elasticity", n, dropped_rows=dropped)
    X = np.column_stack([np.ones(n), lp] + ([np.array([r[2] for r in rows])] if k_ctrl else []))
    k = X.shape[1]
    if np.linalg.matrix_rank(X) < k or n <= k:
        return ElasticityEstimate("NOT_ESTIMABLE", "design matrix is rank-deficient", n, dropped_rows=dropped)
    beta, *_ = np.linalg.lstsq(X, lq, rcond=None)
    resid = lq - X @ beta
    xtx_inv = np.linalg.inv(X.T @ X)
    meat = (X * resid[:, None] ** 2).T @ X
    cov = xtx_inv @ meat @ xtx_inv * n / (n - k)  # HC1
    se = float(math.sqrt(cov[1, 1]))
    e = float(beta[1])
    df = n - k
    tcrit = float(stats.t.ppf(0.975, df))
    tss = float(((lq - lq.mean()) ** 2).sum())
    r2 = 1.0 - float((resid**2).sum()) / tss if tss > 0 else 0.0
    p = float(2 * stats.t.sf(abs(e / se), df)) if se > 0 else 0.0
    return ElasticityEstimate("OK", None, n, e, se, (e - tcrit * se, e + tcrit * se), p, r2, dropped)


@dataclass(frozen=True)
class DemandScenario:
    price_change_pct: float
    demand_change_pct: float
    demand_change_ci95: tuple[float, float]


def demand_scenario(est: ElasticityEstimate, price_change_pct: float) -> DemandScenario | None:
    """Demand change implied by the constant-elasticity model: Q1/Q0 = (1 + dP)^e."""
    if est.status != "OK" or est.elasticity is None or est.ci95 is None:
        return None
    ratio = 1.0 + price_change_pct / 100.0
    if ratio <= 0:
        raise ValueError("price change must be greater than -100%")

    def f(e: float) -> float:
        return 100.0 * (ratio**e - 1.0)

    lo, hi = sorted((f(est.ci95[0]), f(est.ci95[1])))
    return DemandScenario(price_change_pct, f(est.elasticity), (lo, hi))
