"""Extract entity mentions from current source records.

A mention is one place where a source names a person, company, agency, municipality or party. Its id
(``source:type:external_id:role[:n]``) is stable as long as the record keeps its external id, so overrides and
graph edges can refer to it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from civicgraph.contracts.identifiers import cnpj_root

EntityType = Literal["person", "company", "agency", "municipality", "party"]


@dataclass(frozen=True)
class Mention:
    mention_id: str
    entity_type: EntityType
    source_id: str
    record_type: str
    external_id: str
    role: str
    name: str
    cpf_masked: str | None = None
    cpf_digest: str | None = None
    cnpj: str | None = None
    context: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def has_identifier(self) -> bool:
        return bool(self.cpf_masked or self.cpf_digest or self.cnpj)


@dataclass(frozen=True)
class SourceRow:
    """A current record as stored in the catalog (payload without provenance)."""

    source_id: str
    record_type: str
    external_id: str
    payload: dict[str, Any]


def _mid(row: SourceRow, role: str, index: int | None = None) -> str:
    base = f"{row.source_id}:{row.record_type}:{row.external_id}:{role}"
    return base if index is None else f"{base}:{index}"


def _date(value: Any) -> date | None:
    return date.fromisoformat(value) if value else None


def _person(row: SourceRow, role: str, person: dict[str, Any], context: dict[str, Any]) -> Mention:
    return Mention(
        _mid(row, role),
        "person",
        row.source_id,
        row.record_type,
        row.external_id,
        role,
        person["name"],
        cpf_masked=person.get("cpf_masked"),
        cpf_digest=person.get("cpf_digest"),
        context=context,
    )


def _company(row: SourceRow, role: str, cnpj: str, name: str | None, index: int | None = None) -> Mention:
    return Mention(
        _mid(row, role, index),
        "company",
        row.source_id,
        row.record_type,
        row.external_id,
        role,
        name or "",
        cnpj=cnpj,
        context={"cnpj_root": cnpj_root(cnpj)},
    )


def extract_mentions(rows: Iterable[SourceRow]) -> Iterator[Mention]:  # noqa: PLR0912 - one branch per type
    rows = list(rows)
    agency_kind = {(r.source_id, r.external_id): r.payload["kind"] for r in rows if r.record_type == "public_agency"}
    for row in rows:
        p = row.payload
        match row.record_type:
            case "municipality":
                yield Mention(
                    _mid(row, "self"),
                    "municipality",
                    row.source_id,
                    row.record_type,
                    row.external_id,
                    "self",
                    p["name"],
                    context={"ibge_code": p["ibge_code"], "uf": p["uf"]},
                )
            case "public_agency":
                yield Mention(
                    _mid(row, "self"),
                    "agency",
                    row.source_id,
                    row.record_type,
                    row.external_id,
                    "self",
                    p["name"],
                    cnpj=p.get("cnpj"),
                    context={"kind": p["kind"], "municipality_code": p["municipality_code"]},
                )
            case "company":
                yield _company(row, "registry", p["cnpj"], p["legal_name"])
            case "partnership":
                yield _company(row, "company_of_partnership", p["company_cnpj"], None)
                if p.get("partner_person"):
                    yield _person(
                        row,
                        "partner",
                        p["partner_person"],
                        {"company_cnpj": p["company_cnpj"], "since": p.get("since")},
                    )
                if p.get("partner_cnpj"):
                    yield _company(row, "corporate_partner", p["partner_cnpj"], None)
            case "public_servant":
                yield _person(
                    row,
                    "servant",
                    p["person"],
                    {
                        "agency": p["agency_external_id"],
                        "agency_kind": agency_kind.get((row.source_id, p["agency_external_id"])),
                        "role_title": p["role_title"],
                        "valid_from": p["valid_from"],
                        "valid_to": p.get("valid_to"),
                    },
                )
            case "candidate":
                yield _person(
                    row,
                    "candidate",
                    p["person"],
                    {
                        "office": p["office"],
                        "elected": p["elected"],
                        "term_start": p.get("term_start"),
                        "term_end": p.get("term_end"),
                        "municipality_code": p["municipality_code"],
                    },
                )
            case "donation":
                if p.get("donor_person"):
                    yield _person(row, "donor", p["donor_person"], {"received_at": p["received_at"]})
                elif p.get("donor_cnpj"):
                    entity: EntityType = "party" if p["donor_kind"] == "party" else "company"
                    yield Mention(
                        _mid(row, "donor"),
                        entity,
                        row.source_id,
                        row.record_type,
                        row.external_id,
                        "donor",
                        p["donor_name"],
                        cnpj=p["donor_cnpj"],
                        context={"cnpj_root": cnpj_root(p["donor_cnpj"])},
                    )
            case "contract":
                yield _company(row, "supplier", p["supplier_cnpj"], p.get("supplier_name"))
                if p.get("signatory"):
                    yield _person(
                        row, "signatory", p["signatory"], {"agency": p["agency_external_id"], "on": p["signed_at"]}
                    )
            case "expense":
                yield _company(row, "payee", p["supplier_cnpj"], p.get("supplier_name"))
            case "bid":
                names = p.get("participant_names") or {}
                for index, cnpj in enumerate(p.get("participant_cnpjs") or []):
                    yield _company(row, "bidder", cnpj, names.get(cnpj), index)
            case "proposal":
                for index, author in enumerate(p["author_names"]):
                    yield Mention(
                        _mid(row, "author", index),
                        "person",
                        row.source_id,
                        row.record_type,
                        row.external_id,
                        "author",
                        author,
                        context={"on": p["presented_at"], "legislative": True},
                    )
            case "vote":
                yield Mention(
                    _mid(row, "voter"),
                    "person",
                    row.source_id,
                    row.record_type,
                    row.external_id,
                    "voter",
                    p["voter_name"],
                    context={"on": p["session_date"], "legislative": True},
                )
            case _:
                continue


def held_role_on(context: dict[str, Any], day: date, agency: str | None = None, legislative: bool = False) -> bool:
    """Does a servant/candidate mention show this person in office on ``day`` (optionally at an agency)?"""
    if "valid_from" in context:  # servant
        start, end = _date(context["valid_from"]), _date(context.get("valid_to"))
        if start is None or day < start or (end is not None and day > end):
            return False
        if agency is not None and context.get("agency") != agency:
            return False
        return not legislative or context.get("agency_kind") == "legislative"
    if "office" in context and context.get("elected"):  # elected candidate
        start, end = _date(context.get("term_start")), _date(context.get("term_end"))
        if start is None or end is None or not (start <= day <= end):
            return False
        return not legislative or "VEREADOR" in str(context["office"]).upper()
    return False
