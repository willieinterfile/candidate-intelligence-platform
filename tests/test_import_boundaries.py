"""Static (AST) enforcement of the non-negotiable import boundaries from
platform/README.md. Pure standard library — runs without the app's dependencies
installed, so it is safe in CI before `pip install`.

Invariant 2:  only `gateway/` imports the `anthropic` SDK.
Invariant 7:  `app.ee` is never imported by scoring / ranking / gateway code.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

PLATFORM = pathlib.Path(__file__).resolve().parents[1]

_SKIP_DIRS = {"__pycache__", ".venv", "node_modules", "dist", "tests"}


def _py_files() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for p in PLATFORM.rglob("*.py"):
        if _SKIP_DIRS & set(p.parts):
            continue
        out.append(p)
    return out


def _imported_names(path: pathlib.Path) -> set[str]:
    """Every module path referenced by `import x` / `from x import ...`."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import — not used in this codebase, ignore
                continue
            mod = node.module or ""
            names.add(mod)
            names.update(f"{mod}.{a.name}" for a in node.names)
    return names


def _rel(path: pathlib.Path) -> str:
    return path.relative_to(PLATFORM).as_posix()


# --- invariant 2 ----------------------------------------------------------

def test_only_gateway_imports_anthropic():
    offenders = []
    for path in _py_files():
        if _rel(path).startswith("gateway/"):
            continue
        if any(n == "anthropic" or n.startswith("anthropic.") for n in _imported_names(path)):
            offenders.append(_rel(path))
    assert not offenders, (
        "Only gateway/ may import the anthropic SDK (invariant 2). Offenders: " + ", ".join(offenders)
    )


def test_gateway_client_defers_the_anthropic_import():
    """The SDK import must sit inside the call method, not at module top level,
    so importing the gateway does not require the SDK to be installed."""
    client = PLATFORM / "gateway" / "client.py"
    tree = ast.parse(client.read_text(encoding="utf-8"))
    top_level = {
        alias.name
        for node in tree.body
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "anthropic" not in top_level, "anthropic must be imported lazily inside gateway.client"


# --- invariant 7 --------------------------------------------------------

# Mirrors the banner in app/ee.py. These modules decide, score, rank or feed the
# model — none may have any import path to the EE data.
EE_FORBIDDEN = {
    "api/app/assessments.py",
    "api/app/rubrics.py",
    "api/app/pipeline.py",
    "api/app/decisions.py",
    "workers/evaluate.py",
    "workers/oad.py",
    "workers/ingest.py",
}


def _touches_ee(name: str) -> bool:
    # app.ee and app.ee.* — and app.ee_reporting, which itself reads the ee store.
    return name in ("app.ee", "app.ee_reporting") or name.startswith(("app.ee.", "app.ee_reporting."))


@pytest.mark.parametrize("rel", sorted(EE_FORBIDDEN))
def test_scoring_code_does_not_import_ee(rel):
    path = PLATFORM / rel
    assert path.exists(), f"expected {rel} to exist"
    offenders = [n for n in _imported_names(path) if _touches_ee(n)]
    assert not offenders, (
        f"{rel} imports {offenders} — EE data must never reach scoring / ranking code (invariant 7)"
    )


def test_gateway_never_imports_ee_or_app_models():
    """gateway/ only knows config + its own package. It must not reach into the
    domain models, and certainly not app.ee."""
    for path in _py_files():
        if not _rel(path).startswith("gateway/"):
            continue
        for n in _imported_names(path):
            assert not n.startswith("app.ee"), f"{_rel(path)} imports {n}"
            assert not n.startswith("app.assessments"), f"{_rel(path)} imports {n}"
