from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text

POSTGRES_URL_ENV = "PYTEST_POSTGRES_URL"


@pytest.fixture
def postgres_url() -> Iterator[str]:
    """A clean PostgreSQL database per test (schema dropped and recreated)."""
    url = os.environ.get(POSTGRES_URL_ENV)
    if not url:
        pytest.skip(f"{POSTGRES_URL_ENV} not set (run `make test-integration`)")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    engine.dispose()
    yield url
