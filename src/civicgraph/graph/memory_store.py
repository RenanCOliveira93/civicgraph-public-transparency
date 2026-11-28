"""In-memory implementation of the whitelisted templates. Used by CI, the offline demo and as the parity oracle."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

from civicgraph.graph.model import GNode, GraphData, GRel
from civicgraph.graph.queries import (
    ENTITY_LABELS,
    TRAVERSABLE,
    CompanyPublicMoneyParams,
    ContractsActiveOnParams,
    EntityLookupParams,
    EntityProfileParams,
    GraphPath,
    MonthlySpendingParams,
    PathEdge,
    PathNode,
    PersonNetworkParams,
    ShortestPathsParams,
    SupplierConcentrationParams,
    SupplierLinksToDonorsParams,
    TemplateResult,
    edge_props,
    hhi,
    validate_params,
)
from civicgraph.normalization.names import fold

PROFILE_KEYS = ("confidence", "mention_count", "cpf_masked", "cnpj_root", "kind", "ibge_code")
MAX_ENUMERATED_PATHS = 20_000


def in_period(day: date | None, date_from: date | None, date_to: date | None) -> bool:
    if day is None:
        return False
    return (date_from is None or day >= date_from) and (date_to is None or day <= date_to)


class MemoryGraphStore:
    def __init__(self, data: GraphData) -> None:
        self.nodes: dict[str, GNode] = data.nodes
        self.rels: list[GRel] = sorted(data.rels.values(), key=lambda r: r.uid)
        self.out: dict[str, list[GRel]] = defaultdict(list)
        self.inc: dict[str, list[GRel]] = defaultdict(list)
        for rel in self.rels:
            self.out[rel.start].append(rel)
            self.inc[rel.end].append(rel)

    # -- plumbing --------------------------------------------------------------------------------

    def run(self, template: str, params: dict[str, Any]) -> TemplateResult:
        parsed = validate_params(template, params)
        handler: Callable[[Any], TemplateResult] = getattr(self, f"_{template}")
        result = handler(parsed)
        result.params = parsed.model_dump(mode="json")
        return result

    def counts(self) -> dict[str, int]:
        return {"nodes": len(self.nodes), "relationships": len(self.rels)}

    def _pnode(self, uid: str) -> PathNode:
        node = self.nodes[uid]
        return PathNode(uid=uid, label=node.label, name=str(node.props.get("name", "")))

    @staticmethod
    def _pedge(rel: GRel) -> PathEdge:
        return PathEdge(
            type=rel.type,
            start=rel.start,
            end=rel.end,
            evidence_id=rel.props.get("evidence_id"),
            confidence=rel.props.get("confidence"),
            props=edge_props(rel.props),
        )

    def _path(self, uids: list[str], rels: list[GRel]) -> GraphPath:
        return GraphPath(nodes=[self._pnode(u) for u in uids], edges=[self._pedge(r) for r in rels])

    def _out(self, uid: str, rel_type: str) -> list[GRel]:
        return [r for r in self.out.get(uid, []) if r.type == rel_type]

    def _in(self, uid: str, rel_type: str) -> list[GRel]:
        return [r for r in self.inc.get(uid, []) if r.type == rel_type]

    def _payments(self, date_from: date | None, date_to: date | None) -> Iterable[tuple[GRel, GRel]]:
        """(PAID agency->expense, TO_COMPANY expense->company) pairs in the period."""
        for paid in (r for r in self.rels if r.type == "PAID"):
            if not in_period(self.nodes[paid.end].props.get("occurred_at"), date_from, date_to):
                continue
            for to_company in self._out(paid.end, "TO_COMPANY"):
                yield paid, to_company

    def _payment_path(self, paid: GRel, to_company: GRel) -> GraphPath:
        return self._path([paid.start, paid.end, to_company.end], [paid, to_company])

    @staticmethod
    def _largest(pairs: list[tuple[GRel, GRel]]) -> list[tuple[GRel, GRel]]:
        return sorted(pairs, key=lambda pr: (-pr[0].props["amount_cents"], pr[0].end))

    # -- templates -------------------------------------------------------------------------------

    def _entity_lookup(self, p: EntityLookupParams) -> TemplateResult:
        query = fold(p.text)
        labels = set(p.labels or ENTITY_LABELS)
        hits = [
            n
            for n in self.nodes.values()
            if n.label in labels and any(query in key for key in n.props.get("alias_keys", []))
        ]
        hits.sort(key=lambda n: (0 if n.props.get("name_key") == query else 1, -n.props.get("mention_count", 0), n.uid))
        rows = [
            {
                "uid": n.uid,
                "label": n.label,
                "name": n.props["name"],
                "confidence": n.props.get("confidence"),
                "mention_count": n.props.get("mention_count", 0),
            }
            for n in hits[: p.limit]
        ]
        return TemplateResult(template="entity_lookup", params={}, rows=rows, summary={"matches": len(hits)})

    def _entity_profile(self, p: EntityProfileParams) -> TemplateResult:
        node = self.nodes.get(p.uid)
        if node is None:
            return TemplateResult(template="entity_profile", params={}, summary={"found": False})
        counts: dict[str, int] = defaultdict(int)
        for rel in self.out.get(p.uid, []):
            counts[f"out:{rel.type}"] += 1
        for rel in self.inc.get(p.uid, []):
            counts[f"in:{rel.type}"] += 1
        row = {
            "uid": node.uid,
            "label": node.label,
            "name": node.props.get("name"),
            **{k: node.props.get(k) for k in PROFILE_KEYS},
            "sources": node.props.get("sources", []),
        }
        return TemplateResult(
            template="entity_profile",
            params={},
            rows=[row],
            summary={"found": True, "relationship_counts": dict(sorted(counts.items()))},
        )

    def _company_public_money(self, p: CompanyPublicMoneyParams) -> TemplateResult:
        by_agency: dict[str, list[tuple[GRel, GRel]]] = defaultdict(list)
        for paid, to_company in self._payments(p.date_from, p.date_to):
            if to_company.end == p.company_uid:
                by_agency[paid.start].append((paid, to_company))
        rows, paths = [], []
        for agency, pairs in by_agency.items():
            dates = [self.nodes[pr[0].end].props["occurred_at"] for pr in pairs]
            rows.append(
                {
                    "agency_uid": agency,
                    "agency_name": self.nodes[agency].props["name"],
                    "total_cents": sum(pr[0].props["amount_cents"] for pr in pairs),
                    "payments": len(pairs),
                    "first_date": min(dates),
                    "last_date": max(dates),
                }
            )
            paths += [self._payment_path(*pr) for pr in self._largest(pairs)[:3]]
        rows.sort(key=lambda r: (-r["total_cents"], r["agency_uid"]))
        summary = {"total_cents": sum(r["total_cents"] for r in rows), "payments": sum(r["payments"] for r in rows)}
        return TemplateResult(
            template="company_public_money",
            params={},
            rows=rows,
            summary=summary,
            paths=sorted(paths, key=GraphPath.key),
        )

    def _supplier_links_to_donors(self, p: SupplierLinksToDonorsParams) -> TemplateResult:
        payments: dict[str, list[tuple[GRel, GRel]]] = defaultdict(list)
        for paid, to_company in self._payments(p.date_from, p.date_to):
            payments[to_company.end].append((paid, to_company))
        rows, paths = [], []
        for company in sorted(payments):
            bids = sorted(
                {
                    r.end: r
                    for r in self._out(company, "PARTICIPATED_IN")
                    if in_period(self.nodes[r.end].props.get("opened_at"), p.date_from, p.date_to)
                }.items()
            )
            if len(bids) < p.min_bids:
                continue
            company_rows = []
            for partner_rel in self._in(company, "PARTNER_OF"):
                partner = partner_rel.start
                if self.nodes[partner].label != "Person":
                    continue
                for donation in self._out(partner, "DONATED_TO"):
                    for ran in self._in(donation.end, "RAN_IN"):
                        company_rows.append(
                            {
                                "company_uid": company,
                                "company_name": self.nodes[company].props["name"],
                                "paid_cents": sum(pr[0].props["amount_cents"] for pr in payments[company]),
                                "bid_count": len(bids),
                                "partner_uid": partner,
                                "partner_name": self.nodes[partner].props["name"],
                                "partner_role": partner_rel.props.get("role"),
                                "donation_cents": donation.props["amount_cents"],
                                "donation_date": donation.props["received_at"],
                                "campaign_uid": donation.end,
                                "campaign_name": self.nodes[donation.end].props["name"],
                                "candidate_uid": ran.start,
                                "candidate_name": self.nodes[ran.start].props["name"],
                                "elected": self.nodes[donation.end].props.get("elected"),
                                "link_confidence": round(
                                    min(
                                        partner_rel.props["confidence"],
                                        donation.props["confidence"],
                                        ran.props["confidence"],
                                    ),
                                    4,
                                ),
                            }
                        )
                        paths.append(
                            self._path([company, partner, donation.end, ran.start], [partner_rel, donation, ran])
                        )
            if company_rows:
                rows += company_rows
                paths.append(self._payment_path(*self._largest(payments[company])[0]))
                paths += [self._path([company, bid], [rel]) for bid, rel in bids[:5]]
        rows.sort(key=lambda r: (r["company_uid"], r["partner_uid"], r["campaign_uid"], str(r["donation_date"])))
        unique = {path.key(): path for path in paths}
        return TemplateResult(
            template="supplier_links_to_donors",
            params={},
            rows=rows,
            summary={"companies": len({r["company_uid"] for r in rows}), "links": len(rows)},
            paths=sorted(unique.values(), key=GraphPath.key),
        )

    def _supplier_concentration(self, p: SupplierConcentrationParams) -> TemplateResult:
        by_company: dict[str, list[tuple[GRel, GRel]]] = defaultdict(list)
        for paid, to_company in self._payments(p.date_from, p.date_to):
            if paid.start == p.agency_uid:
                by_company[to_company.end].append((paid, to_company))
        grand = sum(pr[0].props["amount_cents"] for pairs in by_company.values() for pr in pairs)
        rows = []
        for company, pairs in by_company.items():
            total = sum(pr[0].props["amount_cents"] for pr in pairs)
            rows.append(
                {
                    "company_uid": company,
                    "company_name": self.nodes[company].props["name"],
                    "total_cents": total,
                    "payments": len(pairs),
                    "share": round(total / grand, 6) if grand else 0.0,
                }
            )
        rows.sort(key=lambda r: (-r["total_cents"], r["company_uid"]))
        summary = {
            "total_cents": grand,
            "suppliers": len(rows),
            "hhi": hhi([r["share"] for r in rows]),
            "top_share": rows[0]["share"] if rows else 0.0,
        }
        paths = [self._payment_path(*self._largest(by_company[rows[0]["company_uid"]])[0])] if rows else []
        return TemplateResult(template="supplier_concentration", params={}, rows=rows, summary=summary, paths=paths)

    def _monthly_spending(self, p: MonthlySpendingParams) -> TemplateResult:
        by_month: dict[str, list[tuple[GRel, GRel]]] = defaultdict(list)
        for paid, to_company in self._payments(p.date_from, p.date_to):
            if p.agency_uid is None or paid.start == p.agency_uid:
                by_month[self.nodes[paid.end].props["occurred_at"].strftime("%Y-%m")].append((paid, to_company))
        rows = [
            {"month": m, "total_cents": sum(pr[0].props["amount_cents"] for pr in pairs), "payments": len(pairs)}
            for m, pairs in sorted(by_month.items())
        ]
        if not rows:
            return TemplateResult(template="monthly_spending", params={}, summary={"months": 0})
        mean = sum(r["total_cents"] for r in rows) / len(rows)
        peak = max(rows, key=lambda r: (r["total_cents"], r["month"]))
        summary = {
            "months": len(rows),
            "mean_cents": round(mean),
            "peak_month": peak["month"],
            "peak_cents": peak["total_cents"],
            "peak_to_mean": round(peak["total_cents"] / mean, 3),
        }
        paths = [self._payment_path(*self._largest(by_month[peak["month"]])[0])]
        return TemplateResult(template="monthly_spending", params={}, rows=rows, summary=summary, paths=paths)

    def _contracts_active_on(self, p: ContractsActiveOnParams) -> TemplateResult:
        rows, paths = [], []
        for node in sorted((n for n in self.nodes.values() if n.label == "Contract"), key=lambda n: n.uid):
            start, end = node.props.get("valid_from"), node.props.get("valid_to")
            if not (start and end and start <= p.as_of <= end):
                continue
            signed = [r for r in self._in(node.uid, "SIGNED") if self.nodes[r.start].label == "PublicAgency"]
            awarded = self._out(node.uid, "AWARDED_TO")
            if not signed or (p.agency_uid and signed[0].start != p.agency_uid):
                continue
            supplier = awarded[0].end if awarded else None
            rows.append(
                {
                    "contract_uid": node.uid,
                    "number": node.props["number"],
                    "object_description": node.props["object_description"],
                    "amount_cents": node.props["amount_cents"],
                    "valid_from": start,
                    "valid_to": end,
                    "agency_uid": signed[0].start,
                    "agency_name": self.nodes[signed[0].start].props["name"],
                    "supplier_uid": supplier,
                    "supplier_name": self.nodes[supplier].props["name"] if supplier else None,
                }
            )
            if awarded:
                paths.append(self._path([signed[0].start, node.uid, awarded[0].end], [signed[0], awarded[0]]))
        return TemplateResult(
            template="contracts_active_on",
            params={},
            rows=rows,
            summary={"contracts": len(rows), "total_cents": sum(r["amount_cents"] for r in rows)},
            paths=paths,
        )

    def _person_network(self, p: PersonNetworkParams) -> TemplateResult:
        rows, paths = [], []
        for rel in self.out.get(p.person_uid, []):
            other, path_uids, path_rels, detail = rel.end, [p.person_uid, rel.end], [rel], None
            day = next(
                (
                    rel.props.get(k)
                    for k in ("valid_from", "received_at", "signed_at", "presented_at", "session_date", "since")
                    if rel.props.get(k)
                ),
                None,
            )
            if rel.type == "HOLDS_OFFICE":
                works = self._out(rel.end, "WORKS_FOR")
                detail = self.nodes[rel.end].props.get("title")
                if works:
                    other = works[0].end
                    path_uids, path_rels = [p.person_uid, rel.end, other], [rel, works[0]]
            elif rel.type == "DONATED_TO":
                ran = self._in(rel.end, "RAN_IN")
                if ran:
                    detail = self.nodes[ran[0].start].props["name"]
                    path_uids, path_rels = [p.person_uid, rel.end, ran[0].start], [rel, ran[0]]
            elif rel.type == "VOTED_ON":
                detail = rel.props.get("value")
            elif rel.type == "PARTNER_OF":
                detail = rel.props.get("role")
            rows.append(
                {
                    "relation": rel.type,
                    "other_uid": other,
                    "other_label": self.nodes[other].label,
                    "other_name": self.nodes[other].props.get("name"),
                    "detail": detail,
                    "date": day,
                    "valid_to": rel.props.get("valid_to"),
                    "amount_cents": rel.props.get("amount_cents"),
                    "confidence": rel.props.get("confidence"),
                    "evidence_id": rel.props.get("evidence_id"),
                }
            )
            paths.append(self._path(path_uids, path_rels))
        rows.sort(key=lambda r: (r["relation"], str(r["date"]), r["other_uid"], r["evidence_id"] or ""))
        return TemplateResult(
            template="person_network",
            params={},
            rows=rows,
            summary={"relations": len(rows)},
            paths=sorted(paths, key=GraphPath.key),
        )

    def _shortest_paths(self, p: ShortestPathsParams) -> TemplateResult:
        if p.source_uid not in self.nodes or p.target_uid not in self.nodes or p.source_uid == p.target_uid:
            return TemplateResult(template="shortest_paths", params={}, summary={"hops": None, "paths": 0})
        allowed = set(TRAVERSABLE)
        adjacency: dict[str, list[tuple[str, GRel]]] = defaultdict(list)
        for rel in self.rels:
            if rel.type in allowed:
                adjacency[rel.start].append((rel.end, rel))
                adjacency[rel.end].append((rel.start, rel))
        # BFS layers from the source.
        dist = {p.source_uid: 0}
        frontier = [p.source_uid]
        while frontier and p.target_uid not in dist and dist[frontier[0]] < p.max_hops:
            nxt = []
            for uid in frontier:
                for neighbour, _ in adjacency[uid]:
                    if neighbour not in dist:
                        dist[neighbour] = dist[uid] + 1
                        nxt.append(neighbour)
            frontier = nxt
        if p.target_uid not in dist:
            return TemplateResult(template="shortest_paths", params={}, summary={"hops": None, "paths": 0})
        hops = dist[p.target_uid]
        found: list[tuple[list[str], list[GRel]]] = []

        def walk(uid: str, nodes: list[str], rels: list[GRel]) -> None:
            if len(found) >= MAX_ENUMERATED_PATHS:
                return
            if uid == p.source_uid:
                found.append((nodes[::-1], rels[::-1]))
                return
            for neighbour, rel in adjacency[uid]:
                if dist.get(neighbour) == dist[uid] - 1:
                    walk(neighbour, [*nodes, neighbour], [*rels, rel])

        walk(p.target_uid, [p.target_uid], [])
        found.sort(key=lambda pr: (pr[0], [r.uid for r in pr[1]]))
        paths = [self._path(nodes, rels) for nodes, rels in found[: p.limit]]
        rows = [{"rank": i + 1, "hops": hops, "node_uids": [n.uid for n in path.nodes]} for i, path in enumerate(paths)]
        return TemplateResult(
            template="shortest_paths", params={}, rows=rows, summary={"hops": hops, "paths": len(found)}, paths=paths
        )
