"""report.json + a static, script-free dashboard.html (CSP: nothing loads from anywhere)."""

from __future__ import annotations

import html
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from ..pricing.kernel import present
from .pipeline import BatchResult


def metrics(br: BatchResult) -> dict[str, Any]:
    lat = np.frombuffer(br.latencies, dtype=np.int64) if len(br.latencies) else np.zeros(1)
    sp = np.frombuffer(br.spreads, dtype=np.float64) if len(br.spreads) else None
    value_s = br.timings.get("value_s", 0.0)
    return {
        "requests": br.n_input,
        "status": dict(br.status),
        "top_rejection_reasons": dict(br.reasons.most_common(10)),
        "solver_methods": dict(br.solver),
        "curve_states": dict(br.curve),
        "adversarial": dict(br.adversarial),
        "throughput_per_s": round(br.n_input / value_s, 1) if value_s else None,
        "latency_us": {q: float(np.percentile(lat, p)) for q, p in (("p50", 50), ("p95", 95), ("p99", 99))}
        | {"max": float(lat.max())},
        "spread_bp": None
        if sp is None
        else {
            "median": float(np.median(sp)),
            "p05": float(np.percentile(sp, 5)),
            "p95": float(np.percentile(sp, 95)),
        },
        "timings_s": {k: round(v, 3) for k, v in br.timings.items()},
    }


def _svg_line(points: list[tuple[float, float]], mark: tuple[float, float], w: int = 520, h: int = 240) -> str:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    pad = 34

    def sx(x: float) -> float:
        return pad + (x - x0) / (x1 - x0 or 1) * (w - 2 * pad)

    def sy(y: float) -> float:
        return h - pad - (y - y0) / (y1 - y0 or 1) * (h - 2 * pad)

    path = " ".join(f"{'M' if i == 0 else 'L'}{sx(x):.1f},{sy(y):.1f}" for i, (x, y) in enumerate(points))
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="clean price versus yield">'
            f'<line x1="{pad}" y1="{h - pad}" x2="{w - pad}" y2="{h - pad}" stroke="#c9ced8"/>'
            f'<line x1="{pad}" y1="{pad}" x2="{pad}" y2="{h - pad}" stroke="#c9ced8"/>'
            f'<path d="{path}" fill="none" stroke="#2457c5" stroke-width="2"/>'
            f'<circle cx="{sx(mark[0]):.1f}" cy="{sy(mark[1]):.1f}" r="4.5" fill="#d1495b"/>'
            f'<text x="{pad}" y="{h - 10}" font-size="11" fill="#5b6475">{100 * x0:.2f}%</text>'
            f'<text x="{w - pad - 40}" y="{h - 10}" font-size="11" fill="#5b6475">{100 * x1:.2f}%</text>'
            f'<text x="2" y="{pad + 4}" font-size="11" fill="#5b6475">{y1:.1f}</text>'
            f'<text x="2" y="{h - pad}" font-size="11" fill="#5b6475">{y0:.1f}</text></svg>')  # fmt: skip


def write(out: Path, br: BatchResult, m: dict, meta: dict, market: dict, elasticity: dict, showcase: dict | None) -> None:
    report = {"meta": meta, "run_invariants": br.invariants, "run_ok": br.ok, "errors": br.errors,
              "degraded": br.degraded, "quantlib_parity": br.parity, "market_data": market, "metrics": m,
              "elasticity": elasticity}  # fmt: skip
    (out / "report.json").write_text(json.dumps(report, indent=2, default=str))
    (out / "dashboard.html").write_text(_html(br, m, meta, market, elasticity, showcase), encoding="utf-8")


def _f(x: Any, nd: int = 4) -> str:
    """Display only: floats go through kernel.present (banker's rounding of the exact binary value)."""
    if x is None:
        return "–"
    if isinstance(x, float):
        return f"{Decimal(present(x, nd)):,}" if math.isfinite(x) else html.escape(str(x))
    return html.escape(str(x))


def _provenance_html(meta: dict) -> str:
    prov = meta.get("provenance") or {}
    if not prov:
        return ""
    rows = (("requests_sha256", "Requests file SHA-256"), ("valuations_sha256", "valuations.jsonl SHA-256"),
            ("results_digest", "Results digest (same for any worker count)"))  # fmt: skip
    body = "".join(
        f"<tr><td>{html.escape(label)}</td><td class=mono>{html.escape(str(prov.get(k)))}</td></tr>" for k, label in rows
    )
    return ("<h2>Run provenance</h2><table>" + body + "</table><p class=small>Re-check with "
            "<code>python -m src.main verify</code>: exit 1 if any output was edited.</p>")  # fmt: skip


