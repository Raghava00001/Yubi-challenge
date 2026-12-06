"""End-to-end scenarios through the real CLI, as an operator would hit them.

    python benchmarks/e2e_scenarios.py        # ~1 minute; exits 1 if any scenario fails

Each scenario runs `python -m src.main ...` in a subprocess against files on disk and
checks the exit code and what lands in out/report.json. Unit tests cover the same
logic in-process; this proves the wiring (CLI -> providers -> pipeline -> report).
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("E2E_DIR", "/tmp/caven-e2e"))
VT = "2026-12-04T18:00:00+05:30"
N = "3000"
results: list[tuple[str, bool, str]] = []


def cli(*args: str, env: dict | None = None, stdin: str | None = None) -> subprocess.CompletedProcess:
    e = dict(os.environ, **(env or {}))
    return subprocess.run([sys.executable, "-m", "src.main", *args], cwd=ROOT, env=e, input=stdin,
                          capture_output=True, text=True, timeout=300)  # fmt: skip


def report(out: Path) -> dict:
    return json.loads((out / "report.json").read_text())


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def market_copy(tag: str) -> Path:
    m = WORK / f"m_{tag}"
    shutil.rmtree(m, ignore_errors=True)
    shutil.copytree(WORK / "data" / "market", m)
    return m


def evaluate(m: Path, tag: str, *extra: str, vt: str = VT, env: dict | None = None) -> tuple[int, dict]:
    out = WORK / f"o_{tag}"
    p = cli("evaluate", "--requests", str(WORK / "data" / "requests.jsonl"), "--market-dir", str(m),
            "--valuation-time", vt, "--out", str(out), *extra, env=env)  # fmt: skip
    return p.returncode, (report(out) if (out / "report.json").exists() else {})


def main() -> int:
    shutil.rmtree(WORK, ignore_errors=True)
    key = {"MARKET_DATA_KEY": "e2e-secret"}

    # 1. one-command run (signed market data)
    p = cli("run", "--requests", N, "--data", str(WORK / "data"), "--out", str(WORK / "o_run"), env=key)
    r = report(WORK / "o_run")
    check("run: exit 0, all run invariants hold", p.returncode == 0 and r["run_ok"], str(r["run_invariants"]))
    check("run: market data signed and OK from primary", r["market_data"]["state"] == "OK" and r["market_data"]["signed"])

    # 2. primary missing -> secondary
    m = market_copy("nopri")
    (m / "primary.json").unlink()
    code, r = evaluate(m, "nopri", env=key)
    ev = r.get("market_data", {}).get("events", [])
    check(
        "fallback: primary missing -> secondary",
        code == 0 and r["market_data"]["state"] == "OK" and "using secondary" in ev,
        str(ev),
    )

    # 3. primary tampered (signature no longer matches) -> secondary
    m = market_copy("forged")
    snap = json.loads((m / "primary.json").read_text())
    snap["pillars"][3]["zero_rate"] += 0.01
    (m / "primary.json").write_text(json.dumps(snap))
    code, r = evaluate(m, "forged", env=key)
    ev = r.get("market_data", {}).get("events", [])
    check("security: tampered primary rejected by HMAC, secondary used", code == 0 and any("signature" in e for e in ev), str(ev))

    # 4. primary is hostile JSON -> secondary
    m = market_copy("nan")
    (m / "primary.json").write_text((m / "secondary.json").read_text().replace('"zero_rate": 0.0', '"zero_rate": NaN', 1)
                                    if '"zero_rate": 0.0' in (m / "secondary.json").read_text() else "{NaN}")  # fmt: skip
    code, r = evaluate(m, "nan", env=key)
    ev = r.get("market_data", {}).get("events", [])
    check("security: non-JSON/NaN primary rejected, secondary used", code == 0 and "using secondary" in ev, str(ev))

    # 4b. primary dated 9999 (used to crash the whole run) -> secondary
    m = market_copy("y9999")
    snap = json.loads((m / "primary.json").read_text())
    snap["valuation_date"] = "9999-12-31"
    (m / "primary.json").write_text(json.dumps(snap))
    code, r = evaluate(m, "y9999")  # unsigned run: the date check itself must catch it
    ev = r.get("market_data", {}).get("events", [])
    check("security: primary dated 9999 rejected (no crash), secondary used", code == 0 and "using secondary" in ev, str(ev[:1]))

    # 5. primary and secondary missing -> last-good cache
    m = market_copy("cache")
    (m / "primary.json").unlink()
    (m / "secondary.json").unlink()
    code, r = evaluate(m, "cache", env=key)
    ev = r.get("market_data", {}).get("events", [])
    check("fallback: both sources missing -> last-good cache", code == 0 and "using cache" in ev, str(ev))

    # 6. a curve dated for another day is never used to value today's trades
    m = market_copy("olddate")
    code, r = evaluate(m, "olddate", vt="2026-12-07T18:00:00+05:30", env=key)
    ev = r.get("market_data", {}).get("events", [])
    refused = r["market_data"]["state"] == "DATA_UNAVAILABLE" and all("curve date" in e for e in ev)
    check("market data: curve for another date refused -> DATA_UNAVAILABLE", code == 0 and refused, str(ev[:1]))

    # 6b. same-day data older than --max-age-hours -> STALE_DATA: curve refused, yields still priced
    m = market_copy("stale")
    code, r = evaluate(m, "stale", "--max-age-hours", "0.25", env=key)
    cs = r.get("metrics", {}).get("curve_states", {})
    check("freshness: 30-min-old data with 15-min limit -> STALE_DATA, curve refused",
          code == 0 and r["market_data"]["state"] == "STALE_DATA" and "STALE_DATA" in cs and "OK" not in cs, str(cs))  # fmt: skip

    # 6c. ... unless the operator opts in, and then every curve result is stamped STALE
    m = market_copy("stale2")
    code, r = evaluate(m, "stale2", "--max-age-hours", "0.25", "--allow-stale", env=key)
    cs = r.get("metrics", {}).get("curve_states", {})
    check(
        "freshness: --allow-stale prices off stale data, stamped STALE", code == 0 and "STALE" in cs and "OK" not in cs, str(cs)
    )

    # 7. nothing usable -> DATA_UNAVAILABLE, yield valuations continue
    empty = WORK / "m_empty"
    empty.mkdir()
    code, r = evaluate(empty, "empty", env=key)
    check("fallback: no market data -> DATA_UNAVAILABLE, run continues",
          code == 0 and r["market_data"]["state"] == "DATA_UNAVAILABLE", str(r["run_invariants"]))  # fmt: skip

    # 8. streaming from stdin gives the same deterministic results as the file
    lines = (WORK / "data" / "requests.jsonl").read_text()
    args = ["--market-dir", str(WORK / "data" / "market"), "--valuation-time", VT]
    p = cli("evaluate", "--requests", "-", *args, "--out", str(WORK / "o_stdin"), env=key, stdin=lines)
    d1 = report(WORK / "o_run")["meta"]["provenance"]["results_digest"]
    d2 = report(WORK / "o_stdin")["meta"]["provenance"]["results_digest"]
    check("streaming: stdin run == file run (results_digest)", p.returncode == 0 and d1 == d2, f"{d1[:12]} vs {d2[:12]}")

    # 9. worker processes SIGKILLed three times mid-run -> pool heals, every line answered once,
    #    and the results digest equals an undisturbed run of the same file
    big = WORK / "big.jsonl"
    big.write_text(lines * 10)  # duplicate ids are fine: they exercise R2 too
    calm = WORK / "o_calm"
    cli("evaluate", "--requests", str(big), *args, "--out", str(calm), "--workers", "2", env=key)
    out = WORK / "o_kill"
    cmd = [sys.executable, "-m", "src.main", "evaluate", "--requests", str(big), *args, "--out", str(out), "--workers", "2"]
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(os.environ, **key))
    kills = 0
    deadline = time.monotonic() + 60
    while kills < 3 and proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.7)
        kids = subprocess.run(["pgrep", "-P", str(proc.pid)], capture_output=True, text=True).stdout.split()
        if kids:
            os.kill(int(kids[0]), signal.SIGKILL)
            kills += 1
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        proc.kill()
        check("fault: workers SIGKILLed mid-run -> healed", False, "HUNG")
    else:
        r = report(out)
        n_out = len((out / "valuations.jsonl").read_text().splitlines())
        same = r["meta"]["provenance"]["results_digest"] == report(calm)["meta"]["provenance"]["results_digest"]
        ok = proc.returncode == 0 and n_out == len(big.read_text().splitlines()) and same and len(r["degraded"]) >= 1
        check("fault: workers SIGKILLed mid-run -> healed, same results as a calm run", ok,
              f"kills={kills} degraded={len(r['degraded'])} lines={n_out} same_digest={same}")  # fmt: skip

    # 9b. Ctrl-C mid-run -> exit 130, no traceback, no orphan worker processes
    out = WORK / "o_int"
    icmd = [sys.executable, "-m", "src.main", "evaluate", "--requests", str(big), *args, "--out", str(out), "--workers", "2"]
    proc = subprocess.Popen(icmd, cwd=ROOT, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, env=dict(os.environ, **key))  # fmt: skip
    time.sleep(2.5)
    kids = subprocess.run(["pgrep", "-P", str(proc.pid)], capture_output=True, text=True).stdout.split()
    proc.send_signal(signal.SIGINT)
    try:
        _, err = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        err = "HUNG"
    time.sleep(0.5)
    orphans = [k for k in kids if subprocess.run(["kill", "-0", k], capture_output=True).returncode == 0]
    check("interrupt: Ctrl-C -> exit 130, no traceback, no orphan workers",
          proc.returncode == 130 and "Traceback" not in err and not orphans and len(kids) == 2,
          f"exit={proc.returncode} workers_before={len(kids)} orphans={len(orphans)}")  # fmt: skip

    # 10. tamper detection
    p1 = cli("verify", "--out", str(WORK / "o_run"))
    f = WORK / "o_run" / "valuations.jsonl"
    f.write_text(f.read_text().replace('"status": "OK"', '"status": "OK" ', 1))
    p2 = cli("verify", "--out", str(WORK / "o_run"))
    check("verify: clean run passes, edited output fails", p1.returncode == 0 and p2.returncode == 1)

    # 11. single bond with full trace; ex-coupon; ambiguous convention refused
    p = cli("price", "examples/request.json")
    t = json.loads(p.stdout) if p.returncode == 0 else {}
    check("price: trace sums to the dirty price",
          p.returncode == 0 and abs(t["trace"]["sum_pv_per100"] - t["result"]["dirty_price"]) < 1e-9)  # fmt: skip
    req = json.loads((ROOT / "examples" / "request.json").read_text())
    req["trade_date"] = "2027-01-15"  # 2027-01-22 coupon, 10-day record date -> ex from 2027-01-12
    req["bond"]["ex_coupon_days"] = 10
    (WORK / "ex.json").write_text(json.dumps(req))
    p = cli("price", str(WORK / "ex.json"))
    acc = json.loads(p.stdout)["result"].get("accrued") if p.returncode == 0 else None
    check("price: ex-coupon settlement gives negative accrued", acc is not None and acc < 0, f"accrued={acc}")
    req["bond"]["day_count"] = "30/360"
    (WORK / "amb.json").write_text(json.dumps(req))
    p = cli("price", str(WORK / "amb.json"))
    check("gateway: ambiguous '30/360' refused (exit 2)", p.returncode == 2 and "unsupported day_count" in p.stdout)

    # 12. elasticity command
    p = cli("elasticity", "examples/demand_history.json")
    check("elasticity: estimates with confidence intervals", p.returncode == 0 and "ci95" in p.stdout.lower())

    bad = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} scenarios passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
