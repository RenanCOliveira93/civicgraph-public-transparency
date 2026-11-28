from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from civicgraph.contracts.identifiers import format_cnpj, is_valid_cnpj
from civicgraph.contracts.records import (
    ALL_RECORD_TYPES,
    BidRecord,
    BidStatus,
    ContractRecord,
    DonationRecord,
    DonorKind,
    PartnershipRecord,
    PersonRef,
)
from civicgraph.contracts.schema_export import render, schema_for
from civicgraph.contracts.sources import SOURCES, get_source
from tests.conftest import REPO_ROOT
from tests.factories import make_cnpj, make_provenance

# --- provenance --------------------------------------------------------------------------------


def test_provenance_requires_timezone() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        make_provenance(retrieved_at=datetime(2026, 1, 15, 12, 0))


def test_provenance_rejects_inverted_validity() -> None:
    with pytest.raises(ValidationError, match="valid_to"):
        make_provenance(valid_from=date(2025, 5, 1), valid_to=date(2025, 4, 1))


def test_provenance_rejects_publication_after_retrieval() -> None:
    with pytest.raises(ValidationError, match="published_at"):
        make_provenance(published_at=date(2026, 2, 1))


@pytest.mark.parametrize("bad", ["abc", "G" * 64, "A" * 64])
def test_provenance_requires_lowercase_sha256(bad: str) -> None:
    with pytest.raises(ValidationError):
        make_provenance(source_hash=bad)


def test_evidence_id_is_stable_and_short() -> None:
    prov = make_provenance()
    assert prov.evidence_id == f"synthetic_municipal_portal:{prov.source_hash[:12]}:contratos.csv#row=2"
    assert make_provenance().evidence_id == prov.evidence_id


def test_contracts_are_immutable_and_strict() -> None:
    prov = make_provenance()
    with pytest.raises(ValidationError):
        prov.license = "other"  # type: ignore[misc]
    with pytest.raises(ValidationError, match="extra"):
        make_provenance(unexpected="x")


# --- identifiers -------------------------------------------------------------------------------


def test_cnpj_validation_numeric_and_alphanumeric() -> None:
    cnpj = make_cnpj()
    assert is_valid_cnpj(cnpj)
    assert not is_valid_cnpj(cnpj[:-1] + str((int(cnpj[-1]) + 1) % 10))
    assert not is_valid_cnpj("00000000000000")
    assert is_valid_cnpj("12ABC34501DE35")  # example published by the Receita Federal for IN RFB 2.229/2024
    assert format_cnpj("12ABC34501DE35") == "12.ABC.345/01DE-35"


def test_person_ref_accepts_only_masked_cpf() -> None:
    assert PersonRef(name="Ana", cpf_masked="***.123.456-**").cpf_masked == "***.123.456-**"
    with pytest.raises(ValidationError, match="masked"):
        PersonRef(name="Ana", cpf_masked="123.456.789-09")  # secret-scan: allow textbook example


# --- record invariants -------------------------------------------------------------------------


def _bid(**overrides: object) -> BidRecord:
    a, b = make_cnpj("912345670001"), make_cnpj("998877660001")
    data: dict[str, object] = {
        "external_id": "LIC-1",
        "provenance": make_provenance(),
        "number": "001/2025",
        "modality": "Pregão Eletrônico",
        "object_description": "x",
        "agency_external_id": "SEMOB",
        "opened_at": date(2025, 1, 1),
        "status": BidStatus.AWARDED,
        "participant_cnpjs": (a, b),
        "winner_cnpj": a,
    }
    data.update(overrides)
    return BidRecord(**data)  # type: ignore[arg-type]


def test_bid_winner_must_participate() -> None:
    assert _bid().natural_key == ("synthetic_municipal_portal", "bid", "LIC-1")
    with pytest.raises(ValidationError, match="participants"):
        _bid(winner_cnpj=make_cnpj("911111110001"))
    with pytest.raises(ValidationError, match="without winner"):
        _bid(winner_cnpj=None)


def test_contract_dates_are_consistent() -> None:
    base = {
        "external_id": "CT-1",
        "provenance": make_provenance(),
        "number": "1",
        "agency_external_id": "SEMOB",
        "supplier_cnpj": make_cnpj(),
        "object_description": "x",
        "value": Decimal("10.00"),
        "signed_at": date(2025, 1, 1),
        "valid_from": date(2025, 1, 2),
        "valid_to": date(2025, 12, 31),
    }
    assert ContractRecord(**base).value == Decimal("10.00")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="valid_to"):
        ContractRecord(**{**base, "valid_to": date(2024, 12, 31)})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ContractRecord(**{**base, "value": Decimal("-1")})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ContractRecord(**{**base, "value": Decimal("1.234")})  # type: ignore[arg-type]


def test_donation_donor_identity_rules() -> None:
    base = {
        "external_id": "R1",
        "provenance": make_provenance(),
        "candidate_external_id": "1",
        "donor_name": "X",
        "amount": Decimal("1.00"),
        "received_at": date(2024, 9, 1),
        "resource_type": "Recursos de pessoas físicas",
    }
    with pytest.raises(ValidationError, match="donor_person"):
        DonationRecord(**base, donor_kind=DonorKind.PERSON)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="donor_person"):
        DonationRecord(
            **base,  # type: ignore[arg-type]
            donor_kind=DonorKind.PARTY,
            donor_person=PersonRef(name="X Y"),
        )


def test_partner_is_person_xor_company() -> None:
    base = {"external_id": "q1", "provenance": make_provenance(), "company_cnpj": make_cnpj(), "role": "Sócio"}
    with pytest.raises(ValidationError, match="either"):
        PartnershipRecord(**base)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="either"):
        PartnershipRecord(**base, partner_person=PersonRef(name="A B"), partner_cnpj=make_cnpj())  # type: ignore[arg-type]


@pytest.mark.parametrize("record_type", ALL_RECORD_TYPES, ids=lambda t: t.RECORD_TYPE)
def test_every_contract_requires_provenance_and_external_id(record_type: type) -> None:
    required = set(record_type.model_json_schema()["required"])
    assert {"provenance", "external_id"} <= required


# --- schema drift ------------------------------------------------------------------------------


@pytest.mark.parametrize("record_type", ALL_RECORD_TYPES, ids=lambda t: t.RECORD_TYPE)
def test_committed_schema_matches_model(record_type: type) -> None:
    path = REPO_ROOT / "contracts" / "schemas" / f"{record_type.RECORD_TYPE}.json"
    assert path.exists(), "run `uv run civicgraph contracts export` and commit the schema"
    committed = json.loads(path.read_text())
    current = schema_for(record_type)
    if render(current) == path.read_text():
        return
    strip = lambda s: {k: v for k, v in s.items() if k != "x-contract-version"}  # noqa: E731
    if strip(committed) != strip(current) and committed["x-contract-version"] == current["x-contract-version"]:
        pytest.fail(f"{record_type.__name__} changed without a CONTRACT_VERSION bump")
    pytest.fail(f"{record_type.__name__} schema is stale: run `uv run civicgraph contracts export`")


# --- source catalog ----------------------------------------------------------------------------


def test_every_source_declares_a_license() -> None:
    for source in SOURCES.values():
        assert source.license.license_id
        assert source.license.url.startswith("https://")
    with pytest.raises(KeyError, match="register"):
        get_source("scraped_blog")
