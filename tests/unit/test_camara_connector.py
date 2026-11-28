from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

from civicgraph.config import CamaraConnectorSettings, HttpSettings
from civicgraph.connectors.camara import CamaraDeputadosConnector
from civicgraph.connectors.http import FetchError, PoliteClient
from civicgraph.contracts.records import ExpenseRecord, PublicServantRecord
from civicgraph.contracts.sources import get_source
from civicgraph.normalization.parsers import CamaraParser
from civicgraph.normalization.parsing import PayloadContext, PiiHasher, Rejected
from civicgraph.raw.store import sha256_hex
from tests.factories import make_cnpj

FULL_CPF = "52998224725"  # secret-scan: allow textbook example; must never reach a record
SUPPLIER = make_cnpj("923456780001")


def _expense(code: int, document: str, value: float = 120.5) -> dict[str, Any]:
    return {"ano": 2025, "mes": 3, "tipoDespesa": "COMBUSTÍVEIS", "codDocumento": code, "dataDocumento": "2025-03-10",
            "cnpjCpfFornecedor": document, "nomeFornecedor": "Posto Exemplo", "valorLiquido": value}  # fmt: skip


class FakeCamara:
    def __init__(self, fail_first_with_429: bool = True) -> None:
        self.calls: list[str] = []
        self.fail_next = fail_first_with_429

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(str(request.url))
        if request.url.path.endswith("/deputados/1001"):
            if self.fail_next:
                self.fail_next = False
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json={"dados": {"id": 1001, "nomeCivil": "Deputada Exemplo", "cpf": FULL_CPF,
                                                       "ultimoStatus": {"data": "2023-02-01"}}})  # fmt: skip
        page = int(request.url.params["pagina"])
        if page == 1:
            body = {"dados": [_expense(1, SUPPLIER), _expense(2, "12345678909")],
                    "links": [{"rel": "next", "href": "x"}]}  # fmt: skip
        else:
            body = {"dados": [_expense(3, SUPPLIER, -10.0)], "links": []}
        return httpx.Response(200, json=body)


def _connector(fake: FakeCamara, sleeps: list[float] | None = None) -> CamaraDeputadosConnector:
    client = PoliteClient(
        HttpSettings(backoff_base_s=0, max_requests_per_s=1000), transport=httpx.MockTransport(fake),
        sleep=(sleeps.append if sleeps is not None else lambda _: None),
    )  # fmt: skip
    settings = CamaraConnectorSettings(enabled=True, deputy_ids=(1001,), years=(2025,), page_size=2)
    return CamaraDeputadosConnector(
        settings, client, today=lambda: date(2025, 4, 20), now=lambda: datetime(2025, 4, 20, tzinfo=UTC)
    )


def test_cursors_are_months_with_lookback() -> None:
    connector = _connector(FakeCamara())
    assert connector.list_cursors(None) == ["2025-01", "2025-02", "2025-03", "2025-04"]
    assert connector.list_cursors("2025-04") == ["2025-03", "2025-04"]  # late reimbursements are re-fetched


def test_fetch_paginates_and_retries_429() -> None:
    fake, sleeps = FakeCamara(), []
    payloads = list(_connector(fake, sleeps).fetch("2025-03"))
    assert [p.file_name for p in payloads] == [
        "deputados/1001.json",
        "deputados/1001/despesas/2025-03-p001.json",
        "deputados/1001/despesas/2025-03-p002.json",
    ]
    assert sum(1 for c in fake.calls if c.endswith("/deputados/1001")) == 2  # 429 then 200
    assert 0.0 in sleeps  # honoured Retry-After: 0


def test_non_retryable_errors_fail_fast() -> None:
    client = PoliteClient(HttpSettings(backoff_base_s=0), transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(FetchError, match="not retryable"):
        client.get("https://example.invalid/x")
    assert client.requests_made == 1


def test_parser_hashes_cpf_and_applies_policies() -> None:
    parser = CamaraParser(PiiHasher(b"test-key"))
    items: list[object] = []
    for payload in _connector(FakeCamara(fail_first_with_429=False)).fetch("2025-03"):
        ctx = PayloadContext(payload, get_source("camara_deputados"), sha256_hex(payload.content))
        items.extend(parser.parse(ctx))
    deputy = next(i for i in items if isinstance(i, PublicServantRecord))
    assert deputy.person.cpf_masked == "***.982.247-**" and deputy.person.cpf_digest
    assert FULL_CPF not in json.dumps([i.model_dump(mode="json") for i in items if hasattr(i, "model_dump")])
    expenses = [i for i in items if isinstance(i, ExpenseRecord)]
    assert [e.external_id for e in expenses] == ["ceap-1001-1"]
    assert expenses[0].requester_external_id == "dep-1001"
    rejected = [i for i in items if isinstance(i, Rejected)]
    assert {r.reason_kind for r in rejected} == {"policy", "invalid"}  # CPF supplier, negative amount
    assert all(FULL_CPF not in r.excerpt for r in rejected)


def test_connector_requires_explicit_scope() -> None:
    with pytest.raises(ValueError, match="deputy_ids"):
        CamaraDeputadosConnector(CamaraConnectorSettings(enabled=True), PoliteClient(HttpSettings()))
