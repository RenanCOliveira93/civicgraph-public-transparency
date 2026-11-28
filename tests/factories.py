"""Small builders shared by tests."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from typing import Any

from civicgraph.contracts.identifiers import cnpj_check_digits
from civicgraph.contracts.provenance import Provenance


def make_cnpj(base12: str = "912345670001") -> str:
    return base12 + cnpj_check_digits(base12)


def make_provenance(**overrides: Any) -> Provenance:
    data: dict[str, Any] = {
        "source_id": "synthetic_municipal_portal",
        "source_name": "Portal (synthetic)",
        "source_url": "synthetic://nova-aurelia/transparencia/contratos.csv",
        "retrieved_at": datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
        "published_at": date(2026, 1, 10),
        "source_hash": hashlib.sha256(b"payload").hexdigest(),
        "license": "CC0-1.0",
        "record_locator": "contratos.csv#row=2",
    }
    data.update(overrides)
    return Provenance(**data)