def _html(br: BatchResult, m: dict, meta: dict, market: dict, el: dict, sc: dict | None) -> str:
    e = html.escape
    el = dict(el, validation=el.get("validation") or {})
    par = br.parity.get("max_abs_diff", {})
    tiles = [
        ("Valuations", f"{m['requests']:,}"),
        ("Priced OK", f"{m['status'].get('OK', 0):,}"),
        ("Rejected (reasoned)", f"{m['status'].get('REJECTED', 0):,}"),
        ("Not converged", f"{m['status'].get('NOT_CONVERGED', 0):,}"),
        ("Invariant violations", f"{m['status'].get('INVARIANT_VIOLATION', 0):,}"),
        ("Throughput", f"{m['throughput_per_s']:,} /s"),
        ("p99 latency", f"{m['latency_us']['p99']:.0f} µs"),
        ("QuantLib max |Δ clean|", f"{par.get('clean_price', 0):.1e}" if par else br.parity.get("status", "–")),
        ("Run invariants", "ALL HOLD" if br.ok else "FAILED"),
    ]
    tile_html = "".join(f"<div class=tile><div class=k>{e(k)}</div><div class=v>{e(v)}</div></div>" for k, v in tiles)
    inv_rows = "".join(f"<tr><td>{e(k)}</td><td class={'ok' if v in ('ok', 'skipped') else 'bad'}>{e(v)}</td></tr>"
                       for k, v in br.invariants.items())  # fmt: skip
    par_rows = "".join(f"<tr><td>{e(k)}</td><td>{v:.2e}</td></tr>" for k, v in par.items())
    prov_html = _provenance_html(meta)
    md_events = "".join(f"<li>{e(x)}</li>" for x in market.get("events", [])) or "<li>none</li>"
    banner = "".join(f"<div class=warn>Degraded: {e(d)}</div>" for d in br.degraded)
    if market.get("state") != "OK":
        banner += f"<div class=warn>Market data state: {e(str(market.get('state')))}; curve valuations refused or stamped.</div>"
    el_rows = "".join(
        f"<tr><td>{e(seg)}</td><td>{_f(r.get('elasticity'), 2)}</td><td>{_f((r.get('ci95') or [None])[0], 2)} … "
        f"{_f((r.get('ci95') or [None, None])[1], 2)}</td><td>{r.get('n')}</td><td>{_f(r.get('true_elasticity'), 1)}</td>"
        f"<td>{_f(r.get('scenario_minus_half_pct'), 2)}%</td><td>{e(r.get('status', ''))}</td></tr>"
        for seg, r in el.get("segments", {}).items()
    )
    showcase = ""
    if sc:
        res, ex, req = sc["result"], sc["explain"], sc["request"]
        b = req["bond"]
        flows = ex["flows"]
        shown = flows if len(flows) <= 14 else [*flows[:10], None, *flows[-3:]]
        fr = "".join(
            "<tr><td colspan=7>…</td></tr>" if r is None else
            f"<tr><td>{r['kind']}</td><td>{r['accrual_start']}</td><td>{r['payment_date']}</td><td>{r['amount_per100']:.6f}</td>"
            f"<td>{r['t']:.6f}</td><td>{r['discount_factor']:.8f}</td><td>{r['pv_per100']:.6f} ({r['share_pct']:.1f}%)</td></tr>"
            for r in shown
        )  # fmt: skip
        scen = "".join(f"<tr><td>{s['shift_bp']:+d}</td><td>{s['dirty']:.4f}</td><td>{s['change']:+.4f}</td>"
                       f"<td>{s['dur_cvx_error']:+.2e}</td></tr>" for s in res["scenarios"])  # fmt: skip
        cb = res.get("curve", {})
        conv = "".join(f"<tr><td>{e(k)}</td><td>{e(str(v))}</td></tr>" for k, v in ex["conventions"].items())
        sol = res["solver"]
        svg = _svg_line(ex["price_yield_curve"], (res["yield"], res["clean_price"]))
        showcase = f"""
<h2>Worked valuation: {e(b["bond_id"])} ({100 * b["coupon_rate"]:.3f}% {e(b["maturity_date"])})</h2>
<div class=cols><div>
<table>
<tr><th colspan=2>Primary results (per 100 face)</th></tr>
<tr><td>Quote</td><td>{e(req["quote"]["type"])} = {req["quote"]["value"]}</td></tr>
<tr><td>Settlement</td><td>{e(res["settlement_date"])}</td></tr>
<tr><td>Yield to maturity</td><td>{100 * res["yield"]:.6f}%</td></tr>
<tr><td>Clean / dirty price</td><td>{res["clean_price"]:.6f} / {res["dirty_price"]:.6f}</td></tr>
<tr><td>Accrued interest</td><td>{res["accrued"]:.6f}</td></tr>
<tr><td>Macaulay / modified duration</td><td>{res["macaulay_duration"]:.4f} / {res["modified_duration"]:.4f}</td></tr>
<tr><td>Convexity · DV01</td><td>{res["convexity"]:.4f} · {res["dv01_per100"]:.6f}</td></tr>
<tr><td>Curve fair value (clean)</td><td>{_f(cb.get("clean"), 6)} · spread {_f(cb.get("spread_bp"), 2)} bp</td></tr>
</table>
<table><tr><th colspan=2>Explainability</th></tr>
<tr><td>Formula</td><td class=mono>{e(ex["formula"])}</td></tr>{conv}
<tr><td>Solver</td><td>{e(str(sol.get("method")))}, {sol.get("iterations", "–")} iters, residual {_f(sol.get("residual_per100"), 16)}</td></tr>
<tr><td>Context hash</td><td class=mono>{e(res["manifest"]["context_sha256"][:24])}…</td></tr>
</table></div>
<div><div class=card><b>Clean price vs yield</b> (red = this quote){svg}</div>
<table><tr><th>Shift (bp)</th><th>Dirty (full reprice)</th><th>Change</th><th>Dur+cvx approx. error</th></tr>{scen}</table></div></div>
<table><tr><th>Flow</th><th>Accrual start</th><th>Pays</th><th>Amount</th><th>t (years)</th><th>Discount factor</th><th>PV (share)</th></tr>{fr}
<tr><td colspan=6><b>Sum of PVs = dirty price</b> (invariant V4)</td><td><b>{ex["sum_pv_per100"]:.6f}</b></td></tr></table>"""
    return f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>CAVEN bond valuation run</title><style>
