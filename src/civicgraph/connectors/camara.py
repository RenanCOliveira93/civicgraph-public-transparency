"""Câmara dos Deputados open-data API (opt-in): deputy profiles and CEAP expense reimbursements.

CEAP (Cota para o Exercício da Atividade Parlamentar) links each deputy to the suppliers (CNPJ) of reimbursed
expenses. One cursor = one month. Recent months keep receiving late reimbursements, so incremental runs re-fetch
``LOOKBACK_MONTHS`` before the checkpoint; unchanged payloads are deduplicated by hash in the raw layer.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime

from civicgraph.config import CamaraConnectorSettings
from civicgraph.connectors.base import FetchedPayload
from civicgraph.connectors.http import PoliteClient
from civicgraph.contracts.sources import get_source

LOOKBACK_MONTHS = 2


def _months(years: tuple[int, ...], today: date) -> list[str]:
    return [
        f"{year}-{month:02d}"
        for year in sorted(years)
        for month in range(1, 13)
        if date(year, month, 1) <= today.replace(day=1)
    ]


def _shift(cursor: str, months: int) -> str:
    year, month = map(int, cursor.split("-"))
    index = year * 12 + (month - 1) - months
    return f"{index // 12}-{index % 12 + 1:02d}"


class CamaraDeputadosConnector:
    full_snapshot = False

    def __init__(
        self,
        settings: CamaraConnectorSettings,
        client: PoliteClient,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not settings.deputy_ids or not settings.years:
            raise ValueError("camara_deputados needs deputy_ids and years (keep the scope explicit)")
        self.source = get_source("camara_deputados")
        self.settings = settings
        self.client = client
        self._today = today
        self._now = now

    def list_cursors(self, after: str | None) -> list[str]:
        months = _months(self.settings.years, self._today())
        if after is None:
            return months
        floor = _shift(after, LOOKBACK_MONTHS)
        return [m for m in months if m > floor]

    def _payload(self, cursor: str, name: str, url: str, body: bytes) -> FetchedPayload:
        return FetchedPayload(
            source_id=self.source.source_id,
            cursor=cursor,
            file_name=name,
            source_url=url,
            content=body,
            content_type="application/json",
            retrieved_at=self._now(),
        )

    def fetch(self, cursor: str) -> Iterator[FetchedPayload]:
        year, month = map(int, cursor.split("-"))
        base = self.settings.base_url.rstrip("/")
        for deputy_id in self.settings.deputy_ids:
            profile_url = f"{base}/deputados/{deputy_id}"
            response = self.client.get(profile_url)
            yield self._payload(cursor, f"deputados/{deputy_id}.json", str(response.url), response.content)
            page = 1
            while True:
                params = {
                    "ano": year,
                    "mes": month,
                    "itens": self.settings.page_size,
                    "pagina": page,
                    "ordem": "ASC",
                    "ordenarPor": "dataDocumento",
                }
                response = self.client.get(f"{profile_url}/despesas", params=params)
                body = json.loads(response.content)
                name = f"deputados/{deputy_id}/despesas/{cursor}-p{page:03d}.json"
                yield self._payload(cursor, name, str(response.url), response.content)
                has_next = any(link.get("rel") == "next" for link in body.get("links", []))
                if not has_next or len(body.get("dados", [])) < self.settings.page_size:
                    break
                page += 1
