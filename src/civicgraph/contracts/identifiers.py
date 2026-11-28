"""Canonical identifier types. Parsing messy inputs into these forms is the job of ``normalization``.

- CNPJ: 14 characters, uppercase, no punctuation. Supports the alphanumeric CNPJ introduced by
  IN RFB 2.229/2024 (letters in the 12-character root/branch; check digits stay numeric).
- CPF: only the masked form ``***.123.456-**`` is ever stored. When a source publishes a full CPF,
  normalization keeps an HMAC digest for matching and discards the number (ADR-0003).
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, Field

_CNPJ_RE = re.compile(r"^[0-9A-Z]{12}[0-9]{2}$")
_MASKED_CPF_RE = re.compile(r"^\*\*\*\.\d{3}\.\d{3}-\*\*$")
_CNPJ_W1 = (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
_CNPJ_W2 = (6, *_CNPJ_W1)


def _cnpj_digit(body: str, weights: tuple[int, ...]) -> int:
    total = sum((ord(char) - 48) * weight for char, weight in zip(body, weights, strict=True))
    remainder = total % 11
    return 0 if remainder < 2 else 11 - remainder


def cnpj_check_digits(base12: str) -> str:
    first = _cnpj_digit(base12, _CNPJ_W1)
    second = _cnpj_digit(base12 + str(first), _CNPJ_W2)
    return f"{first}{second}"


def is_valid_cnpj(value: str) -> bool:
    if not _CNPJ_RE.match(value) or value == value[0] * 14:
        return False
    return cnpj_check_digits(value[:12]) == value[12:]


def format_cnpj(value: str) -> str:
    return f"{value[:2]}.{value[2:5]}.{value[5:8]}/{value[8:12]}-{value[12:]}"


def cnpj_root(value: str) -> str:
    """First 8 characters: identifies the company; the rest identifies the branch (filial)."""
    return value[:8]


def _validate_cnpj(value: str) -> str:
    if not is_valid_cnpj(value):
        raise ValueError("invalid CNPJ (expected 14 canonical characters with valid check digits)")
    return value


def _validate_masked_cpf(value: str) -> str:
    if not _MASKED_CPF_RE.match(value):
        raise ValueError("CPF must be stored masked as ***.ddd.ddd-** (full CPFs are never persisted)")
    return value


CNPJ = Annotated[str, AfterValidator(_validate_cnpj)]
MaskedCPF = Annotated[str, AfterValidator(_validate_masked_cpf)]
PersonDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", description="HMAC-SHA256 of a full CPF")]
Money = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=2)]
IbgeCode = Annotated[str, Field(pattern=r"^\d{7}$")]
