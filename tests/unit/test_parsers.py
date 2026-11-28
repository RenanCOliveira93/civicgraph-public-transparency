from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime

from civicgraph.connectors.base import FetchedPayload
from civicgraph.contracts.records import CandidateRecord, ContractRecord, DonationRecord, PartnershipRecord
from civicgraph.contracts.sources import get_source
from civicgraph.normalization.parsers import get_parser
from civicgraph.normalization.parsing import PayloadContext, PiiHasher, Rejected
from civicgraph.raw.store import sha256_hex
from tests.pipeline_helpers import SYNTHETIC

SNAPSHOT = "2026-01-15"


def _parse(source_id: str, file_name: str) -> list[object]:
    content = (SYNTHETIC / source_id / SNAPSHOT / file_name).read_bytes()
    payload = FetchedPayload(
        source_id, SNAPSHOT, file_name, f"synthetic://{file_name}", content, "text/csv",
        datetime(2026, 1, 15, 12, tzinfo=UTC), date(2026, 1, 15),
    )  # fmt: skip
    ctx = PayloadContext(payload, get_source(source_id), sha256_hex(content))
    return list(get_parser(source_id, PiiHasher(b"k")).parse(ctx))


def test_municipal_expenses_quarantine_bad_cnpj_only() -> None:
    items = _parse("synthetic_municipal_portal", "despesas.csv")
    rejected = [i for i in items if isinstance(i, Rejected)]
    assert len(rejected) == 1
    assert rejected[0].reason_kind == "invalid" and "CNPJ" in rejected[0].reason
    assert len(items) > 200


def test_contracts_keep_provenance_and_validity() -> None:
    contracts = [i for i in _parse("synthetic_municipal_portal", "contratos.csv") if isinstance(i, ContractRecord)]
    first = contracts[0]
    assert first.provenance.record_locator == "contratos.csv#row=2"
    assert first.provenance.valid_from == first.valid_from
    assert first.provenance.license == "CC0-1.0"
    assert any(c.supplier_cnpj.endswith(c.supplier_cnpj[-2:]) and "0002" in c.supplier_cnpj[8:12] for c in contracts)


def test_partner_masks_normalized_to_dotted_form() -> None:
    partners = [i for i in _parse("synthetic_company_registry", "socios.csv") if isinstance(i, PartnershipRecord)]
    assert partners and all(p.partner_person and p.partner_person.cpf_masked for p in partners)
    assert {p.partner_person.cpf_masked for p in partners if p.partner_person} >= {"***.481.226-**"}


def test_latin1_electoral_files() -> None:
    items = _parse("synthetic_electoral", "consulta_cand_2024_ZZ.csv")
    types = Counter(type(i).__name__ for i in items)
    assert types["MunicipalityRecord"] == 1 and types["CandidateRecord"] == 21
    mayor = next(i for i in items if isinstance(i, CandidateRecord) and i.office == "PREFEITO" and i.elected)
    assert mayor.term_start == date(2025, 1, 1) and mayor.term_end == date(2028, 12, 31)
    donations = [
        i for i in _parse("synthetic_electoral", "receitas_candidatos_2024_ZZ.csv") if isinstance(i, DonationRecord)
    ]
    assert {d.donor_kind.value for d in donations} == {"person", "party"}


def test_unknown_file_is_rejected_not_ignored() -> None:
    payload = FetchedPayload("synthetic_city_council", SNAPSHOT, "surprise.csv", "x", b"a;b", "text/csv",
                             datetime(2026, 1, 15, tzinfo=UTC))  # fmt: skip
    ctx = PayloadContext(payload, get_source("synthetic_city_council"), sha256_hex(b"a;b"))
    [item] = list(get_parser("synthetic_city_council", PiiHasher(b"k")).parse(ctx))
    assert isinstance(item, Rejected) and item.reason == "no parser for this file"
