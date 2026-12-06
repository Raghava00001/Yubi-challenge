import json

from src.main import main


def test_run_end_to_end_writes_verified_outputs(tmp_path, capsys):
    out = tmp_path / "out"
    code = main(["run", "--requests", "600", "--data", str(tmp_path / "d"), "--out", str(out), "--workers", "1"])
    assert code == 0
    rep = json.loads((out / "report.json").read_text())
    assert rep["run_ok"] and all(v in ("ok", "skipped") for v in rep["run_invariants"].values())
    assert len((out / "valuations.jsonl").read_text().splitlines()) == 600
    page = (out / "dashboard.html").read_text()
    assert "Worked valuation" in page and "default-src 'none'" in page
    assert "ALL HOLD" in capsys.readouterr().out


def test_price_command_prints_a_trace(tmp_path, capsys):
    assert main(["price", "examples/request.json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["result"]["status"] == "OK"
    assert abs(out["trace"]["sum_pv_per100"] - out["result"]["dirty_price"]) < 1e-9


def test_price_command_rejects_bad_input(tmp_path):
    p = tmp_path / "r.json"
    p.write_text('{"request_id": "x"}')
    assert main(["price", str(p)]) == 2
    assert main(["price", str(tmp_path / "missing.json")]) == 2


def test_evaluate_requires_timezone(tmp_path):
    assert main(["evaluate", "--requests", "x", "--market-dir", "m", "--valuation-time", "2026-12-04T18:00"]) == 2


def test_elasticity_command(tmp_path, capsys):
    assert main(["elasticity", "examples/demand_history.json"]) == 0
    assert "GSEC-5Y" in capsys.readouterr().out


def test_results_digest_is_reproducible_and_verify_detects_tampering(tmp_path, capsys):
    """Same inputs -> same results_digest whatever the worker count; verify catches an edited output."""
    digests = []
    for w in ("1", "2"):
        out = tmp_path / f"o{w}"
        assert main(["run", "--requests", "800", "--data", str(tmp_path / "d"), "--out", str(out), "--workers", w]) == 0
        digests.append(json.loads((out / "report.json").read_text())["meta"]["provenance"]["results_digest"])
    assert digests[0] == digests[1]
    out = tmp_path / "o2"
    assert main(["verify", "--out", str(out)]) == 0
    f = out / "valuations.jsonl"
    f.write_text(f.read_text().replace('"status": "OK"', '"status": "OK" ', 1))
    assert main(["verify", "--out", str(out)]) == 1
    assert main(["verify", "--out", str(tmp_path / "nothing")]) == 2


import pytest  # noqa: E402


@pytest.mark.parametrize(
    "args",
    [
        ["run", "--requests", "0"],
        ["run", "--requests", "-5"],
        ["run", "--workers", "0"],
        ["run", "--max-age-hours", "nan"],  # used to crash with a traceback
        ["run", "--max-age-hours", "-1"],
        ["run", "--valuation-date", "9999-12-31"],  # used to overflow date arithmetic
    ],
)
def test_bad_arguments_exit_2_without_traceback(args, tmp_path, capsys):
    try:
        code = main([*args, "--data", str(tmp_path / "d"), "--out", str(tmp_path / "o")])
    except SystemExit as e:  # argparse rejects with exit 2
        code = e.code
    assert code == 2
    assert "Traceback" not in capsys.readouterr().err


def test_missing_requests_file_and_bad_history_exit_2(tmp_path):
    vt = ["--valuation-time", "2026-12-04T18:00:00+05:30", "--out", str(tmp_path / "o")]
    assert main(["evaluate", "--requests", str(tmp_path / "nope.jsonl"), "--market-dir", str(tmp_path), *vt]) == 2
    req = tmp_path / "r.jsonl"
    req.write_text("{}\n")
    hist = tmp_path / "h.json"
    hist.write_text("[1, 2]")
    assert main(["evaluate", "--requests", str(req), "--market-dir", str(tmp_path), "--demand-history", str(hist), *vt]) == 2
    assert main(["elasticity", str(hist)]) == 2


def test_malformed_history_segments_are_not_estimable(tmp_path, capsys):
    hist = tmp_path / "h.json"
    hist.write_text('{"A": [1, 2], "B": {"price": [1, 2], "quantity": [1]}, "C": {"price": [true], "quantity": [1]}}')
    assert main(["elasticity", str(hist)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert {k: v["status"] for k, v in out.items()} == {"A": "NOT_ESTIMABLE", "B": "NOT_ESTIMABLE", "C": "NOT_ESTIMABLE"}


def test_checks_that_examined_nothing_say_skipped_not_ok(tmp_path):
    """A file of junk prices nothing: R4 and R6 must report 'skipped', never a vacuous 'ok'."""
    out = tmp_path / "o"
    assert main(["run", "--requests", "5", "--data", str(tmp_path / "d"), "--out", str(out), "--workers", "1"]) == 0
    junk = tmp_path / "junk.jsonl"
    junk.write_text("not json\n" * 20)
    args = ["evaluate", "--requests", str(junk), "--market-dir", str(tmp_path / "d" / "market"),
            "--valuation-time", "2026-12-04T18:00:00+05:30", "--out", str(out), "--workers", "1"]  # fmt: skip
    assert main(args) == 0
    inv = json.loads((out / "report.json").read_text())["run_invariants"]
    assert inv["R4 deterministic"] == inv["R5 adversarial rejected"] == inv["R6 QuantLib parity"] == "skipped"
