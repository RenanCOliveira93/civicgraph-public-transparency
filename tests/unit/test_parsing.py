from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from civicgraph.normalization.parsing import (
    ParseError,
    PiiHasher,
    PolicyExclusionError,
    Rejected,
    guarded,
    parse_br_date,
    parse_br_money,
    parse_cnpj,
    parse_masked_cpf,
)
from tests.factories import make_cnpj


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("05/04/2025", date(2025, 4, 5)), ("20250405", date(2025, 4, 5)), ("2025-04-05", date(2025, 4, 5))],
)
def test_dates(raw: str, expected: date) -> None:
    assert parse_br_date(raw) == expected


def test_bad_date() -> None:
    with pytest.raises(ParseError):
        parse_br_date("31/02/2025")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1.234,56", "1234.56"), ("R$ 2.350.000,00", "2350000.00"), ("0,5", "0.50"), (1234.5, "1234.50"), (7, "7.00")],
)
def test_money(raw: str | float, expected: str) -> None:
    assert parse_br_money(raw) == Decimal(expected)


def test_cnpj_formats() -> None:
    cnpj = make_cnpj()
    formatted = f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"
    assert parse_cnpj(formatted) == parse_cnpj(f"  {cnpj} ") == cnpj
    assert parse_cnpj("12.abc.345/01de-35") == "12ABC34501DE35"
    with pytest.raises(ParseError):
        parse_cnpj(cnpj[:-1] + str((int(cnpj[-1]) + 1) % 10))


def test_masked_cpf_styles() -> None:
    assert parse_masked_cpf("***.123.456-**") == "***.123.456-**"
    assert parse_masked_cpf("***123456**") == "***.123.456-**"
    assert parse_masked_cpf("") is None
    assert parse_masked_cpf("-4") is None  # TSE "not disclosed"
    with pytest.raises(PolicyExclusionError):
        parse_masked_cpf("52998224725")  # secret-scan: allow textbook example; full CPF where mask expected


def test_pii_hasher_is_keyed_and_drops_the_number() -> None:
    cpf = "529.982.247-25"  # secret-scan: allow textbook example
    digest_a, masked = PiiHasher(b"key-a").digest_and_mask(cpf)
    digest_b, _ = PiiHasher(b"key-b").digest_and_mask(cpf)
    assert masked == "***.982.247-**"
    assert digest_a != digest_b and len(digest_a) == 64
    assert "52998224725" not in digest_a  # secret-scan: allow


def test_guarded_redacts_and_classifies() -> None:
    def boom() -> object:
        raise ParseError("bad")

    def policy() -> object:
        raise PolicyExclusionError("excluded")

    raw = {"cpf": "529.982.247-25"}  # secret-scan: allow textbook example
    invalid = guarded("x", "f#1", raw, boom)  # type: ignore[arg-type]
    excluded = guarded("x", "f#1", raw, policy)  # type: ignore[arg-type]
    assert isinstance(invalid, Rejected) and invalid.reason_kind == "invalid"
    assert isinstance(excluded, Rejected) and excluded.reason_kind == "policy"
    assert "529.982" not in invalid.excerpt
