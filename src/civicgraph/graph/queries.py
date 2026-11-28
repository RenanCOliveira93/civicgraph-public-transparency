"""Whitelisted, parameterized graph queries (ADR-0009). The LLM never writes Cypher; it can only pick a template.

Each template has a Pydantic parameter model and returns a ``TemplateResult`` with tabular ``rows``, a ``summary``
and ``paths`` whose every edge carries its ``evidence_id`` and ``confidence``. Two stores implement every template
(Neo4j and in-memory); ``tests/integration/test_graph_parity.py`` requires identical results.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Relationship types that connect actors meaningfully (used by shortest_paths). Hubs such as LOCATED_IN or
# DERIVED_FROM would create trivial paths through the municipality or a source file.
TRAVERSABLE = (
    "HOLDS_OFFICE",
    "WORKS_FOR",
    "SIGNED",
    "AWARDED_TO",
    "SUPPLIES",
    "PARTICIPATED_IN",
    "WON_BID",
    "RESULT_OF",
    "PAID",
    "TO_COMPANY",
    "UNDER_CONTRACT",
    "PARTNER_OF",
    "RAN_IN",
    "DONATED_TO",
    "PROPOSED",
    "VOTED_ON",
    "HELD_BY",
)
ENTITY_LABELS = ("Person", "Company", "PoliticalParty", "PublicAgency", "Municipality")
EDGE_PROP_KEYS = (
    "valid_from",
    "valid_to",
    "signed_at",
    "occurred_at",
    "received_at",
    "session_date",
    "since",
    "amount",
    "amount_cents",
    "role",
    "value",
    "appointment",
    "elected",
)


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Period(_Params):
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def _ordered(self) -> _Period:
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError("date_to before date_from")
        return self


class EntityLookupParams(_Params):
    text: str = Field(min_length=2, max_length=120)
    labels: tuple[Literal["Person", "Company", "PoliticalParty", "PublicAgency", "Municipality"], ...] = ()
    limit: int = Field(default=10, ge=1, le=50)


class EntityProfileParams(_Params):
    uid: str


class CompanyPublicMoneyParams(_Period):
    company_uid: str


class SupplierLinksToDonorsParams(_Period):
    min_bids: int = Field(default=2, ge=1, le=20)


class SupplierConcentrationParams(_Period):
    agency_uid: str


class MonthlySpendingParams(_Period):
    agency_uid: str | None = None


class ContractsActiveOnParams(_Params):
    as_of: date
    agency_uid: str | None = None


class PersonNetworkParams(_Params):
    person_uid: str


class ShortestPathsParams(_Params):
    source_uid: str
    target_uid: str
    max_hops: int = Field(default=4, ge=1, le=6)
    limit: int = Field(default=5, ge=1, le=10)


TEMPLATES: dict[str, tuple[type[_Params], str]] = {
    "entity_lookup": (EntityLookupParams, "Find people, companies, agencies by (part of) a name."),
    "entity_profile": (EntityProfileParams, "Properties and relationship counts of one entity."),
    "company_public_money": (
        CompanyPublicMoneyParams,
        "Payments (stage 'pagamento') received by a company, per agency.",
    ),
    "supplier_links_to_donors": (
        SupplierLinksToDonorsParams,
        "Companies that received payments, took part in at least N bids, and have a partner who donated to a campaign.",
    ),
    "supplier_concentration": (SupplierConcentrationParams, "Share of an agency's payments per supplier (and HHI)."),
    "monthly_spending": (MonthlySpendingParams, "Payments per month, optionally for one agency; peak vs. mean."),
    "contracts_active_on": (ContractsActiveOnParams, "Contracts whose term covers a date."),
    "person_network": (
        PersonNetworkParams,
        "Offices, partnerships, donations, campaigns, signatures and votes of a person.",
    ),
    "shortest_paths": (ShortestPathsParams, "Shortest documented paths between two entities."),
}


class PathNode(BaseModel):
    uid: str
    label: str
    name: str


class PathEdge(BaseModel):
    type: str
    start: str
    end: str
    evidence_id: str | None = None
    confidence: float | None = None
    props: dict[str, Any] = Field(default_factory=dict)


class GraphPath(BaseModel):
    nodes: list[PathNode]
    edges: list[PathEdge]

    def key(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return tuple(n.uid for n in self.nodes), tuple(f"{e.type}:{e.evidence_id}" for e in self.edges)

    @property
    def evidence_ids(self) -> list[str]:
        return [e.evidence_id for e in self.edges if e.evidence_id]

    @property
    def min_confidence(self) -> float:
        values = [e.confidence for e in self.edges if e.confidence is not None]
        return min(values) if values else 1.0


class TemplateResult(BaseModel):
    template: str
    params: dict[str, Any]
    rows: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    paths: list[GraphPath] = Field(default_factory=list)


def validate_params(template: str, params: dict[str, Any]) -> _Params:
    if template not in TEMPLATES:
        raise KeyError(f"unknown template '{template}'; allowed: {sorted(TEMPLATES)}")
    return TEMPLATES[template][0].model_validate(params)


class GraphStore(Protocol):
    def run(self, template: str, params: dict[str, Any]) -> TemplateResult: ...

    def counts(self) -> dict[str, int]: ...


def edge_props(props: dict[str, Any]) -> dict[str, Any]:
    return {k: props[k] for k in EDGE_PROP_KEYS if props.get(k) is not None}


def hhi(shares: list[float]) -> float:
    """Herfindahl-Hirschman index on shares in [0, 1], scaled to 0-10 000."""
    return round(sum((s * 100) ** 2 for s in shares), 2)
