from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from tests.pipeline_helpers import Pipeline, make_settings
from tests.unit.test_ingestion import run_portal_scenario

pytestmark = pytest.mark.integration


def test_portal_scenario_on_postgres(tmp_path: Path, postgres_url: str) -> None:
    pipeline = Pipeline(make_settings(tmp_path, database_url=postgres_url))
    run_portal_scenario(pipeline)
    with pipeline.sessions() as session:
        column_type = session.execute(
            text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = 'records' AND column_name = 'payload'"
            )
        ).scalar()
    assert column_type == "jsonb"
