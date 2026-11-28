"""Loads mentions from the catalog, runs the resolver and persists entities, links, review items, redirects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from civicgraph.catalog.models import (
    Entity,
    EntityMention,
    EntityRedirect,
    ErRun,
    IdentityOverride,
    IngestionRun,
    RecordVersion,
    ReviewItem,
)
from civicgraph.config import Settings
from civicgraph.entity_resolution.mentions import Mention, SourceRow, extract_mentions
from civicgraph.entity_resolution.resolver import Override, Resolution, resolve


@dataclass
class ErRunResult:
    run_id: str
    resolution: Resolution
    mentions: list[Mention]
    sources: dict[str, str]


def loadable_sources(session: Session) -> dict[str, str]:
    """source_id -> latest ingestion run id, only for sources whose latest run succeeded (ADR-0006)."""
    latest: dict[str, IngestionRun] = {}
    for run in session.scalars(select(IngestionRun).where(IngestionRun.status != "running")):
        if run.source_id not in latest or run.started_at > latest[run.source_id].started_at:
            latest[run.source_id] = run
    return {source: run.run_id for source, run in latest.items() if run.status == "succeeded"}


def load_rows(session: Session, sources: list[str]) -> list[SourceRow]:
    rows = session.execute(
        select(RecordVersion.source_id, RecordVersion.record_type, RecordVersion.external_id, RecordVersion.payload)
        .where(RecordVersion.is_current.is_(True), RecordVersion.source_id.in_(sources))
        .order_by(RecordVersion.source_id, RecordVersion.record_type, RecordVersion.external_id)
    ).all()
    return [SourceRow(*row) for row in rows]


class EntityResolutionService:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.clock = clock

    def add_override(self, kind: str, mention_a: str, mention_b: str, author: str, reason: str) -> int:
        if kind not in {"must_link", "cannot_link"}:
            raise ValueError("kind must be must_link or cannot_link")
        if not reason.strip():
            raise ValueError("an override needs a reason (it is part of the audit trail)")
        with self.sessions() as session, session.begin():
            opposite = session.scalar(
                select(IdentityOverride).where(
                    IdentityOverride.active.is_(True),
                    IdentityOverride.kind != kind,
                    ((IdentityOverride.mention_a == mention_a) & (IdentityOverride.mention_b == mention_b))
                    | ((IdentityOverride.mention_a == mention_b) & (IdentityOverride.mention_b == mention_a)),
                )
            )
            if opposite is not None:
                opposite.active = False  # the newest human decision wins; the old one stays for audit
            override = IdentityOverride(
                kind=kind,
                mention_a=mention_a,
                mention_b=mention_b,
                author=author,
                reason=reason,
                created_at=self.clock(),
            )
            session.add(override)
            session.flush()
            return override.id

    def run(self) -> ErRunResult:
        with self.sessions() as session, session.begin():
            sources = loadable_sources(session)
            er_run = ErRun(started_at=self.clock(), status="running", sources=sources)
            session.add(er_run)
            session.flush()
            run_id = er_run.run_id
            mentions = list(extract_mentions(load_rows(session, sorted(sources))))
            overrides = [
                Override(o.kind, o.mention_a, o.mention_b, o.author, o.reason)
                for o in session.scalars(
                    select(IdentityOverride).where(IdentityOverride.active.is_(True)).order_by(IdentityOverride.id)
                )
            ]
            previous = dict(session.execute(select(EntityMention.mention_id, EntityMention.entity_id)).all())
            resolution = resolve(mentions, self.settings.entity_resolution, overrides, previous)
            self._persist(session, run_id, resolution, mentions)
            er_run.status = "succeeded"
            er_run.finished_at = self.clock()
            er_run.stats = _stats(resolution, mentions)
        return ErRunResult(run_id, resolution, mentions, sources)

    def _persist(self, session: Session, run_id: str, resolution: Resolution, mentions: list[Mention]) -> None:
        session.execute(delete(ReviewItem))
        session.execute(delete(EntityMention))
        session.execute(delete(Entity))
        session.flush()
        for entity in resolution.entities.values():
            session.add(
                Entity(
                    entity_id=entity.entity_id,
                    entity_type=entity.entity_type,
                    canonical_name=entity.canonical_name,
                    confidence=entity.confidence,
                    attributes={**entity.attributes, "mention_count": len(entity.mention_ids)},
                    er_run_id=run_id,
                )
            )
        session.flush()
        for m in mentions:
            link = resolution.links[m.mention_id]
            session.add(
                EntityMention(
                    mention_id=m.mention_id,
                    entity_id=resolution.assignment[m.mention_id],
                    entity_type=m.entity_type,
                    source_id=m.source_id,
                    record_type=m.record_type,
                    external_id=m.external_id,
                    role=m.role,
                    name_as_published=m.name,
                    rule=link.rule,
                    confidence=link.confidence,
                    matched_mention_id=link.matched_mention_id,
                    evidence=link.evidence,
                    er_run_id=run_id,
                )
            )
        for item in resolution.review:
            session.add(
                ReviewItem(
                    er_run_id=run_id,
                    mention_id=item.mention_id,
                    candidate_entity_ids={
                        "entity_ids": [resolution.assignment.get(c, c) for c in item.candidate_entity_ids]
                    },
                    rule=item.rule,
                    confidence=item.confidence,
                    reason=item.reason,
                )
            )
        live = set(resolution.entities)
        for old, new in resolution.redirects.items():
            for chained in session.scalars(select(EntityRedirect).where(EntityRedirect.new_entity_id == old)):
                chained.new_entity_id = new
            existing = session.get(EntityRedirect, old)
            if existing is None:
                session.add(EntityRedirect(old_entity_id=old, new_entity_id=new, er_run_id=run_id, reason="merged"))
            else:
                existing.new_entity_id, existing.er_run_id = new, run_id
        session.execute(delete(EntityRedirect).where(EntityRedirect.old_entity_id.in_(live)))


def _stats(resolution: Resolution, mentions: list[Mention]) -> dict[str, object]:
    by_type: dict[str, int] = {}
    for entity in resolution.entities.values():
        by_type[entity.entity_type] = by_type.get(entity.entity_type, 0) + 1
    rules: dict[str, int] = {}
    for link in resolution.links.values():
        rules[link.rule] = rules.get(link.rule, 0) + 1
    return {
        "mentions": len(mentions),
        "entities": by_type,
        "rules": rules,
        "review_items": len(resolution.review),
        "redirects": len(resolution.redirects),
        "stale_overrides": len(resolution.stale_overrides),
    }
