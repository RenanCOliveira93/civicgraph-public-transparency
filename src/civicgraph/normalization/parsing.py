"""Field-level parsers for Brazilian public-data formats, and the parse-outcome types."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from civicgraph.connectors.base import FetchedPayload
from civicgraph.contracts.identifiers import is_valid_cnpj
from civicgraph.contracts.provenance import Provenance, SourceDescriptor
from civicgraph.contracts.records import SourceRecord
from civicgraph.observability.logging import redact

_SPACES = re.compile(r"\s+")
_MASK_DOTTED = re.compile(r"^\*{3}\.(\d{3})\.(\d{3})-\*{2}$")
_MASK_PLAIN = re.compile(r"^\*{3}(\d{6})\*{2}$")


class ParseError(ValueError):
    pass


class PolicyExclusionError(ValueError):
    """A valid row we deliberately do not ingest (e.g. data minimization)."""


def clean_text(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()


def optional_text(value: str | None) -> str | None:
    cleaned = clean_text(value)
    return cleaned or None


def parse_br_date(value: str) -> date:
    """``dd/mm/aaaa`` (portals), ``aaaammdd`` (Receita) or ISO ``aaaa-mm-dd`` (APIs)."""
    raw = clean_text(value)
    for fmt in ("%d/%m/%Y", "%Y%m%d", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ParseError(f"unrecognized date {raw!r}")


def optional_date(value: str | None) -> date | None:
    cleaned = clean_text(value)
    return parse_br_date(cleaned) if cleaned else None


def parse_br_money(value: str | float | int) -> Decimal:
    """``1.234,56`` (portals) or ``1234.56`` / numbers (APIs) -> Decimal with two places."""
    if isinstance(value, int | float):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    raw = clean_text(value).replace("R$", "").strip()
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        return Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ParseError(f"unrecognized amount {value!r}") from exc


def canonical_document(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z*]", "", value).upper()


def parse_cnpj(value: str) -> str:
    cnpj = canonical_document(value)
    if not is_valid_cnpj(cnpj):
        raise ParseError(f"invalid CNPJ {value!r}")
    return cnpj


def parse_masked_cpf(value: str | None) -> str | None:
    """Accepts ``***.123.456-**`` and ``***123456**``; returns the dotted form or None when absent."""
    raw = clean_text(value)
    if not raw or raw in {"-1", "-4", "#NULO#", "NAO DIVULGAVEL"}:
        return None
    for pattern in (_MASK_DOTTED, _MASK_PLAIN):
        match = pattern.match(raw)
        if match:
            digits = "".join(match.groups())
            return f"***.{digits[:3]}.{digits[3:]}-**"
    if re.fullmatch(r"\d{11}", canonical_document(raw)):
        raise PolicyExclusionError("full CPF where a mask was expected; row not ingested")
    raise ParseError("unrecognized CPF mask")


class PiiHasher:
    """HMAC-SHA256 of full CPFs: lets resolution match people without keeping the number (ADR-0003)."""

    def __init__(self, key: bytes) -> None:
        self._key = key

    def digest_and_mask(self, cpf: str) -> tuple[str, str]:
        digits = re.sub(r"\D", "", cpf)
        if len(digits) != 11:
            raise ParseError("CPF must have 11 digits")
        digest = hmac.new(self._key, digits.encode(), hashlib.sha256).hexdigest()
        return digest, f"***.{digits[3:6]}.{digits[6:9]}-**"


def read_csv(content: bytes, encoding: str = "utf-8") -> Iterator[tuple[int, dict[str, str]]]:
    """Yields (line number, row). Line numbers start at 2 (line 1 is the header)."""
    text = content.decode(encoding)
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    for index, row in enumerate(reader, start=2):
        yield index, {k: v for k, v in row.items() if k is not None}


# --------------------------------------------------------------------------------------------------
# Outcomes
# --------------------------------------------------------------------------------------------------

ReasonKind = Literal["invalid", "policy", "conflict"]


@dataclass(frozen=True)
class Rejected:
    record_type: str
    locator: str
    reason_kind: ReasonKind
    reason: str
    excerpt: str


ParseItem = SourceRecord | Rejected


@dataclass(frozen=True)
class PayloadContext:
    """A stored payload plus what a parser needs to build provenance."""

    payload: FetchedPayload
    source: SourceDescriptor
    source_hash: str

    def provenance(self, locator: str, valid_from: date | None = None, valid_to: date | None = None) -> Provenance:
        return Provenance(
            source_id=self.source.source_id,
            source_name=self.source.name,
            source_url=self.payload.source_url,
            retrieved_at=self.payload.retrieved_at,
            published_at=self.payload.published_at,
            valid_from=valid_from,
            valid_to=valid_to,
            source_hash=self.source_hash,
            license=self.source.license.license_id,
            record_locator=locator,
        )


class Parser(Protocol):
    version: str

    def parse(self, ctx: PayloadContext) -> Iterator[ParseItem]: ...


def _summarize(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [f"{'.'.join(map(str, e['loc'])) or 'record'}: {e['msg']}" for e in exc.errors(include_input=False)]
        return "; ".join(parts)
    return str(exc)


def guarded(record_type: str, locator: str, raw: Any, build: Callable[[], SourceRecord]) -> ParseItem:
    """Run a record builder; turn any contract/format failure into a redacted ``Rejected``."""
    try:
        return build()
    except PolicyExclusionError as exc:
        return Rejected(record_type, locator, "policy", str(exc), redact(str(raw))[:500])
    except (ValidationError, ValueError, KeyError, TypeError) as exc:
        return Rejected(record_type, locator, "invalid", redact(_summarize(exc)), redact(str(raw))[:500])
