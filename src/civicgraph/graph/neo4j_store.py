"""Neo4j backend: schema, idempotent build-versioned writes and the whitelisted Cypher templates."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, LiteralString

from neo4j import Driver, GraphDatabase
from neo4j.graph import Node, Path, Relationship
from neo4j.time import Date as NeoDate
from neo4j.time import DateTime as NeoDateTime

from civicgraph.graph.model import NODE_LABELS, GraphData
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

SCHEMA: tuple[LiteralString, ...] = (
    "CREATE CONSTRAINT node_uid IF NOT EXISTS FOR (n:Node) REQUIRE n.uid IS UNIQUE",
    "CREATE INDEX node_name_key IF NOT EXISTS FOR (n:Node) ON (n.name_key)",
    "CREATE INDEX node_build IF NOT EXISTS FOR (n:Node) ON (n.build_id)",
    "CREATE INDEX expense_date IF NOT EXISTS FOR (n:Expense) ON (n.occurred_at)",
    "CREATE INDEX contract_term IF NOT EXISTS FOR (n:Contract) ON (n.valid_from, n.valid_to)",
    "CREATE INDEX bid_opened IF NOT EXISTS FOR (n:Bid) ON (n.opened_at)",
)
PERIOD: LiteralString = "($date_from IS NULL OR {d} >= $date_from) AND ($date_to IS NULL OR {d} <= $date_to)"
PROFILE_KEYS = ("confidence", "mention_count", "cpf_masked", "cnpj_root", "kind", "ibge_code")


def _native(value: Any) -> Any:
    if isinstance(value, NeoDate):
        return value.to_native()
    if isinstance(value, NeoDateTime):
        return value.to_native()
    if isinstance(value, list):
        return [_native(v) for v in value]
    return value


def _props(entity: Node | Relationship) -> dict[str, Any]:
    return {k: _native(v) for k, v in dict(entity).items()}


def _label(node: Node) -> str:
    return next(label for label in sorted(node.labels) if label != "Node")


def _q(template: LiteralString, **fragments: LiteralString) -> LiteralString:
    """Format a query skeleton. Only whitelisted literals (labels, types, integers) are ever passed as fragments."""
    return template.format(**fragments)


class Neo4jGraphStore:
    def __init__(self, driver: Driver, database: str = "neo4j") -> None:
        self.driver = driver
        self.database = database

    @classmethod
    def connect(cls, uri: str, user: str, password: str, database: str = "neo4j") -> Neo4jGraphStore:
        driver = GraphDatabase.driver(uri, auth=(user, password))
        driver.verify_connectivity()
        return cls(driver, database)

    def close(self) -> None:
        self.driver.close()

    def _read(self, query: LiteralString, **params: Any) -> list[dict[str, Any]]:
        records, _, _ = self.driver.execute_query(query, params, database_=self.database, routing_="r")
        return [dict(r) for r in records]

    def _write(self, query: LiteralString, **params: Any) -> None:
        self.driver.execute_query(query, params, database_=self.database)

    # -- schema and writes -----------------------------------------------------------------------

    def apply_schema(self) -> None:
        for statement in SCHEMA:
            self._write(statement)

    def write(self, data: GraphData, batch_size: int = 1000) -> dict[str, Any]:
        """Upsert every node/relationship with a fresh build id, then delete what the build did not touch."""
        build_id = str(uuid.uuid4())
        self.apply_schema()
        by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for node in data.nodes.values():
            by_label[node.label].append({"uid": node.uid, "props": node.props})
        for label, rows in sorted(by_label.items()):
            if label not in NODE_LABELS:
                raise ValueError(f"unexpected label {label}")
            query = _q("UNWIND $rows AS row MERGE (n:Node {{uid: row.uid}}) SET n = row.props, n:{label}, "
                       "n.build_id = $build_id", label=label)  # fmt: skip
            for batch in _batches(rows, batch_size):
                self._write(query, rows=batch, build_id=build_id)
        by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rel in data.rels.values():
            by_type[rel.type].append({"uid": rel.uid, "start": rel.start, "end": rel.end, "props": rel.props})
        for rel_type, rows in sorted(by_type.items()):
            if not rel_type.replace("_", "").isalpha() or not rel_type.isupper():
                raise ValueError(f"unexpected relationship type {rel_type}")
            query = _q("UNWIND $rows AS row MATCH (a:Node {{uid: row.start}}) MATCH (b:Node {{uid: row.end}}) "
                       "MERGE (a)-[r:{t} {{uid: row.uid}}]->(b) SET r = row.props, r.build_id = $build_id",
                       t=rel_type)  # fmt: skip
            for batch in _batches(rows, batch_size):
                self._write(query, rows=batch, build_id=build_id)
        self._write("MATCH ()-[r]->() WHERE r.build_id IS NULL OR r.build_id <> $build_id DELETE r", build_id=build_id)
        self._write("MATCH (n:Node) WHERE n.build_id <> $build_id DETACH DELETE n", build_id=build_id)
        self._write(
            "MERGE (m:GraphMeta {key: 'current'}) SET m.build_id = $build_id, m.built_at = $built_at",
            build_id=build_id, built_at=datetime.now(UTC).isoformat(),
        )  # fmt: skip
        return {"build_id": build_id, **self.counts()}

    def counts(self) -> dict[str, int]:
        nodes = self._read("MATCH (n:Node) RETURN count(n) AS c")[0]["c"]
        rels = self._read("MATCH (:Node)-[r]->(:Node) RETURN count(r) AS c")[0]["c"]
        return {"nodes": nodes, "relationships": rels}

    # -- path conversion -------------------------------------------------------------------------

    @staticmethod
    def _pnode(node: Node) -> PathNode:
        return PathNode(uid=node["uid"], label=_label(node), name=str(node.get("name", "")))

    @staticmethod
    def _pedge(rel: Relationship) -> PathEdge:
        props = _props(rel)
        assert rel.start_node is not None and rel.end_node is not None
        return PathEdge(type=rel.type, start=rel.start_node["uid"], end=rel.end_node["uid"],
                        evidence_id=props.get("evidence_id"), confidence=props.get("confidence"),
                        props=edge_props(props))  # fmt: skip

    def _path(self, path: Path) -> GraphPath:
        return GraphPath(nodes=[self._pnode(n) for n in path.nodes], edges=[self._pedge(r) for r in path.relationships])

    # -- templates -------------------------------------------------------------------------------

    def run(self, template: str, params: dict[str, Any]) -> TemplateResult:
        parsed = validate_params(template, params)
        result: TemplateResult = getattr(self, f"_{template}")(parsed)
        result.params = parsed.model_dump(mode="json")
        return result

    def _entity_lookup(self, p: EntityLookupParams) -> TemplateResult:
        rows = self._read(
            "MATCH (n:Node) WHERE any(l IN labels(n) WHERE l IN $labels) "
            "AND any(k IN coalesce(n.alias_keys, []) WHERE k CONTAINS $q) "
            "WITH n, CASE WHEN n.name_key = $q THEN 0 ELSE 1 END AS exact "
            "ORDER BY exact, coalesce(n.mention_count, 0) DESC, n.uid "
            "RETURN collect(n) AS hits",
            labels=list(p.labels or ENTITY_LABELS), q=fold(p.text),
        )  # fmt: skip
        hits: list[Node] = rows[0]["hits"]
        out = [{"uid": n["uid"], "label": _label(n), "name": n["name"], "confidence": n.get("confidence"),
                "mention_count": n.get("mention_count", 0)} for n in hits[: p.limit]]  # fmt: skip
        return TemplateResult(template="entity_lookup", params={}, rows=out, summary={"matches": len(hits)})

    def _entity_profile(self, p: EntityProfileParams) -> TemplateResult:
        rows = self._read(
            "MATCH (n:Node {uid: $uid}) OPTIONAL MATCH (n)-[r]-() "
            "RETURN n, collect(CASE WHEN startNode(r) = n THEN 'out:' + type(r) ELSE 'in:' + type(r) END) AS dirs",
            uid=p.uid,
        )
        if not rows:
            return TemplateResult(template="entity_profile", params={}, summary={"found": False})
        node: Node = rows[0]["n"]
        counts: dict[str, int] = defaultdict(int)
        for direction in rows[0]["dirs"]:
            counts[direction] += 1
        props = _props(node)
        row = {"uid": props["uid"], "label": _label(node), "name": props.get("name"),
               **{k: props.get(k) for k in PROFILE_KEYS}, "sources": props.get("sources", [])}  # fmt: skip
        return TemplateResult(template="entity_profile", params={}, rows=[row],
                              summary={"found": True, "relationship_counts": dict(sorted(counts.items()))})  # fmt: skip

    def _company_public_money(self, p: CompanyPublicMoneyParams) -> TemplateResult:
        rows = self._read(_q(
            "MATCH pay = (a:PublicAgency)-[pd:PAID]->(e:Expense)-[t:TO_COMPANY]->(c:Node {{uid: $company_uid}}) "
            "WHERE " + PERIOD.format(d="e.occurred_at") + " "
            "WITH a, pay, pd, e ORDER BY pd.amount_cents DESC, e.uid "
            "WITH a, sum(pd.amount_cents) AS total, count(pd) AS n, min(e.occurred_at) AS first, "
            "max(e.occurred_at) AS last, collect(pay)[0..3] AS top "
            "RETURN a.uid AS agency_uid, a.name AS agency_name, total, n, first, last, top "
            "ORDER BY total DESC, agency_uid"),
            company_uid=p.company_uid, date_from=p.date_from, date_to=p.date_to,
        )  # fmt: skip
        out = [{"agency_uid": r["agency_uid"], "agency_name": r["agency_name"], "total_cents": r["total"],
                "payments": r["n"], "first_date": _native(r["first"]), "last_date": _native(r["last"])}
               for r in rows]  # fmt: skip
        paths = [self._path(path) for r in rows for path in r["top"]]
        summary = {"total_cents": sum(r["total_cents"] for r in out), "payments": sum(r["payments"] for r in out)}
        return TemplateResult(template="company_public_money", params={}, rows=out, summary=summary,
                              paths=sorted(paths, key=GraphPath.key))  # fmt: skip

    def _supplier_links_to_donors(self, p: SupplierLinksToDonorsParams) -> TemplateResult:
        rows = self._read(_q(
            "MATCH pay = (:PublicAgency)-[pd:PAID]->(e:Expense)-[:TO_COMPANY]->(c:Node) "
            "WHERE " + PERIOD.format(d="e.occurred_at") + " "
            "WITH c, pay, pd, e ORDER BY pd.amount_cents DESC, e.uid "
            "WITH c, sum(pd.amount_cents) AS paid_cents, collect(pay)[0] AS top_payment "
            "MATCH bidp = (c)-[:PARTICIPATED_IN]->(b:Bid) WHERE " + PERIOD.format(d="b.opened_at") + " "
            "WITH c, paid_cents, top_payment, b, bidp ORDER BY b.uid "
            "WITH c, paid_cents, top_payment, collect(DISTINCT b.uid) AS bids, collect(bidp) AS bid_paths "
            "WHERE size(bids) >= $min_bids "
            "MATCH link = (c)<-[pr:PARTNER_OF]-(person:Person)-[d:DONATED_TO]->(k:Campaign)<-[ran:RAN_IN]-(cand:Node) "
            "RETURN c, paid_cents, size(bids) AS bid_count, top_payment, bid_paths[0..5] AS bid_paths, link, pr, d, "
            "k, cand, person, ran"),
            min_bids=p.min_bids, date_from=p.date_from, date_to=p.date_to,
        )  # fmt: skip
        out, paths = [], []
        for r in rows:
            pr, d, ran = _props(r["pr"]), _props(r["d"]), _props(r["ran"])
            out.append({
                "company_uid": r["c"]["uid"], "company_name": r["c"]["name"], "paid_cents": r["paid_cents"],
                "bid_count": r["bid_count"], "partner_uid": r["person"]["uid"], "partner_name": r["person"]["name"],
                "partner_role": pr.get("role"), "donation_cents": d["amount_cents"], "donation_date": d["received_at"],
                "campaign_uid": r["k"]["uid"], "campaign_name": r["k"]["name"], "candidate_uid": r["cand"]["uid"],
                "candidate_name": r["cand"]["name"], "elected": r["k"].get("elected"),
                "link_confidence": round(min(pr["confidence"], d["confidence"], ran["confidence"]), 4),
            })  # fmt: skip
            paths += [self._path(r["link"]), self._path(r["top_payment"]), *(self._path(b) for b in r["bid_paths"])]
        out.sort(key=lambda x: (x["company_uid"], x["partner_uid"], x["campaign_uid"], str(x["donation_date"])))
        unique = {path.key(): path for path in paths}
        return TemplateResult(template="supplier_links_to_donors", params={}, rows=out,
                              summary={"companies": len({x["company_uid"] for x in out}), "links": len(out)},
                              paths=sorted(unique.values(), key=GraphPath.key))  # fmt: skip

    def _supplier_concentration(self, p: SupplierConcentrationParams) -> TemplateResult:
        rows = self._read(_q(
            "MATCH pay = (a:PublicAgency {{uid: $agency_uid}})-[pd:PAID]->(e:Expense)-[:TO_COMPANY]->(c:Node) "
            "WHERE " + PERIOD.format(d="e.occurred_at") + " "
            "WITH c, pay, pd, e ORDER BY pd.amount_cents DESC, e.uid "
            "WITH c, sum(pd.amount_cents) AS total, count(pd) AS n, collect(pay)[0] AS top "
            "RETURN c.uid AS uid, c.name AS name, total, n, top ORDER BY total DESC, uid"),
            agency_uid=p.agency_uid, date_from=p.date_from, date_to=p.date_to,
        )  # fmt: skip
        grand = sum(r["total"] for r in rows)
        out = [{"company_uid": r["uid"], "company_name": r["name"], "total_cents": r["total"], "payments": r["n"],
                "share": round(r["total"] / grand, 6) if grand else 0.0} for r in rows]  # fmt: skip
        summary = {"total_cents": grand, "suppliers": len(out), "hhi": hhi([r["share"] for r in out]),
                   "top_share": out[0]["share"] if out else 0.0}  # fmt: skip
        paths = [self._path(rows[0]["top"])] if rows else []
        return TemplateResult(template="supplier_concentration", params={}, rows=out, summary=summary, paths=paths)

    def _monthly_spending(self, p: MonthlySpendingParams) -> TemplateResult:
        rows = self._read(_q(
            "MATCH pay = (a:PublicAgency)-[pd:PAID]->(e:Expense)-[:TO_COMPANY]->(:Node) "
            "WHERE ($agency_uid IS NULL OR a.uid = $agency_uid) AND " + PERIOD.format(d="e.occurred_at") + " "
            "WITH substring(toString(e.occurred_at), 0, 7) AS month, pay, pd, e ORDER BY pd.amount_cents DESC, e.uid "
            "WITH month, sum(pd.amount_cents) AS total, count(pd) AS n, collect(pay)[0] AS top "
            "RETURN month, total, n, top ORDER BY month"),
            agency_uid=p.agency_uid, date_from=p.date_from, date_to=p.date_to,
        )  # fmt: skip
        if not rows:
            return TemplateResult(template="monthly_spending", params={}, summary={"months": 0})
        out = [{"month": r["month"], "total_cents": r["total"], "payments": r["n"]} for r in rows]
        mean = sum(r["total_cents"] for r in out) / len(out)
        peak_index = max(range(len(out)), key=lambda i: (out[i]["total_cents"], out[i]["month"]))
        peak = out[peak_index]
        summary = {"months": len(out), "mean_cents": round(mean), "peak_month": peak["month"],
                   "peak_cents": peak["total_cents"], "peak_to_mean": round(peak["total_cents"] / mean, 3)}  # fmt: skip
        return TemplateResult(template="monthly_spending", params={}, rows=out, summary=summary,
                              paths=[self._path(rows[peak_index]["top"])])  # fmt: skip

    def _contracts_active_on(self, p: ContractsActiveOnParams) -> TemplateResult:
        rows = self._read(
            "MATCH (k:Contract) WHERE k.valid_from <= $as_of AND k.valid_to >= $as_of "
            "MATCH (a:PublicAgency)-[s:SIGNED]->(k) WHERE $agency_uid IS NULL OR a.uid = $agency_uid "
            "OPTIONAL MATCH path = (a)-[s]->(k)-[:AWARDED_TO]->(c:Node) "
            "RETURN k, a, c, path ORDER BY k.uid",
            as_of=p.as_of, agency_uid=p.agency_uid,
        )  # fmt: skip
        out, paths = [], []
        for r in rows:
            k = _props(r["k"])
            out.append({"contract_uid": k["uid"], "number": k["number"], "object_description": k["object_description"],
                        "amount_cents": k["amount_cents"], "valid_from": k["valid_from"], "valid_to": k["valid_to"],
                        "agency_uid": r["a"]["uid"], "agency_name": r["a"]["name"],
                        "supplier_uid": r["c"]["uid"] if r["c"] else None,
                        "supplier_name": r["c"]["name"] if r["c"] else None})  # fmt: skip
            if r["path"] is not None:
                paths.append(self._path(r["path"]))
        return TemplateResult(template="contracts_active_on", params={}, rows=out,
                              summary={"contracts": len(out), "total_cents": sum(x["amount_cents"] for x in out)},
                              paths=paths)  # fmt: skip

    def _person_network(self, p: PersonNetworkParams) -> TemplateResult:
        rows = self._read(
            "MATCH (p:Node {uid: $uid})-[r]->(o:Node) "
            "OPTIONAL MATCH office = (p)-[r]->(o)-[:WORKS_FOR]->(ag:Node) WHERE type(r) = 'HOLDS_OFFICE' "
            "OPTIONAL MATCH gift = (p)-[r]->(o)<-[:RAN_IN]-(cand:Node) WHERE type(r) = 'DONATED_TO' "
            "RETURN r, o, office, ag, gift, cand",
            uid=p.person_uid,
        )  # fmt: skip
        out, paths = [], []
        for row in rows:
            rel, other_node = row["r"], row["o"]
            props = _props(rel)
            other, detail, path = other_node, None, None
            day = next((props.get(k) for k in ("valid_from", "received_at", "signed_at", "presented_at",
                                                "session_date", "since") if props.get(k)), None)  # fmt: skip
            if rel.type == "HOLDS_OFFICE":
                detail = other_node.get("title")
                if row["ag"] is not None:
                    other, path = row["ag"], row["office"]
            elif rel.type == "DONATED_TO" and row["cand"] is not None:
                detail, path = row["cand"]["name"], row["gift"]
            elif rel.type == "VOTED_ON":
                detail = props.get("value")
            elif rel.type == "PARTNER_OF":
                detail = props.get("role")
            out.append({"relation": rel.type, "other_uid": other["uid"], "other_label": _label(other),
                        "other_name": other.get("name"), "detail": detail, "date": day,
                        "valid_to": props.get("valid_to"), "amount_cents": props.get("amount_cents"),
                        "confidence": props.get("confidence"), "evidence_id": props.get("evidence_id")})  # fmt: skip
            if path is not None:
                paths.append(self._path(path))
            else:
                start = rel.start_node
                assert start is not None
                paths.append(GraphPath(nodes=[self._pnode(start), self._pnode(other_node)], edges=[self._pedge(rel)]))
        out.sort(key=lambda r: (r["relation"], str(r["date"]), r["other_uid"], r["evidence_id"] or ""))
        return TemplateResult(template="person_network", params={}, rows=out, summary={"relations": len(out)},
                              paths=sorted(paths, key=GraphPath.key))  # fmt: skip

    def _shortest_paths(self, p: ShortestPathsParams) -> TemplateResult:
        if p.source_uid == p.target_uid:
            return TemplateResult(template="shortest_paths", params={}, summary={"hops": None, "paths": 0})
        types = "|".join(TRAVERSABLE)
        rows = self._read(_q(
            "MATCH (s:Node {{uid: $source}}), (t:Node {{uid: $target}}) "
            "MATCH p = allShortestPaths((s)-[:{types}*..{hops}]-(t)) "
            "WITH p, [n IN nodes(p) | n.uid] AS nu, [r IN relationships(p) | r.uid] AS ru ORDER BY nu, ru "
            "RETURN collect(p) AS ps", types=types, hops=str(int(p.max_hops))),
            source=p.source_uid, target=p.target_uid,
        )  # fmt: skip
        found: list[Path] = rows[0]["ps"] if rows else []
        if not found:
            return TemplateResult(template="shortest_paths", params={}, summary={"hops": None, "paths": 0})
        paths = [self._path(path) for path in found[: p.limit]]
        hops = len(found[0].relationships)
        out = [{"rank": i + 1, "hops": hops, "node_uids": [n.uid for n in path.nodes]} for i, path in enumerate(paths)]
        return TemplateResult(template="shortest_paths", params={}, rows=out,
                              summary={"hops": hops, "paths": len(found)}, paths=paths)  # fmt: skip


def _batches(rows: list[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


__all__ = ["Neo4jGraphStore"]
