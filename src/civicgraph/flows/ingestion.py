"""Ingestion pipeline: connector -> raw store -> parser -> versioned records + quarantine -> quality checks.

Modes (ADR-0005):

- ``incremental``: fetch cursors strictly after the checkpoint and apply them.
- ``backfill``: rebuild the source's record versions by replaying every stored raw payload in cursor order, then
  fetch any cursor the connector offers that the raw store does not have yet. Raw bytes are the source of truth,
  so a backfill after a parser change reproduces history without re-downloading.

Each cursor is applied in its own transaction and then checkpointed, so a crash resumes at the next cursor.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from civicgraph.catalog.models import (
    Checkpoint,
    IngestionRun,
    PayloadObservation,
    QualityResult,
    QuarantineEntry,
    RawObject,
    RecordVersion,
)
from civicgraph.config import Settings
from civicgraph.connectors.base import Connector, FetchedPayload
from civicgraph.contracts.provenance import SourceKind
from civicgraph.contracts.records import SourceRecord
from civicgraph.contracts.sources import get_source
from civicgraph.normalization.parsing import Parser, PayloadContext, Rejected
from civicgraph.normalization.quality import CheckResult, RunCounts, run_quality_checks
from civicgraph.raw.store import RawStore

log = logging.getLogger(__name__)
Mode = Literal["incremental", "backfill"]


def as_utc(value: datetime) -> datetime:
    """SQLite drops tzinfo; everything in the catalog is UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def record_hash(record: SourceRecord) -> str:
    """Content hash excluding provenance: a re-publication with identical content is not a new version."""
    body = record.model_dump(mode="json", exclude={"provenance"})
    canonical = json.dumps({"type": record.RECORD_TYPE, "body": body}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class RunStats:
    cursors: list[str] = field(default_factory=list)
    payloads_seen: int = 0
    payloads_new: int = 0
    payloads_replayed: int = 0
    records_seen: int = 0
    records_new: int = 0
    records_changed: int = 0
    records_unchanged: int = 0
    records_withdrawn: int = 0
    duplicates: int = 0
    conflicts: int = 0
    quarantined_invalid: int = 0
    quarantined_policy: int = 0


@dataclass
class RunResult:
    run_id: str
    source_id: str
    mode: Mode
    status: str
    stats: RunStats
    quality: list[CheckResult]


class _CursorApplier:
    """Applies the payloads of one cursor inside one transaction."""

    def __init__(self, session: Session, run_id: str, parser: Parser, full_snapshot: bool, counts: RunCounts) -> None:
        self.session = session
        self.run_id = run_id
        self.parser = parser
        self.full_snapshot = full_snapshot
        self.counts = counts
        self.seen: dict[str, dict[str, str]] = defaultdict(dict)  # record type -> external_id -> hash
        self.observed_at: datetime | None = None

    def apply(self, ctx: PayloadContext, stats: RunStats) -> None:
        self.observed_at = ctx.payload.retrieved_at
        for item in self.parser.parse(ctx):
            if isinstance(item, Rejected):
                self._quarantine(ctx, item, stats)
                continue
            self._upsert(item, stats)

    def _quarantine(self, ctx: PayloadContext, item: Rejected, stats: RunStats) -> None:
        if item.reason_kind == "policy":
            stats.quarantined_policy += 1
        else:
            stats.quarantined_invalid += 1
            self.counts.invalid[item.record_type] += 1
        self.session.add(
            QuarantineEntry(
                run_id=self.run_id,
                source_id=ctx.source.source_id,
                source_hash=ctx.source_hash,
                record_type=item.record_type,
                locator=item.locator,
                reason_kind=item.reason_kind,
                reason=item.reason,
                excerpt=item.excerpt,
            )
        )

    def _upsert(self, record: SourceRecord, stats: RunStats) -> None:
        source_id, record_type, external_id = record.natural_key
        digest = record_hash(record)
        stats.records_seen += 1
        self.counts.seen[record_type] += 1
        previous = self.seen[record_type].get(external_id)
        if previous is not None:
            if previous == digest:
                stats.duplicates += 1
                self.counts.duplicates[record_type] += 1
            else:
                stats.conflicts += 1
                self.counts.invalid[record_type] += 1
                self.session.add(
                    QuarantineEntry(
                        run_id=self.run_id,
                        source_id=source_id,
                        source_hash=record.provenance.source_hash,
                        record_type=record_type,
                        locator=record.provenance.record_locator,
                        reason_kind="conflict",
                        reason=f"external_id {external_id} appears twice in the same cursor with different content",
                        excerpt="",
                    )
                )
            return
        self.seen[record_type][external_id] = digest

        key = (
            RecordVersion.source_id == source_id,
            RecordVersion.record_type == record_type,
            RecordVersion.external_id == external_id,
        )
        current = self.session.scalar(select(RecordVersion).where(*key, RecordVersion.is_current.is_(True)))
        observed = record.provenance.retrieved_at
        if current is not None and current.record_hash == digest:
            current.last_seen_run_id = self.run_id
            stats.records_unchanged += 1
            return
        if current is not None:
            current.is_current = False
            current.observed_to = observed
            stats.records_changed += 1
            version = current.version + 1
        else:
            version = (self.session.scalar(select(func.max(RecordVersion.version)).where(*key)) or 0) + 1
            stats.records_new += 1
        self.session.add(
            RecordVersion(
                source_id=source_id,
                record_type=record_type,
                external_id=external_id,
                version=version,
                contract_version=record.CONTRACT_VERSION,
                record_hash=digest,
                source_hash=record.provenance.source_hash,
                payload=record.model_dump(mode="json", exclude={"provenance"}),
                provenance=record.provenance.model_dump(mode="json"),
                is_current=True,
                observed_from=observed,
                first_run_id=self.run_id,
                last_seen_run_id=self.run_id,
            )
        )
        self.session.flush()

    def withdraw_missing(self, source_id: str, stats: RunStats) -> None:
        """Full snapshots only: current records of a type present in this cursor but absent from it."""
        if not self.full_snapshot or self.observed_at is None:
            return
        for record_type, present in self.seen.items():
            rows = self.session.scalars(
                select(RecordVersion).where(
                    RecordVersion.source_id == source_id,
                    RecordVersion.record_type == record_type,
                    RecordVersion.is_current.is_(True),
                    RecordVersion.external_id.not_in(list(present)),
                )
            ).all()
            for row in rows:
                row.is_current = False
                row.withdrawn = True
                row.observed_to = self.observed_at
                stats.records_withdrawn += 1


class IngestionService:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        raw_store: RawStore,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.raw_store = raw_store
        self.clock = clock

    # -- public API ------------------------------------------------------------------------------

    def run(self, connector: Connector, parser: Parser, mode: Mode) -> RunResult:
        source_id = connector.source.source_id
        get_source(source_id)  # only registered sources
        run_id = self._start_run(source_id, mode)
        stats, counts = RunStats(), RunCounts()
        last_retrieved: datetime | None = None
        try:
            for cursor, payloads in self._plan(connector, mode, run_id):
                last_retrieved = self._apply_cursor(connector, parser, run_id, cursor, payloads, stats, counts) or (
                    last_retrieved
                )
            quality = self._quality(source_id, run_id, counts, last_retrieved)
            blocked = any(q.severity == "error" and not q.passed for q in quality)
            status = "blocked" if blocked else "succeeded"
            self._finish_run(run_id, status, stats, None)
            log.info("ingestion %s %s: %s %s", source_id, mode, status, asdict(stats))
            return RunResult(run_id, source_id, mode, status, stats, quality)
        except Exception as exc:
            self._finish_run(run_id, "failed", stats, f"{type(exc).__name__}: {exc}")
            raise

    # -- planning --------------------------------------------------------------------------------

    def _plan(self, connector: Connector, mode: Mode, run_id: str) -> Iterator[tuple[str, Iterable[FetchedPayload]]]:
        source_id = connector.source.source_id
        if mode == "incremental":
            for cursor in connector.list_cursors(self._checkpoint(source_id)):
                yield cursor, connector.fetch(cursor)
            return
        with self.sessions() as session, session.begin():
            session.execute(delete(RecordVersion).where(RecordVersion.source_id == source_id))
            session.execute(delete(Checkpoint).where(Checkpoint.source_id == source_id))
            stored = sorted(
                set(session.scalars(select(PayloadObservation.cursor).where(PayloadObservation.source_id == source_id)))
            )
        to_fetch = [c for c in connector.list_cursors(None) if c not in stored]
        for cursor in sorted({*stored, *to_fetch}):
            yield cursor, (self._replay(source_id, cursor) if cursor in stored else connector.fetch(cursor))

    def _replay(self, source_id: str, cursor: str) -> Iterator[FetchedPayload]:
        with self.sessions() as session:
            rows = session.execute(
                select(PayloadObservation, RawObject)
                .join(
                    RawObject,
                    (RawObject.source_id == PayloadObservation.source_id)
                    & (RawObject.source_hash == PayloadObservation.source_hash),
                )
                .where(PayloadObservation.source_id == source_id, PayloadObservation.cursor == cursor)
                .order_by(PayloadObservation.file_name)
            ).all()
        for observation, obj in rows:
            yield FetchedPayload(
                source_id=source_id,
                cursor=cursor,
                file_name=observation.file_name,
                source_url=observation.source_url,
                content=self.raw_store.get(obj.storage_uri),
                content_type=obj.content_type,
                retrieved_at=as_utc(observation.retrieved_at),
                published_at=observation.published_at,
            )

    # -- applying --------------------------------------------------------------------------------

    def _apply_cursor(
        self,
        connector: Connector,
        parser: Parser,
        run_id: str,
        cursor: str,
        payloads: Iterable[FetchedPayload],
        stats: RunStats,
        counts: RunCounts,
    ) -> datetime | None:
        source = connector.source
        stats.cursors.append(cursor)
        with self.sessions() as session, session.begin():
            applier = _CursorApplier(session, run_id, parser, connector.full_snapshot, counts)
            for payload in payloads:
                stats.payloads_seen += 1
                digest, uri, newly_written = self.raw_store.put(source.source_id, payload.content)
                obj = session.get(RawObject, (source.source_id, digest))
                if obj is None:
                    stats.payloads_new += 1
                    obj = RawObject(
                        source_id=source.source_id,
                        source_hash=digest,
                        content_type=payload.content_type,
                        size_bytes=len(payload.content),
                        storage_uri=uri,
                        first_seen_at=payload.retrieved_at,
                        first_run_id=run_id,
                    )
                    session.add(obj)
                elif not newly_written:
                    stats.payloads_replayed += 1
                self._observe(session, payload, digest, run_id)
                applier.apply(PayloadContext(payload, source, digest), stats)
                obj.parsed_at = self.clock()
                obj.parser_version = parser.version
            applier.withdraw_missing(source.source_id, stats)
            self._save_checkpoint(session, source.source_id, cursor, run_id)
        return applier.observed_at

    # -- bookkeeping -----------------------------------------------------------------------------

    @staticmethod
    def _observe(session: Session, payload: FetchedPayload, digest: str, run_id: str) -> None:
        """Latest observation of (cursor, file) wins: a re-fetch of the same cursor may return new bytes."""
        existing = session.scalar(
            select(PayloadObservation).where(
                PayloadObservation.source_id == payload.source_id,
                PayloadObservation.cursor == payload.cursor,
                PayloadObservation.file_name == payload.file_name,
            )
        )
        if existing is None:
            session.add(
                PayloadObservation(
                    source_id=payload.source_id,
                    cursor=payload.cursor,
                    file_name=payload.file_name,
                    source_hash=digest,
                    source_url=payload.source_url,
                    retrieved_at=payload.retrieved_at,
                    published_at=payload.published_at,
                    run_id=run_id,
                )
            )
        elif existing.source_hash != digest:
            existing.source_hash, existing.retrieved_at, existing.run_id = digest, payload.retrieved_at, run_id
            existing.source_url, existing.published_at = payload.source_url, payload.published_at

    def _checkpoint(self, source_id: str) -> str | None:
        with self.sessions() as session:
            return session.scalar(select(Checkpoint.cursor).where(Checkpoint.source_id == source_id))

    def _save_checkpoint(self, session: Session, source_id: str, cursor: str, run_id: str) -> None:
        checkpoint = session.get(Checkpoint, source_id)
        if checkpoint is None:
            session.add(Checkpoint(source_id=source_id, cursor=cursor, updated_at=self.clock(), run_id=run_id))
        elif cursor > checkpoint.cursor:
            checkpoint.cursor, checkpoint.updated_at, checkpoint.run_id = cursor, self.clock(), run_id

    def _start_run(self, source_id: str, mode: Mode) -> str:
        with self.sessions() as session, session.begin():
            run = IngestionRun(source_id=source_id, mode=mode, status="running", started_at=self.clock())
            session.add(run)
            session.flush()
            return run.run_id

    def _finish_run(self, run_id: str, status: str, stats: RunStats, error: str | None) -> None:
        with self.sessions() as session, session.begin():
            session.execute(
                update(IngestionRun)
                .where(IngestionRun.run_id == run_id)
                .values(
                    status=status,
                    finished_at=self.clock(),
                    stats=asdict(stats),
                    error=error,
                    cursors={"applied": stats.cursors},
                )
            )

    def _quality(
        self, source_id: str, run_id: str, counts: RunCounts, retrieved_at: datetime | None
    ) -> list[CheckResult]:
        with self.sessions() as session, session.begin():
            rows = session.execute(
                select(RecordVersion.record_type, RecordVersion.payload, RecordVersion.provenance).where(
                    RecordVersion.source_id == source_id, RecordVersion.is_current.is_(True)
                )
            ).all()
            current: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for record_type, payload, provenance in rows:
                current[record_type].append({**payload, "provenance": provenance})
            # Freshness only makes sense for continuously published sources (spending, procurement).
            kind = get_source(source_id).kind
            fresh = kind in {SourceKind.SPENDING, SourceKind.PROCUREMENT}
            results = run_quality_checks(current, counts, retrieved_at, self.settings.quality, fresh)
            for r in results:
                session.add(
                    QualityResult(
                        run_id=run_id,
                        source_id=source_id,
                        check_name=r.check_name,
                        record_type=r.record_type,
                        severity=r.severity,
                        passed=r.passed,
                        observed=r.observed,
                        threshold=r.threshold,
                        details=r.details,
                    )
                )
        return results
