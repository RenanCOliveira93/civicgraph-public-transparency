from __future__ import annotations

from pathlib import Path

import pytest

from civicgraph.config import get_settings
from tests.pipeline_helpers import make_settings, publish_snapshot

prefect_flows = pytest.importorskip("civicgraph.flows.prefect_flows")


def test_task_wraps_the_ingestion_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(tmp_path)
    publish_snapshot(settings, "synthetic_city_council", "2026-01-15")
    monkeypatch.setattr(prefect_flows, "get_settings", lambda: settings)
    result = prefect_flows.ingest_source_task.fn("synthetic_city_council", "incremental")
    assert result["status"] == "succeeded" and result["records_new"] > 0
    assert get_settings is not None
