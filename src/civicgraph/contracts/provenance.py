"""Provenance: the evidence envelope attached to every record, fact and relation."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

SHA256_PATTERN = r"^[0-9a-f]{64}$"
SourceHash = Annotated[str, Field(pattern=SHA256_PATTERN, description="sha256 hex digest of the raw payload")]


def _require_tz(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value


AwareDatetime = Annotated[datetime, AfterValidator(_require_tz)]


class StrictModel(BaseModel):
    """Base for every contract: unknown fields are errors, instances are immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class SourceKind(StrEnum):
    PROCUREMENT = "procurement"
    SPENDING = "spending"
    PAYROLL = "payroll"
    COMPANY_REGISTRY = "company_registry"
    ELECTORAL = "electoral"
    LEGISLATIVE = "legislative"


class License(StrictModel):
    license_id: str = Field(pattern=r"^[A-Za-z0-9.+-]+$")
    name: str
    url: str
    attribution_required: bool
    redistribution_allowed: bool


class SourceDescriptor(StrictModel):
    """Catalog entry for one official (or synthetic) source."""

    source_id: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str
    publisher: str
    kind: SourceKind
    base_url: str
    license: License
    update_frequency: str
    synthetic: bool = False
    notes: str = ""


class Provenance(StrictModel):
    """Where a record came from. Every fact and relation in the graph carries one or more of these."""

    source_id: str = Field(pattern=r"^[a-z0-9_]+$")
    source_name: str
    source_url: str = Field(min_length=1)
    retrieved_at: AwareDatetime
    published_at: date | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    source_hash: SourceHash
    license: str
    record_locator: str = Field(
        min_length=1,
        description="Position inside the raw payload, e.g. 'contratos.csv#row=12' or a JSON pointer",
    )

    @model_validator(mode="after")
    def _interval_is_ordered(self) -> Provenance:
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to must not be earlier than valid_from")
        if self.published_at and self.published_at > self.retrieved_at.date():
            raise ValueError("published_at cannot be after retrieved_at")
        return self

    @property
    def evidence_id(self) -> str:
        """Stable citation key: same payload + same locator = same evidence."""
        return f"{self.source_id}:{self.source_hash[:12]}:{self.record_locator}"
