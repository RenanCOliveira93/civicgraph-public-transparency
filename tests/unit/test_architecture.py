"""ADR-0001: imports only point upstream in the pipeline."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

PACKAGE = REPO_ROOT / "src" / "civicgraph"
PIPELINE = ["connectors", "raw", "normalization", "entity_resolution", "graph", "retrieval", "api"]
SHARED = {"config", "contracts", "catalog", "observability", "__init__"}
EXTRA_ALLOWED: dict[str, set[str]] = {
    "contracts": {"config"},
    "catalog": {"config", "contracts", "observability"},
    "observability": {"config"},
    "synthetic": {"contracts"},
    "evaluation": set(PIPELINE) - {"api"} | SHARED,
    "flows": set(PIPELINE) - {"api"} | {"evaluation"} | SHARED,
}


def _allowed(layer: str) -> set[str]:
    if layer in PIPELINE:
        return set(PIPELINE[: PIPELINE.index(layer) + 1]) | SHARED
    return EXTRA_ALLOWED.get(layer, set()) | {layer, "__init__", "config"}


def _imported_layers(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        for name in names:
            parts = name.split(".")
            if parts[0] == "civicgraph" and len(parts) > 1:
                found.add(parts[1])
    return found


LAYERS = sorted(p.name for p in PACKAGE.iterdir() if p.is_dir() and not p.name.startswith("_"))


@pytest.mark.parametrize("layer", LAYERS)
def test_layer_imports_point_upstream(layer: str) -> None:
    violations = {}
    for module in (PACKAGE / layer).rglob("*.py"):
        bad = _imported_layers(module) - _allowed(layer)
        if bad:
            violations[str(module.relative_to(REPO_ROOT))] = sorted(bad)
    assert not violations, f"{layer} imports downstream layers: {violations}"


def test_every_layer_documents_its_responsibility() -> None:
    for layer in LAYERS:
        doc = ast.get_docstring(ast.parse((PACKAGE / layer / "__init__.py").read_text()))
        assert doc, f"{layer}/__init__.py needs a docstring describing the layer"
