"""Graph builder and whitelisted templates on the synthetic city (in-memory backend)."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from civicgraph.cli import app
from civicgraph.entity_resolution.service import EntityResolutionService
from civicgraph.graph.memory_store import MemoryGraphStore
from civicgraph.graph.model import GraphData
from civicgraph.graph.neo4j_store import Neo4jGraphStore
from civicgraph.graph.queries import TEMPLATES, TRAVERSABLE, validate_params
from civicgraph.graph.service import GraphNotReadyError, build_graph_data
from tests.pipeline_helpers import Pipeline, load_all_synthetic, make_settings

PORTAL = "synthetic_municipal_portal"
SEMSA, SEMOB = f"agency:{PORTAL}:SEMSA", f"agency:{PORTAL}:SEMOB"
HORIZONTE, PAVIMENTAR, ALFA, MEDSUL = "company:92563314", "company:91858422", "company:95932370", "company:99216544"
EVIDENCE_KEYS = ("evidence_id", "source_id", "source_url", "source_hash", "retrieved_at", "license", "record_locator")


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory: pytest.TempPathFactory) -> Pipeline:
    loaded = load_all_synthetic(Pipeline(make_settings(tmp_path_factory.mktemp("graph"))))
    EntityResolutionService(loaded.settings, loaded.sessions).run()
    return loaded


@pytest.fixture(scope="module")
def data(pipeline: Pipeline) -> GraphData:
    return build_graph_data(pipeline.sessions)


@pytest.fixture(scope="module")
def store(data: GraphData) -> MemoryGraphStore:
    return MemoryGraphStore(data)


def _uid(store: MemoryGraphStore, text: str, label: str = "Person") -> str:
    rows = store.run("entity_lookup", {"text": text, "labels": [label]}).rows
    assert rows, f"no {label} matching {text!r}"
    return str(rows[0]["uid"])


# -- builder ---------------------------------------------------------------------------------------


def test_graph_shape_and_no_dangling_references(data: GraphData) -> None:
    summary = data.summary()
    assert summary["dangling_references"] == {}
    assert summary["nodes"]["Company"] == 14
    assert summary["nodes"]["PublicAgency"] == 7
    assert summary["relationships"]["PAID"] == 159
    assert summary["relationships"]["TO_COMPANY"] == summary["nodes"]["Expense"]


def test_every_relationship_and_fact_carries_evidence(data: GraphData) -> None:
    for rel in data.rels.values():
        assert rel.props.get("evidence_id"), rel.uid
        if rel.type == "DERIVED_FROM":
            assert data.nodes[rel.end].label == "SourceDocument"
            continue
        missing = [k for k in EVIDENCE_KEYS if not rel.props.get(k)]
        assert not missing, (rel.uid, missing)
        assert 0.0 < rel.props["confidence"] <= 1.0
    for node in data.nodes.values():
        if node.label in ("Contract", "Bid", "Expense", "Campaign", "Proposal", "PublicRole"):
            assert all(node.props.get(k) for k in EVIDENCE_KEYS), node.uid
            assert any(r.type == "DERIVED_FROM" and r.start == node.uid for r in data.rels.values())


def _cpf_ok(digits: str) -> bool:
    nums = [int(d) for d in digits]
    if len(set(nums)) == 1:
        return False
    for size in (9, 10):
        check = sum(n * w for n, w in zip(nums[:size], range(size + 1, 1, -1), strict=True)) * 10 % 11 % 10
        if check != nums[size]:
            return False
    return True


def test_no_unmasked_cpf_or_digest_in_graph(data: GraphData) -> None:
    hashes = ("uid", "source_hash", "evidence_id", "record_locator", "source_url")
    texts = [
        str(v)
        for props in [n.props for n in data.nodes.values()] + [r.props for r in data.rels.values()]
        for k, v in props.items()
        if k not in hashes and not k.endswith("_uid")
    ]
    cpf = re.compile(r"(?<![\w.])(\d{3})\.?(\d{3})\.?(\d{3})-?(\d{2})(?![\w])")
    leaked = [t for t in texts for m in cpf.finditer(t) if _cpf_ok("".join(m.groups()))]
    assert leaked == []
    assert all("cpf_digest" not in props for props in [n.props for n in data.nodes.values()])
    masked = [n.props["cpf_masked"] for n in data.nodes.values() if n.props.get("cpf_masked")]
    assert masked and all(m.startswith("***.") for m in masked)


def test_build_is_deterministic(pipeline: Pipeline, data: GraphData) -> None:
    again = build_graph_data(pipeline.sessions)
    assert again.nodes == data.nodes
    assert again.rels == data.rels


def test_catalog_corrections_reach_the_graph(data: GraphData) -> None:
    # Snapshot 2 withdrew OB999998 and amended CT-2025-002 (see data/synthetic/README.md).
    assert not any("OB999998" in uid for uid in data.nodes)
    contract = data.nodes[f"contract:{PORTAL}:CT-2025-002"]
    assert contract.props["retrieved_at"].startswith("2026-07-15")


def test_graph_requires_entity_resolution(tmp_path: Path) -> None:
    pipeline = Pipeline(make_settings(tmp_path))
    load_all_synthetic(pipeline)
    with pytest.raises(GraphNotReadyError):
        build_graph_data(pipeline.sessions)


# -- templates -------------------------------------------------------------------------------------


def test_supplier_links_to_donors_returns_only_planted_cases(store: MemoryGraphStore) -> None:
    result = store.run("supplier_links_to_donors", {"min_bids": 2})
    assert {r["company_uid"] for r in result.rows} == {HORIZONTE, PAVIMENTAR}
    pavimentar = next(r for r in result.rows if r["company_uid"] == PAVIMENTAR)
    assert pavimentar["link_confidence"] < 1.0  # registry typo -> the partner link is weaker, and says so
    for path in result.paths:
        assert path.evidence_ids and len(path.evidence_ids) == len(path.edges)
    # A threshold of one bid also lets the single-bid supplier in: the rule, not the data, decides.
    assert ALFA in {r["company_uid"] for r in store.run("supplier_links_to_donors", {"min_bids": 1}).rows}


def test_period_filters_apply_to_payments_and_bids(store: MemoryGraphStore) -> None:
    empty = store.run("supplier_links_to_donors", {"date_to": "2020-01-01"})
    assert empty.rows == [] and empty.summary == {"companies": 0, "links": 0}
    full = store.run("company_public_money", {"company_uid": HORIZONTE})
    half = store.run("company_public_money", {"company_uid": HORIZONTE, "date_to": "2025-06-30"})
    assert 0 < half.summary["total_cents"] < full.summary["total_cents"]
    assert all(r["last_date"] <= date(2025, 6, 30) for r in half.rows)


def test_supplier_concentration(store: MemoryGraphStore) -> None:
    result = store.run("supplier_concentration", {"agency_uid": SEMSA})
    assert result.rows[0]["company_uid"] == MEDSUL
    assert result.summary["top_share"] > 0.9
    assert result.summary["hhi"] > 8000
    assert sum(r["share"] for r in result.rows) == pytest.approx(1.0, abs=1e-4)
    assert result.paths[0].nodes[-1].uid == MEDSUL


def test_monthly_spending_peak(store: MemoryGraphStore) -> None:
    result = store.run("monthly_spending", {"agency_uid": SEMOB})
    assert result.summary["peak_month"] == "2025-12"
    assert result.summary["peak_to_mean"] > 2.5
    assert [r["month"] for r in result.rows] == sorted(r["month"] for r in result.rows)


def test_contracts_active_on_respects_validity(store: MemoryGraphStore) -> None:
    as_of = date(2026, 3, 1)
    result = store.run("contracts_active_on", {"as_of": as_of.isoformat()})
    assert result.summary["contracts"] == 10
    assert all(r["valid_from"] <= as_of <= r["valid_to"] for r in result.rows)
    assert store.run("contracts_active_on", {"as_of": "2019-01-01"}).rows == []


def test_shortest_path_from_mayor_to_supplier(store: MemoryGraphStore) -> None:
    helena, ricardo = _uid(store, "helena prado"), _uid(store, "ricardo menezes")
    result = store.run("shortest_paths", {"source_uid": helena, "target_uid": HORIZONTE})
    assert result.summary["hops"] == 3
    best = result.paths[0]
    assert [n.label for n in best.nodes] == ["Person", "Campaign", "Person", "Company"]
    assert best.nodes[2].uid == ricardo
    assert {e.type for e in best.edges} == {"RAN_IN", "DONATED_TO", "PARTNER_OF"}
    assert set(e.type for p in result.paths for e in p.edges) <= set(TRAVERSABLE)
    too_short = store.run("shortest_paths", {"source_uid": helena, "target_uid": HORIZONTE, "max_hops": 2})
    assert too_short.summary == {"hops": None, "paths": 0}


def test_mask_twin_is_not_linked_to_the_partner_company(store: MemoryGraphStore) -> None:
    ana = _uid(store, "ana beatriz coutinho")
    relations = {r["relation"] for r in store.run("person_network", {"person_uid": ana}).rows}
    assert "PARTNER_OF" not in relations


def test_person_network_and_profile(store: MemoryGraphStore) -> None:
    helena = _uid(store, "helena prado")
    network = store.run("person_network", {"person_uid": helena})
    assert "RAN_IN" in {r["relation"] for r in network.rows}
    assert all(r["evidence_id"] for r in network.rows)
    profile = store.run("entity_profile", {"uid": helena})
    assert profile.summary["found"] is True
    assert profile.rows[0]["label"] == "Person"
    assert store.run("entity_profile", {"uid": "person:nope"}).summary == {"found": False}


def test_entity_lookup_is_accent_and_case_insensitive(store: MemoryGraphStore) -> None:
    rows = store.run("entity_lookup", {"text": "AGUA VIVA", "labels": ["Company"]}).rows
    assert rows[0]["name"] == "ÁGUA VIVA SANEAMENTO LTDA"


@pytest.mark.parametrize(
    ("template", "params"),
    [
        ("shortest_paths", {"source_uid": "a", "target_uid": "b", "max_hops": 9}),
        ("company_public_money", {"company_uid": "x", "date_from": "2026-01-01", "date_to": "2025-01-01"}),
        ("entity_lookup", {"text": "x"}),
        ("entity_lookup", {"text": "abc", "cypher": "MATCH (n) DETACH DELETE n"}),
        ("entity_lookup", {"text": "abc", "labels": ["SourceDocument"]}),
    ],
)
def test_invalid_parameters_are_rejected(template: str, params: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        validate_params(template, params)


def test_only_whitelisted_templates_run(store: MemoryGraphStore) -> None:
    with pytest.raises(KeyError, match="unknown template"):
        store.run("MATCH (n) RETURN n", {})
    assert set(TEMPLATES) == {name[1:] for name in dir(store) if name[1:] in TEMPLATES}


# -- Neo4j writer (no server: a recording driver) --------------------------------------------------


class RecordingDriver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute_query(self, query: str, params: dict[str, Any], **_: Any) -> tuple[list[dict[str, Any]], None, None]:
        self.calls.append((query, params))
        return ([{"c": 0}] if "count(" in query else []), None, None


def test_neo4j_writer_batches_and_never_interpolates_values(data: GraphData) -> None:
    driver = RecordingDriver()
    Neo4jGraphStore(driver, "neo4j").write(data, batch_size=100)  # type: ignore[arg-type]
    queries = [q for q, _ in driver.calls]
    assert any(q.startswith("CREATE CONSTRAINT node_uid") for q in queries)
    merges = [(q, p) for q, p in driver.calls if "UNWIND $rows" in q]
    assert all(len(p["rows"]) <= 100 for _, p in merges)
    assert sum(len(p["rows"]) for q, p in merges if "MERGE (n:Node" in q) == len(data.nodes)
    assert sum(len(p["rows"]) for q, p in merges if "MERGE (a)-[r:" in q) == len(data.rels)
    build_ids = {p["build_id"] for _, p in merges}
    assert len(build_ids) == 1
    assert any("DETACH DELETE" in q and "build_id <> $build_id" in q for q in queries)
    some_uid = next(iter(data.nodes))
    assert not any(some_uid in q for q in queries)


# -- CLI -------------------------------------------------------------------------------------------


def test_cli_graph_query(pipeline: Pipeline, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_DATABASE__URL", pipeline.settings.database.url.get_secret_value())
    runner = CliRunner()
    built = runner.invoke(app, ["graph", "build", "--dry-run"])
    assert built.exit_code == 0, built.output
    assert json.loads(built.output)["dangling_references"] == {}
    result = runner.invoke(app, ["graph", "query", "supplier_concentration", "-p", f"agency_uid={SEMSA}", "--paths"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["rows"][0]["company_uid"] == MEDSUL and payload["paths"]
    assert runner.invoke(app, ["graph", "query", "drop_everything"]).exit_code != 0
