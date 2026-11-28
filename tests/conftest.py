from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from civicgraph.config import ENV_PREFIX, get_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test starts from CIVICGRAPH_ENV=test with the repository's config directory."""
    for key in list(os.environ):
        if key.startswith(ENV_PREFIX):
            monkeypatch.delenv(key)
    monkeypatch.setenv(f"{ENV_PREFIX}ENV", "test")
    monkeypatch.setenv(f"{ENV_PREFIX}CONFIG_DIR", str(REPO_ROOT / "config"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
