"""Prefect wrappers. All logic lives in ``IngestionService``; these add scheduling, retries and run history.

Run locally:   uv run civicgraph flows run --mode incremental
Serve on cron: uv run civicgraph flows serve --cron "0 4 * * *"
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Any

from prefect import flow, task

from civicgraph.config import get_settings
from civicgraph.flows.factory import (
    build_connector,
    build_parser,
    build_raw_store,
    build_sessions,
    enabled_sources,
)
from civicgraph.flows.ingestion import IngestionService, Mode

log = logging.getLogger(__name__)


@task(retries=2, retry_delay_seconds=60, task_run_name="ingest-{source_id}-{mode}")
def ingest_source_task(source_id: str, mode: Mode) -> dict[str, Any]:
    settings = get_settings()
    service = IngestionService(settings, build_sessions(settings), build_raw_store(settings))
    result = service.run(build_connector(source_id, settings), build_parser(source_id, settings), mode)
    log.info("%s: %s (%d records seen)", source_id, result.status, result.stats.records_seen)
    return {"source_id": source_id, "status": result.status, "run_id": result.run_id, **asdict(result.stats)}


@flow(name="civicgraph-ingestion", log_prints=True)
def ingestion_flow(mode: Mode = "incremental", sources: list[str] | None = None) -> list[dict[str, Any]]:
    """Ingest sources sequentially (registry before portal so references resolve in the same run)."""
    selected = sources or enabled_sources(get_settings())
    return [ingest_source_task(source_id, mode) for source_id in selected]
