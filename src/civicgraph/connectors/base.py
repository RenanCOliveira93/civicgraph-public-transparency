"""Connector protocol: list cursors after a checkpoint, fetch the payloads of one cursor. No parsing."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from civicgraph.contracts.provenance import SourceDescriptor


@dataclass(frozen=True)
class FetchedPayload:
    source_id: str
    cursor: str
    file_name: str  # stable logical name inside the cursor, e.g. "contratos.csv" or "deputados/1/despesas-p2.json"
    source_url: str
    content: bytes
    content_type: str
    retrieved_at: datetime
    published_at: date | None = None


class Connector(Protocol):
    source: SourceDescriptor
    # True when each cursor is a complete picture of the source (records missing from it were withdrawn).
    full_snapshot: bool

    def list_cursors(self, after: str | None) -> list[str]:
        """Cursors available, ascending, strictly after ``after`` (all cursors when ``after`` is None)."""
        ...

    def fetch(self, cursor: str) -> Iterator[FetchedPayload]: ...
