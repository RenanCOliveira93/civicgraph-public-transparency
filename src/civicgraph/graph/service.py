"""Builds ``GraphData`` from the catalog: current records of loadable sources + the latest entity resolution."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from civicgraph.catalog.models import Entity, EntityMention, RecordVersion
from civicgraph.config import Settings
from civicgraph.entity_resolution.service import loadable_sources
from civicgraph.graph.memory_store import MemoryGraphStore
from civicgraph.graph.model import CatalogRecord, EntityInfo, GraphBuilder, GraphData
from civicgraph.graph.neo4j_store import Neo4jGraphStore
from civicgraph.graph.queries import GraphStore


class GraphNotReadyError(RuntimeError):
    pass


def build_graph_data(sessions: sessionmaker[Session]) -> GraphData:
    with sessions() as session:
        sources = sorted(loadable_sources(session))
        entities = {
            e.entity_id: EntityInfo(e.entity_id, e.entity_type, e.canonical_name, e.confidence, e.attributes)
            for e in session.scalars(select(Entity))
        }
        if sources and not entities:
            raise GraphNotReadyError("no entity resolution results: run `civicgraph er run` first")
        mentions = {
            m.mention_id: (m.entity_id, m.confidence)
            for m in session.scalars(select(EntityMention).where(EntityMention.source_id.in_(sources)))
        }
        records = [
            CatalogRecord(*row)
            for row in session.execute(
                select(
                    RecordVersion.source_id,
                    RecordVersion.record_type,
                    RecordVersion.external_id,
                    RecordVersion.payload,
                    RecordVersion.provenance,
                ).where(RecordVersion.is_current.is_(True), RecordVersion.source_id.in_(sources))
            )
        ]
    return GraphBuilder(entities, mentions).build(records)


def connect_neo4j(settings: Settings) -> Neo4jGraphStore:
    cfg = settings.graph.neo4j
    return Neo4jGraphStore.connect(cfg.uri, cfg.user, cfg.password.get_secret_value(), cfg.database)


def open_graph_store(settings: Settings, sessions: sessionmaker[Session]) -> GraphStore:
    """The configured read-side store. ``memory`` rebuilds from the catalog; ``neo4j`` reads the last build."""
    if settings.graph.backend == "neo4j":
        return connect_neo4j(settings)
    return MemoryGraphStore(build_graph_data(sessions))


def write_graph(settings: Settings, sessions: sessionmaker[Session]) -> dict[str, object]:
    """Build from the catalog and replace the Neo4j graph (idempotent: same catalog -> same graph)."""
    data = build_graph_data(sessions)
    store = connect_neo4j(settings)
    try:
        return {**store.write(data, settings.graph.write_batch_size), "summary": data.summary()}
    finally:
        store.close()
