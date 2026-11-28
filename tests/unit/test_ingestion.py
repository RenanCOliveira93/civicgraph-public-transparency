"""Acceptance criteria of step 2 on SQLite. tests/integration/test_ingestion_postgres.py repeats them on PostgreSQL."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from civicgraph.catalog.models import Checkpoint, IngestionRun, QualityResult, QuarantineEntry, RawObject
from tests.pipeline_helpers import Pipeline, make_settings, publish_snapshot

PORTAL = "synthetic_municipal_portal"


@pytest.fixture
def pipeline(tmp_path: Path) -> Pipeline:
    return Pipeline(make_settings(tmp_path))


def run_portal_scenario(pipeline: Pipeline) -> None:
    """Snapshot 1, re-run, snapshot 2, backfill; asserts every step-2 acceptance criterion."""
    publish_snapshot(pipeline.settings, PORTAL, "2026-01-15")
    first = pipeline.run(PORTAL)
    assert first.status == "succeeded"
    assert first.stats.cursors == ["2026-01-15"]
    assert first.stats.duplicates == 1  # planted exact duplicate row
    assert first.stats.quarantined_invalid == 1  # planted CNPJ with wrong check digits
    contracts = pipeline.current(PORTAL, "contract")
    assert contracts["CT-2025-002"].payload["value"] == "780000.00"
    assert "OB999998" in pipeline.current(PORTAL, "expense")

    # Re-running with nothing new: no cursor, no new objects, no new versions.
    state_before = pipeline.snapshot_state(PORTAL)
    again = pipeline.run(PORTAL)
    assert again.stats.cursors == [] and again.stats.records_new == 0
    assert pipeline.snapshot_state(PORTAL) == state_before

    # The portal publishes a new snapshot: amendment becomes version 2, withdrawn payment is closed.
    publish_snapshot(pipeline.settings, PORTAL, "2026-07-15")
    second = pipeline.run(PORTAL)
    assert second.stats.cursors == ["2026-07-15"]
    assert second.stats.records_changed == 1 and second.stats.records_withdrawn == 1
    assert second.stats.payloads_replayed == 3  # orgaos, servidores, licitacoes unchanged -> same hash
    versions = pipeline.versions(PORTAL, "contract", "CT-2025-002")
    assert [(v.version, v.is_current, v.payload["value"]) for v in versions] == [
        (1, False, "780000.00"),
        (2, True, "975000.00"),
    ]
    assert versions[0].observed_to is not None
    ghost = pipeline.versions(PORTAL, "expense", "OB999998")
    assert len(ghost) == 1 and ghost[0].withdrawn and not ghost[0].is_current

    # Backfill rebuilds from the raw store and lands on exactly the same state.
    incremental_state = pipeline.snapshot_state(PORTAL)
    rebuilt = pipeline.run(PORTAL, mode="backfill")
    assert rebuilt.stats.payloads_new == 0 and rebuilt.stats.payloads_replayed == 10
    assert pipeline.snapshot_state(PORTAL) == incremental_state

    with pipeline.sessions() as session:
        assert session.scalar(select(Checkpoint.cursor).where(Checkpoint.source_id == PORTAL)) == "2026-07-15"
        assert len(session.scalars(select(RawObject).where(RawObject.source_id == PORTAL)).all()) == 7
        reasons = session.scalars(select(QuarantineEntry.reason).where(QuarantineEntry.source_id == PORTAL)).all()
        assert reasons and all("CNPJ" in r for r in reasons)
        checks = session.scalars(select(QualityResult).where(QualityResult.run_id == rebuilt.run_id)).all()
        assert {c.check_name for c in checks} >= {
            "invalid_rate",
            "duplicate_rate",
            "ref:contract_external_id->contract",
            "ref:bid_external_id->bid",
            "freshness_days",
        }
        assert all(c.passed for c in checks if c.severity == "error")


def test_portal_scenario(pipeline: Pipeline) -> None:
    run_portal_scenario(pipeline)


def test_every_synthetic_source_ingests_cleanly(pipeline: Pipeline) -> None:
    for source_id in ("synthetic_company_registry", "synthetic_electoral", "synthetic_city_council", PORTAL):
        for snapshot in ("2026-01-15", "2026-07-15"):
            src = Path(__file__).resolve().parents[2] / "data" / "synthetic" / source_id / snapshot
            if src.exists():
                publish_snapshot(pipeline.settings, source_id, snapshot)
        result = pipeline.run(source_id)
        assert result.status == "succeeded", [q for q in result.quality if not q.passed]
    assert len(pipeline.current("synthetic_company_registry", "partnership")) == 15  # Pavimentar has two
    assert len(pipeline.current("synthetic_electoral", "candidate")) == 21  # 4 executive + 17 council


def test_quality_error_blocks_the_run(tmp_path: Path) -> None:
    settings = make_settings(tmp_path).model_copy(update={"quality": make_settings(tmp_path).quality.model_copy(
        update={"max_invalid_rate": 0.0})})  # fmt: skip
    pipeline = Pipeline(settings)
    publish_snapshot(settings, PORTAL, "2026-01-15")
    result = pipeline.run(PORTAL)
    assert result.status == "blocked"
    with pipeline.sessions() as session:
        assert session.scalar(select(IngestionRun.status).where(IngestionRun.run_id == result.run_id)) == "blocked"


def test_failed_run_is_recorded(pipeline: Pipeline, monkeypatch: pytest.MonkeyPatch) -> None:
    publish_snapshot(pipeline.settings, PORTAL, "2026-01-15")

    def explode(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(pipeline.service.raw_store, "put", explode)
    with pytest.raises(OSError, match="disk full"):
        pipeline.run(PORTAL)
    with pipeline.sessions() as session:
        run = session.scalars(select(IngestionRun)).one()
        assert run.status == "failed" and "disk full" in (run.error or "")
        assert session.scalar(select(Checkpoint.cursor)) is None  # nothing checkpointed: retry is safe


def test_unregistered_source_is_refused(pipeline: Pipeline) -> None:
    with pytest.raises(KeyError):
        pipeline.run("scraped_blog")
