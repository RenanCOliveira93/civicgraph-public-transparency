"""Shared builders for ingestion tests (unit on SQLite, integration on PostgreSQL)."""

from __future__ import annotations

import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from civicgraph.catalog.models import RecordVersion
from civicgraph.config import Settings
from civicgraph.flows.factory import build_connector, build_parser, build_raw_store, build_sessions
from civicgraph.flows.ingestion import IngestionService, Mode, RunResult
from tests.conftest import REPO_ROOT

SYNTHETIC = REPO_ROOT / "data" / "synthetic"


def make_settings(tmp_path: Path, database_url: str | None = None) -> Settings:
    return Settings(
        database={"url": database_url or f"sqlite:///{tmp_path / 'catalog.sqlite'}"},
        paths={"data_dir": tmp_path, "raw_dir": tmp_path / "raw", "synthetic_dir": tmp_path / "synthetic"},
    )


def publish_snapshot(settings: Settings, source_id: str, snapshot: str) -> None:
    """Copy one committed snapshot into the test's synthetic dir (simulates the portal publishing it)."""
    shutil.copytree(SYNTHETIC / source_id / snapshot, settings.paths.synthetic_dir / source_id / snapshot)


class Pipeline:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.sessions: sessionmaker[Session] = build_sessions(settings)
        self.service = IngestionService(settings, self.sessions, build_raw_store(settings))

    def run(self, source_id: str, mode: Mode = "incremental") -> RunResult:
        return self.service.run(build_connector(source_id, self.settings), build_parser(source_id, self.settings), mode)

    def current(self, source_id: str, record_type: str) -> dict[str, RecordVersion]:
        with self.sessions() as session:
            rows = session.scalars(
                select(RecordVersion).where(
                    RecordVersion.source_id == source_id,
                    RecordVersion.record_type == record_type,
                    RecordVersion.is_current.is_(True),
                )
            ).all()
        return {r.external_id: r for r in rows}

    def versions(self, source_id: str, record_type: str, external_id: str) -> list[RecordVersion]:
        with self.sessions() as session:
            return list(
                session.scalars(
                    select(RecordVersion)
                    .where(
                        RecordVersion.source_id == source_id,
                        RecordVersion.record_type == record_type,
                        RecordVersion.external_id == external_id,
                    )
                    .order_by(RecordVersion.version)
                ).all()
            )

    def snapshot_state(self, source_id: str) -> set[tuple[str, str, int, str, bool, bool]]:
        """Everything that defines the catalog state for a source, minus run ids and timestamps of the run."""
        with self.sessions() as session:
            rows = session.scalars(select(RecordVersion).where(RecordVersion.source_id == source_id)).all()
        return {(r.record_type, r.external_id, r.version, r.record_hash, r.is_current, r.withdrawn) for r in rows}


SYNTHETIC_SOURCES = (
    "synthetic_company_registry",
    "synthetic_electoral",
    "synthetic_municipal_portal",
    "synthetic_city_council",
)


def load_all_synthetic(pipeline: Pipeline) -> Pipeline:
    """Publish every committed snapshot of every synthetic source and ingest them in order."""
    for source in SYNTHETIC_SOURCES:
        for snapshot in sorted(p.name for p in (SYNTHETIC / source).iterdir()):
            publish_snapshot(pipeline.settings, source, snapshot)
        assert pipeline.run(source).status == "succeeded"
    return pipeline
