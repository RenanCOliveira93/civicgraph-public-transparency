"""Reads the committed synthetic snapshots as if they were a portal publishing one snapshot per date."""

from __future__ import annotations

import mimetypes
from collections.abc import Iterator
from datetime import UTC, date, datetime, time
from pathlib import Path

from civicgraph.connectors.base import FetchedPayload
from civicgraph.contracts.sources import get_source


class SyntheticSnapshotConnector:
    full_snapshot = True

    def __init__(self, source_id: str, root: Path) -> None:
        self.source = get_source(source_id)
        if not self.source.synthetic:
            raise ValueError(f"{source_id} is not a synthetic source")
        self.root = root / source_id

    def list_cursors(self, after: str | None) -> list[str]:
        if not self.root.is_dir():
            return []
        cursors = sorted(p.name for p in self.root.iterdir() if p.is_dir())
        return [c for c in cursors if after is None or c > after]

    def fetch(self, cursor: str) -> Iterator[FetchedPayload]:
        snapshot = date.fromisoformat(cursor)
        # Deterministic "retrieval" time: the snapshot date at noon UTC (keeps runs reproducible).
        retrieved_at = datetime.combine(snapshot, time(12, 0), tzinfo=UTC)
        for path in sorted((self.root / cursor).iterdir()):
            if not path.is_file():
                continue
            yield FetchedPayload(
                source_id=self.source.source_id,
                cursor=cursor,
                file_name=path.name,
                source_url=f"{self.source.base_url}/{cursor}/{path.name}",
                content=path.read_bytes(),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                retrieved_at=retrieved_at,
                published_at=snapshot,
            )
