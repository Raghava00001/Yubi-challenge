"""The architecture is enforced, not just drawn: these tests fail if a layer rule is broken.

Layers (an arrow means "may import"):

    domain   <- pure: dates, day counts, term sheets, schedules (imports no other layer)
    infra    <- pure: strict JSON
    analytics<- pure: elasticity
    market   -> domain, infra
    pricing  -> domain, market
    verify   -> domain, market, pricing         (the only place QuantLib may appear)
    app      -> everything above
    main     -> everything (CLI)
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
ALLOWED = {
    "domain": set(),
    "infra": set(),
    "analytics": set(),
    "market": {"domain", "infra"},
    "pricing": {"domain", "market"},
    "verify": {"domain", "market", "pricing"},
    "app": {"domain", "infra", "market", "pricing", "verify", "analytics"},
}
MAX_FUNCTION_LINES = 110  # current longest is ~100 (the HTML template); budgets only go down


def _modules():
    for p in sorted(SRC.rglob("*.py")):
        yield p, ast.parse(p.read_text(encoding="utf-8"))


def _layer_imports(p: Path, tree: ast.AST) -> set[str]:
    pkg = p.relative_to(SRC).parts[:-1]
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level > 0:
            base = list(pkg)[: len(pkg) - (n.level - 1)] if n.level > 1 else list(pkg)
            parts = base + (n.module.split(".") if n.module else [])
            if parts:
                out.add(parts[0])
        elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("src."):
            out.add(n.module.split(".")[1])
    return out


def test_layers_only_import_downwards():
    bad = []
    for p, tree in _modules():
        layer = p.relative_to(SRC).parts[0]
        if layer not in ALLOWED:
            continue  # main.py, __init__.py
        for dep in _layer_imports(p, tree) - {layer}:
            if dep not in ALLOWED[layer]:
                bad.append(f"{p.relative_to(SRC)} imports {dep}")
    assert not bad, bad


def test_quantlib_is_only_an_oracle():
    users = [p.relative_to(SRC).as_posix() for p, t in _modules()
             for n in ast.walk(t) if isinstance(n, ast.Import) and any(a.name == "QuantLib" for a in n.names)]  # fmt: skip
    assert users == ["verify/parity.py"], users


def test_no_eval_exec_bare_except_or_stray_print():
    bad = []
    for p, tree in _modules():
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in {"eval", "exec"}:
                bad.append(f"{p.name}:{n.lineno} {n.func.id}")
            if isinstance(n, ast.ExceptHandler) and n.type is None:
                bad.append(f"{p.name}:{n.lineno} bare except")
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print" and p.name != "main.py":
                bad.append(f"{p.name}:{n.lineno} print outside the CLI")
    assert not bad, bad


def test_function_length_budget():
    long = [(f"{p.name}:{n.name}", n.end_lineno - n.lineno + 1) for p, t in _modules() for n in ast.walk(t)
            if isinstance(n, ast.FunctionDef) and n.end_lineno - n.lineno + 1 > MAX_FUNCTION_LINES]  # fmt: skip
    assert not long, long
