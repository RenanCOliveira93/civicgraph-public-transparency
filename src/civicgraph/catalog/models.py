"""Catalog schema (SQLAlchemy 2.0). Portable between PostgreSQL (production) and SQLite (local demo, unit tests).

Bookkeeping only: what was fetched, when, from where, which record versions exist, what failed and why.
The graph (Neo4j) is rebuilt from ``records`` at any time.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, ClassVar

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JsonType = JSON().with_variant(JSONB(), "postgresql")
SCHEMA_VERSION = 1


def _uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        dict[str, Any]: JsonType,
        datetime: DateTime(timezone=True),
        date: Date(),
    }


class SchemaInfo(Base):
    __tablename__ = "schema_info"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_at: Mapped[datetime]


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # backfill | incremental
    status: Mapped[str] = mapped_column(String(16))  # running | succeeded | failed | blocked
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    cursors: Mapped[dict[str, Any]] = mapped_column(default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(default=dict)
    error: Mapped[str | None] = mapped_column(Text)


class RawObject(Base):
    """One distinct payload. Identity = (source_id, source_hash): the same bytes are stored once."""

    __tablename__ = "raw_objects"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    storage_uri: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime]
    first_run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"))
    parsed_at: Mapped[datetime | None]
    parser_version: Mapped[str | None] = mapped_column(String(32))


class PayloadObservation(Base):
    """A payload seen under a cursor: the same bytes can be observed in many snapshots (replay needs all)."""

    __tablename__ = "payload_observations"
    __table_args__ = (Index("ix_observation_cursor", "source_id", "cursor", "file_name", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(String(64))
    cursor: Mapped[str] = mapped_column(String(128))
    file_name: Mapped[str] = mapped_column(String(512))
    source_hash: Mapped[str] = mapped_column(String(64))
    source_url: Mapped[str] = mapped_column(Text)
    retrieved_at: Mapped[datetime]
    published_at: Mapped[date | None]
    run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"))


class RecordVersion(Base):
    """A version of a source record. A new version is created only when the content hash changes."""

    __tablename__ = "records"
    __table_args__ = (
        Index("ix_records_natural_key", "source_id", "record_type", "external_id", "version", unique=True),
        Index("ix_records_current", "source_id", "record_type", "is_current"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(String(64))
    record_type: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer)
    contract_version: Mapped[str] = mapped_column(String(16))
    record_hash: Mapped[str] = mapped_column(String(64))
    source_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]]
    provenance: Mapped[dict[str, Any]]
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    observed_from: Mapped[datetime]  # system time: first retrieval showing this content
    observed_to: Mapped[datetime | None]  # superseded or withdrawn at
    withdrawn: Mapped[bool] = mapped_column(Boolean, default=False)
    first_run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"))
    last_seen_run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"))


class QuarantineEntry(Base):
    __tablename__ = "quarantine"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64))
    source_hash: Mapped[str] = mapped_column(String(64))
    record_type: Mapped[str] = mapped_column(String(32))
    locator: Mapped[str] = mapped_column(String(512))
    reason_kind: Mapped[str] = mapped_column(String(16))  # invalid | policy | conflict
    reason: Mapped[str] = mapped_column(Text)
    excerpt: Mapped[str] = mapped_column(Text)  # redacted


class Checkpoint(Base):
    __tablename__ = "checkpoints"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    cursor: Mapped[str] = mapped_column(String(128))
    updated_at: Mapped[datetime]
    run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"))


class QualityResult(Base):
    __tablename__ = "quality_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.run_id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64))
    check_name: Mapped[str] = mapped_column(String(64))
    record_type: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8))  # error | warn
    passed: Mapped[bool] = mapped_column(Boolean)
    observed: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
