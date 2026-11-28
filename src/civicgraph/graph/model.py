"""Graph data model and the pure builder: catalog records + resolved entities -> nodes and relationships.

Every relationship and every fact node carries the provenance of the record that asserts it (``evidence_id``,
``source_url``, ``source_hash``, ``retrieved_at``, ``license``, ``record_locator``) and a ``confidence``: the
weakest entity-resolution link among its endpoints (1.0 for structural facts).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from civicgraph.normalization.names import fold

NODE_LABELS = (
    "Person",
    "Company",
    "PoliticalParty",
    "PublicAgency",
    "Municipality",
    "PublicRole",
    "Contract",
    "Bid",
    "Expense",
    "Campaign",
    "Proposal",
    "SourceDocument",
)
ENTITY_LABEL = {
    "person": "Person",
    "company": "Company",
    "party": "PoliticalParty",
    "agency": "PublicAgency",
    "municipality": "Municipality",
}
EXPENSE_REL = {"empenho": "COMMITTED", "liquidacao": "LIQUIDATED", "pagamento": "PAID"}


@dataclass(frozen=True)
class GNode:
    uid: str
    label: str
    props: dict[str, Any]


@dataclass(frozen=True)
class GRel:
    uid: str
    type: str
    start: str
    end: str
    props: dict[str, Any]


@dataclass
class GraphData:
    nodes: dict[str, GNode] = field(default_factory=dict)
    rels: dict[str, GRel] = field(default_factory=dict)
    dangling: Counter[str] = field(default_factory=Counter)

    def add_node(self, uid: str, label: str, props: dict[str, Any]) -> None:
        existing = self.nodes.get(uid)
        merged = {**(existing.props if existing else {}), **props, "uid": uid}
        self.nodes[uid] = GNode(uid, label, merged)

    def add_rel(self, rel_type: str, start: str, end: str, props: dict[str, Any], key: str = "") -> None:
        if start not in self.nodes or end not in self.nodes:
            self.dangling[rel_type] += 1
            return
        uid = f"{rel_type}|{start}|{end}|{key}"
        self.rels[uid] = GRel(uid, rel_type, start, end, {**props, "uid": uid})

    def summary(self) -> dict[str, Any]:
        return {
            "nodes": dict(sorted(Counter(n.label for n in self.nodes.values()).items())),
            "relationships": dict(sorted(Counter(r.type for r in self.rels.values()).items())),
            "dangling_references": dict(self.dangling),
        }


@dataclass(frozen=True)
class EntityInfo:
    entity_id: str
    entity_type: str
    canonical_name: str
    confidence: float
    attributes: dict[str, Any]


@dataclass(frozen=True)
class CatalogRecord:
    source_id: str
    record_type: str
    external_id: str
    payload: dict[str, Any]
    provenance: dict[str, Any]


def evidence_props(provenance: dict[str, Any]) -> dict[str, Any]:
    source_hash = provenance["source_hash"]
    return {
        "evidence_id": f"{provenance['source_id']}:{source_hash[:12]}:{provenance['record_locator']}",
        "source_id": provenance["source_id"],
        "source_name": provenance["source_name"],
        "source_url": provenance["source_url"],
        "source_hash": source_hash,
        "retrieved_at": provenance["retrieved_at"],
        "published_at": _d(provenance.get("published_at")),
        "license": provenance["license"],
        "record_locator": provenance["record_locator"],
    }


def _d(value: Any) -> date | None:
    return date.fromisoformat(value) if isinstance(value, str) and value else None


def _money(value: Any) -> dict[str, Any]:
    amount = Decimal(str(value))
    return {"amount": float(amount), "amount_cents": int(amount * 100)}


def mention_id(source_id: str, record_type: str, external_id: str, role: str, index: int | None = None) -> str:
    base = f"{source_id}:{record_type}:{external_id}:{role}"
    return base if index is None else f"{base}:{index}"


class GraphBuilder:
    def __init__(self, entities: dict[str, EntityInfo], mentions: dict[str, tuple[str, float]]) -> None:
        self.entities = entities
        self.mentions = mentions  # mention_id -> (entity_id, link confidence)
        self.graph = GraphData()

    # -- helpers ---------------------------------------------------------------------------------

    def _entity(self, mid: str) -> tuple[str, float] | None:
        hit = self.mentions.get(mid)
        if hit is None:
            self.graph.dangling["unresolved_mention"] += 1
        return hit

    def _doc(self, record: CatalogRecord, fact_uid: str) -> None:
        prov = record.provenance
        doc_uid = f"doc:{prov['source_id']}:{prov['source_hash']}"
        self.graph.add_node(
            doc_uid,
            "SourceDocument",
            {
                "name": prov["source_url"].rsplit("/", 1)[-1],
                "source_id": prov["source_id"],
                "source_name": prov["source_name"],
                "source_url": prov["source_url"],
                "source_hash": prov["source_hash"],
                "retrieved_at": prov["retrieved_at"],
                "license": prov["license"],
            },
        )
        self.graph.add_rel(
            "DERIVED_FROM",
            fact_uid,
            doc_uid,
            {"record_locator": prov["record_locator"], "evidence_id": evidence_props(prov)["evidence_id"]},
        )

    def _fact_node(self, record: CatalogRecord, uid: str, label: str, props: dict[str, Any]) -> None:
        self.graph.add_node(uid, label, {**props, **evidence_props(record.provenance), "name_key": fold(props["name"])})
        self._doc(record, uid)

    def _rel(
        self,
        record: CatalogRecord,
        rel_type: str,
        start: str,
        end: str,
        props: dict[str, Any] | None = None,
        confidence: float = 1.0,
        key: str = "",
    ) -> None:
        self.graph.add_rel(
            rel_type,
            start,
            end,
            {**(props or {}), **evidence_props(record.provenance), "confidence": round(confidence, 4)},
            key or record.external_id,
        )

    # -- build -----------------------------------------------------------------------------------

    def build(self, records: Iterable[CatalogRecord]) -> GraphData:
        records = sorted(records, key=lambda r: (_ORDER.get(r.record_type, 99), r.source_id, r.external_id))
        for entity in sorted(self.entities.values(), key=lambda e: e.entity_id):
            label = ENTITY_LABEL[entity.entity_type]
            attrs = entity.attributes
            props: dict[str, Any] = {
                "name": entity.canonical_name,
                "name_key": fold(entity.canonical_name),
                "alias_keys": sorted({fold(a) for a in attrs.get("aliases", [])} | {fold(entity.canonical_name)}),
                "confidence": entity.confidence,
                "sources": attrs.get("sources", []),
                "mention_count": attrs.get("mention_count", 0),
            }
            for key in ("cpf_masked", "cnpj_root", "establishments", "kind", "ibge_code"):
                if attrs.get(key) is not None:
                    props[key] = attrs[key]
            self.graph.add_node(entity.entity_id, label, props)
        for record in records:
            handler = getattr(self, f"_on_{record.record_type}", None)
            if handler is not None:
                handler(record)
        return self.graph

    def _on_municipality(self, r: CatalogRecord) -> None:
        self._doc(r, f"municipality:{r.payload['ibge_code']}")

    def _on_public_agency(self, r: CatalogRecord) -> None:
        uid = f"agency:{r.source_id}:{r.external_id}"
        self._doc(r, uid)
        self._rel(r, "LOCATED_IN", uid, f"municipality:{r.payload['municipality_code']}")
        if r.payload.get("parent_external_id"):
            self._rel(r, "PART_OF", uid, f"agency:{r.source_id}:{r.payload['parent_external_id']}")

    def _on_company(self, r: CatalogRecord) -> None:
        hit = self._entity(mention_id(r.source_id, "company", r.external_id, "registry"))
        if hit:
            self._doc(r, hit[0])

    def _on_partnership(self, r: CatalogRecord) -> None:
        company = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "company_of_partnership"))
        role = "partner" if r.payload.get("partner_person") else "corporate_partner"
        partner = self._entity(mention_id(r.source_id, r.record_type, r.external_id, role))
        if company and partner:
            self._rel(
                r,
                "PARTNER_OF",
                partner[0],
                company[0],
                {"role": r.payload["role"], "since": _d(r.payload.get("since"))},
                confidence=min(company[1], partner[1]),
            )

    def _on_public_servant(self, r: CatalogRecord) -> None:
        p = r.payload
        role_uid = f"role:{r.source_id}:{r.external_id}"
        self._fact_node(
            r,
            role_uid,
            "PublicRole",
            {
                "name": p["role_title"],
                "title": p["role_title"],
                "appointment": p["appointment"],
                "valid_from": _d(p["valid_from"]),
                "valid_to": _d(p.get("valid_to")),
            },
        )
        self._rel(
            r,
            "WORKS_FOR",
            role_uid,
            f"agency:{r.source_id}:{p['agency_external_id']}",
            {"valid_from": _d(p["valid_from"]), "valid_to": _d(p.get("valid_to"))},
        )
        person = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "servant"))
        if person:
            self._rel(
                r,
                "HOLDS_OFFICE",
                person[0],
                role_uid,
                {"valid_from": _d(p["valid_from"]), "valid_to": _d(p.get("valid_to")), "appointment": p["appointment"]},
                confidence=person[1],
            )

    def _on_candidate(self, r: CatalogRecord) -> None:
        p = r.payload
        uid = f"campaign:{r.source_id}:{r.external_id}"
        self._fact_node(
            r,
            uid,
            "Campaign",
            {
                "name": f"{p['ballot_name']} - {p['office']} {p['election_year']}",
                "office": p["office"],
                "party": p["party"],
                "election_year": p["election_year"],
                "elected": p["elected"],
                "term_start": _d(p.get("term_start")),
                "term_end": _d(p.get("term_end")),
            },
        )
        self._rel(r, "LOCATED_IN", uid, f"municipality:{p['municipality_code']}")
        person = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "candidate"))
        if person:
            self._rel(r, "RAN_IN", person[0], uid, {"elected": p["elected"]}, confidence=person[1])

    def _on_donation(self, r: CatalogRecord) -> None:
        p = r.payload
        donor = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "donor"))
        if donor:
            self._rel(
                r,
                "DONATED_TO",
                donor[0],
                f"campaign:{r.source_id}:{p['candidate_external_id']}",
                {
                    "donation_id": r.external_id,
                    "received_at": _d(p["received_at"]),
                    "resource_type": p["resource_type"],
                    **_money(p["amount"]),
                },
                confidence=donor[1],
            )

    def _on_bid(self, r: CatalogRecord) -> None:
        p = r.payload
        uid = f"bid:{r.source_id}:{r.external_id}"
        props = {
            "name": f"{p['modality']} {p['number']}",
            "number": p["number"],
            "modality": p["modality"],
            "object_description": p["object_description"],
            "opened_at": _d(p["opened_at"]),
            "status": p["status"],
        }
        if p.get("estimated_value"):
            props |= {f"estimated_{k}": v for k, v in _money(p["estimated_value"]).items()}
        self._fact_node(r, uid, "Bid", props)
        self._rel(r, "HELD_BY", uid, f"agency:{r.source_id}:{p['agency_external_id']}")
        for index, cnpj in enumerate(p.get("participant_cnpjs") or []):
            company = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "bidder", index))
            if company:
                self._rel(r, "PARTICIPATED_IN", company[0], uid, {"cnpj": cnpj}, confidence=company[1])
                if cnpj == p.get("winner_cnpj"):
                    self._rel(r, "WON_BID", company[0], uid, {"cnpj": cnpj}, confidence=company[1])

    def _on_contract(self, r: CatalogRecord) -> None:
        p = r.payload
        uid = f"contract:{r.source_id}:{r.external_id}"
        agency = f"agency:{r.source_id}:{p['agency_external_id']}"
        validity = {"valid_from": _d(p["valid_from"]), "valid_to": _d(p["valid_to"])}
        self._fact_node(
            r,
            uid,
            "Contract",
            {
                "name": f"Contrato {p['number']}",
                "number": p["number"],
                "object_description": p["object_description"],
                "signed_at": _d(p["signed_at"]),
                **validity,
                **_money(p["value"]),
            },
        )
        self._rel(r, "SIGNED", agency, uid, {"signed_at": _d(p["signed_at"])})
        supplier = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "supplier"))
        if supplier:
            self._rel(r, "AWARDED_TO", uid, supplier[0], {"cnpj": p["supplier_cnpj"]}, confidence=supplier[1])
            self._rel(r, "SUPPLIES", supplier[0], agency, {"contract_uid": uid, **validity}, confidence=supplier[1])
        if p.get("signatory"):
            signer = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "signatory"))
            if signer:
                self._rel(r, "SIGNED", signer[0], uid, {"signed_at": _d(p["signed_at"])}, confidence=signer[1])
        if p.get("bid_external_id"):
            self._rel(r, "RESULT_OF", uid, f"bid:{r.source_id}:{p['bid_external_id']}")
        located = [rel.end for rel in self.graph.rels.values() if rel.type == "LOCATED_IN" and rel.start == agency]
        for municipality in located[:1]:
            self._rel(r, "EXECUTED_IN", uid, municipality)

    def _on_expense(self, r: CatalogRecord) -> None:
        p = r.payload
        uid = f"expense:{r.source_id}:{r.external_id}"
        when = _d(p["occurred_at"])
        money = _money(p["amount"])
        self._fact_node(
            r,
            uid,
            "Expense",
            {
                "name": f"{p['stage']} {r.external_id}",
                "stage": p["stage"],
                "occurred_at": when,
                "description": p["description"],
                **money,
            },
        )
        self._rel(
            r,
            EXPENSE_REL[p["stage"]],
            f"agency:{r.source_id}:{p['agency_external_id']}",
            uid,
            {"occurred_at": when, **money},
        )
        payee = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "payee"))
        if payee:
            self._rel(
                r,
                "TO_COMPANY",
                uid,
                payee[0],
                {"cnpj": p["supplier_cnpj"], "occurred_at": when, **money},
                confidence=payee[1],
            )
        if p.get("contract_external_id"):
            self._rel(r, "UNDER_CONTRACT", uid, f"contract:{r.source_id}:{p['contract_external_id']}")
        if p.get("commitment_external_id"):
            self._rel(r, "SETTLES", uid, f"expense:{r.source_id}:{p['commitment_external_id']}")

    def _on_proposal(self, r: CatalogRecord) -> None:
        p = r.payload
        uid = f"proposal:{r.source_id}:{r.external_id}"
        self._fact_node(
            r,
            uid,
            "Proposal",
            {
                "name": f"{p['kind']} {p['number']}",
                "kind": p["kind"],
                "number": p["number"],
                "title": p["title"],
                "presented_at": _d(p["presented_at"]),
                "status": p["status"],
            },
        )
        for index, _ in enumerate(p["author_names"]):
            author = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "author", index))
            if author:
                self._rel(
                    r,
                    "PROPOSED",
                    author[0],
                    uid,
                    {"presented_at": _d(p["presented_at"])},
                    confidence=author[1],
                    key=f"{r.external_id}:{index}",
                )

    def _on_vote(self, r: CatalogRecord) -> None:
        p = r.payload
        voter = self._entity(mention_id(r.source_id, r.record_type, r.external_id, "voter"))
        if voter:
            self._rel(
                r,
                "VOTED_ON",
                voter[0],
                f"proposal:{r.source_id}:{p['proposal_external_id']}",
                {"value": p["value"], "session_date": _d(p["session_date"])},
                confidence=voter[1],
            )


# Parents before children so references resolve (agencies before contracts, bids before contracts, ...).
_ORDER = {
    t: i
    for i, t in enumerate(
        (
            "municipality",
            "public_agency",
            "company",
            "partnership",
            "public_servant",
            "candidate",
            "donation",
            "bid",
            "contract",
            "expense",
            "proposal",
            "vote",
        )
    )
}
