"""The Neo4j backend must return exactly what the in-memory oracle returns, for every template (ADR-0009)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from civicgraph.entity_resolution.service import EntityResolutionService
from civicgraph.graph.memory_store import MemoryGraphStore
from civicgraph.graph.model import GraphData
from civicgraph.graph.neo4j_store import Neo4jGraphStore
from civicgraph.graph.queries import TEMPLATES
from civicgraph.graph.service import build_graph_data
from tests.pipeline_helpers import Pipeline, load_all_synthetic, make_settings

pytestmark = pytest.mark.integration

PORTAL = "synthetic_municipal_portal"
HORIZONTE, MEDSUL = "company:92563314", "company:99216544"


@pytest.fixture(scope="module")
def graph(tmp_path_factory: pytest.TempPathFactory) -> GraphData:
    pipeline = load_all_synthetic(Pipeline(make_settings(Path(tmp_path_factory.mktemp("parity")))))
    EntityResolutionService(pipeline.settings, pipeline.sessions).run()
    return build_graph_data(pipeline.sessions)


@pytest.fixture(scope="module")
def neo4j(graph: GraphData) -> Iterator[Neo4jGraphStore]:
    uri = os.environ.get("PYTEST_NEO4J_URI")
    if not uri:
        pytest.skip("PYTEST_NEO4J_URI not set (run `make test-integration`)")
    store = Neo4jGraphStore.connect(uri, "neo4j", os.environ.get("PYTEST_NEO4J_PASSWORD", ""))
    store.write(graph, batch_size=250)
    yield store
    store.close()


def _person(memory: MemoryGraphStore, text: str) -> str:
    return str(memory.run("entity_lookup", {"text": text, "labels": ["Person"]}).rows[0]["uid"])


def _cases(memory: MemoryGraphStore) -> list[tuple[str, dict[str, Any]]]:
    helena, ricardo = _person(memory, "helena prado"), _person(memory, "ricardo menezes")
    ana, patricia = _person(memory, "ana beatriz coutinho"), _person(memory, "patricia nunes")
    return [
        ("entity_lookup", {"text": "helena"}),
        ("entity_lookup", {"text": "LTDA", "labels": ["Company"], "limit": 50}),
        ("entity_lookup", {"text": "secretaria"}),
        ("entity_profile", {"uid": helena}),
        ("entity_profile", {"uid": HORIZONTE}),
        ("entity_profile", {"uid": "person:missing"}),
        ("company_public_money", {"company_uid": HORIZONTE}),
        ("company_public_money", {"company_uid": MEDSUL, "date_from": "2025-03-01", "date_to": "2025-09-30"}),
        ("supplier_links_to_donors", {}),
        ("supplier_links_to_donors", {"min_bids": 1}),
        ("supplier_links_to_donors", {"date_to": "2025-03-31", "min_bids": 1}),
        ("supplier_concentration", {"agency_uid": f"agency:{PORTAL}:SEMSA"}),
        ("supplier_concentration", {"agency_uid": f"agency:{PORTAL}:SEMOB", "date_from": "2025-07-01"}),
        ("monthly_spending", {}),
        ("monthly_spending", {"agency_uid": f"agency:{PORTAL}:SEMOB"}),
        ("monthly_spending", {"agency_uid": f"agency:{PORTAL}:SEMOB", "date_to": "2019-01-01"}),
        ("contracts_active_on", {"as_of": "2026-03-01"}),
        ("contracts_active_on", {"as_of": "2025-06-01", "agency_uid": f"agency:{PORTAL}:SEMED"}),
        ("person_network", {"person_uid": helena}),
        ("person_network", {"person_uid": ricardo}),
        ("person_network", {"person_uid": ana}),
        ("person_network", {"person_uid": patricia}),
        ("shortest_paths", {"source_uid": helena, "target_uid": HORIZONTE}),
        ("shortest_paths", {"source_uid": ricardo, "target_uid": MEDSUL, "max_hops": 6, "limit": 10}),
        ("shortest_paths", {"source_uid": helena, "target_uid": HORIZONTE, "max_hops": 2}),
    ]


def test_parity_for_every_template(graph: GraphData, neo4j: Neo4jGraphStore) -> None:
    memory = MemoryGraphStore(graph)
    cases = _cases(memory)
    assert {name for name, _ in cases} == set(TEMPLATES)
    for template, params in cases:
        expected = memory.run(template, params).model_dump(mode="json")
        actual = neo4j.run(template, params).model_dump(mode="json")
        assert actual == expected, f"{template} {params}"


def test_write_is_idempotent_and_removes_stale_elements(graph: GraphData, neo4j: Neo4jGraphStore) -> None:
    expected = {"nodes": len(graph.nodes), "relationships": len(graph.rels)}
    assert neo4j.counts() == expected
    first = neo4j.write(graph)
    assert {k: first[k] for k in expected} == expected
    # A smaller graph (e.g. a withdrawn source) replaces the previous build instead of accumulating.
    smaller = GraphData()
    for node in list(graph.nodes.values())[:10]:
        smaller.add_node(node.uid, node.label, node.props)
    assert neo4j.write(smaller)["nodes"] == 10
    neo4j.write(graph)
    assert neo4j.counts() == expected