body{{font:14px/1.5 system-ui,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}}
header{{background:#14213d;color:#fff;padding:18px 28px}} h1{{margin:0;font-size:20px}}
main{{padding:18px 28px;max-width:1240px}} h2{{font-size:16px;margin:26px 0 8px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px}}
.tile{{background:#fff;border:1px solid #e3e6ec;border-radius:8px;padding:10px 12px}}
.k{{color:#5b6475;font-size:12px}} .v{{font-size:19px;font-weight:600}}
table{{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e3e6ec;margin-bottom:12px}}
td,th{{padding:5px 9px;border-bottom:1px solid #eef0f3;text-align:left;font-size:13px}} th{{background:#fafbfc}}
.mono{{font-family:ui-monospace,monospace;font-size:12px}} .ok{{color:#1b7f3b;font-weight:600}} .bad{{color:#b3261e;font-weight:700}}
.cols{{display:grid;grid-template-columns:1fr 1fr;gap:14px}} .card{{background:#fff;border:1px solid #e3e6ec;border-radius:8px;padding:10px;margin-bottom:12px}}
.warn{{background:#fff4e5;border:1px solid #f0b46a;border-radius:6px;padding:8px 12px;margin-bottom:10px}}
.small{{color:#5b6475;font-size:12px}} @media(max-width:800px){{.cols{{grid-template-columns:1fr}}}}
</style></head><body>
<header><h1>CAVEN: Convention-Aware Valuation &amp; Explainability Network</h1>
<div class=small style="color:#c9d1e6">{e(str(meta.get("requests_file")))} · valuation {e(str(meta.get("valuation_time")))} · engine {e(str(meta.get("engine")))} · workers {meta.get("workers")}</div></header>
<main>{banner}<div class=tiles>{tile_html}</div>
<div class=cols><div><h2>Run invariants</h2><table>{inv_rows}</table></div>
<div><h2>Independent check vs QuantLib {e(str(br.parity.get("status", "")))} (n={br.parity.get("sample", 0)})</h2>
<table><tr><th>Measure</th><th>max |ours − QuantLib|</th></tr>{par_rows}</table></div></div>
<h2>Market data</h2><table><tr><td>State</td><td>{e(str(market.get("state")))}</td></tr>
<tr><td>Snapshot</td><td>{e(str(market.get("snapshot_id")))} · as of {e(str(market.get("as_of")))} · age {_f(market.get("age_hours"), 1)} h</td></tr>
<tr><td>Content SHA-256</td><td class=mono>{e(str(market.get("sha256")))}</td></tr><tr><td>Fallback events</td><td><ul>{md_events}</ul></td></tr></table>
{prov_html}
{showcase}
<h2>Price elasticity of demand (separate from fair value)</h2>
<p class=small>log Q = a + ε·log P + β·benchmark_yield, OLS with HC1 robust errors. Validation: in {el.get("validation", {}).get("replications")} simulated markets
the 95% CI covered the true ε {100 * el.get("validation", {}).get("coverage", 0):.1f}% of the time (mean bias {_f(el.get("validation", {}).get("mean_bias"), 4)}).</p>
<table><tr><th>Segment</th><th>ε</th><th>95% CI</th><th>n</th><th>True ε (synthetic)</th><th>Demand if price −0.5%</th><th>Status</th></tr>{el_rows}</table>
<h2>Why requests were not priced</h2><table>{"".join(f"<tr><td>{e(k)}</td><td>{v}</td></tr>" for k, v in m["top_rejection_reasons"].items())}</table>
</main></body></html>"""
