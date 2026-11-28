"""Rule-based, explainable entity resolution (ADR-0008).

Pure function of (mentions, overrides, previous assignment, settings) -> clusters with per-mention evidence.
No I/O: the service layer loads mentions from the catalog and persists the result.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from civicgraph.config import EntityResolutionSettings
from civicgraph.contracts.identifiers import cnpj_root
from civicgraph.entity_resolution.mentions import Mention, held_role_on
from civicgraph.normalization.names import company_name_key, display_quality, name_similarity, person_name_key

# Rule name -> confidence. Fixed and documented: a confidence is a property of the rule that fired.
RULES: dict[str, float] = {
    "manual_must_link": 1.00,
    "cnpj_exact": 1.00,
    "identifier_exact": 1.00,  # agencies, municipalities, parties: source keys
    "cnpj_root": 0.99,
    "cpf_digest_exact": 0.99,
    "masked_cpf_and_name_exact": 0.97,
    "masked_cpf_and_name_similar": 0.90,
    "name_with_role_context": 0.88,
    "name_only": 0.60,
    "anchor": 1.00,  # first mention of a cluster
    "unlinked": 1.00,  # name-only mention that matched nobody: its own entity
}


@dataclass(frozen=True)
class Override:
    kind: str  # must_link | cannot_link
    mention_a: str
    mention_b: str
    author: str = ""
    reason: str = ""


@dataclass
class Link:
    mention_id: str
    rule: str
    confidence: float
    matched_mention_id: str | None
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReviewCandidate:
    mention_id: str
    candidate_entity_ids: list[str]
    rule: str
    confidence: float
    reason: str


@dataclass
class ResolvedEntity:
    entity_id: str
    entity_type: str
    canonical_name: str
    confidence: float
    attributes: dict[str, Any]
    mention_ids: list[str]


@dataclass
class Resolution:
    entities: dict[str, ResolvedEntity]
    links: dict[str, Link]  # mention_id -> link
    assignment: dict[str, str]  # mention_id -> entity_id
    review: list[ReviewCandidate]
    redirects: dict[str, str]  # old entity_id -> new entity_id
    stale_overrides: list[Override]


class _Clusters:
    """Union-find with cannot-link constraints on identifiers and explicit pairs."""

    def __init__(self, mentions: dict[str, Mention], cannot: set[frozenset[str]]) -> None:
        self.parent = {m: m for m in mentions}
        self.members: dict[str, set[str]] = {m: {m} for m in mentions}
        self.masks: dict[str, set[str]] = {m: {x.cpf_masked} - {None} for m, x in mentions.items()}  # type: ignore[misc]
        self.digests: dict[str, set[str]] = {m: {x.cpf_digest} - {None} for m, x in mentions.items()}  # type: ignore[misc]
        self.cannot = cannot

    def find(self, item: str) -> str:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def conflict(self, a: str, b: str) -> str | None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return None
        if len(self.masks[ra] | self.masks[rb]) > 1:
            return "different masked CPFs"
        if len(self.digests[ra] | self.digests[rb]) > 1:
            return "different CPF digests"
        for x in self.members[ra]:
            for y in self.members[rb]:
                if frozenset((x, y)) in self.cannot:
                    return f"cannot-link between {x} and {y}"
        return None

    def union(self, a: str, b: str, force: bool = False) -> bool:
        if not force and self.conflict(a, b):
            return False
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.members[ra] |= self.members.pop(rb)
        self.masks[ra] |= self.masks.pop(rb)
        self.digests[ra] |= self.digests.pop(rb)
        return True

    def groups(self) -> list[set[str]]:
        return [set(members) for members in self.members.values()]


def _record(links: dict[str, Link], link: Link) -> None:
    """Attach the link that merged two clusters to whichever endpoint has no explanation yet."""
    if link.mention_id not in links:
        links[link.mention_id] = link
    elif link.matched_mention_id and link.matched_mention_id not in links:
        links[link.matched_mention_id] = Link(
            link.matched_mention_id, link.rule, link.confidence, link.mention_id, link.evidence
        )


def _strong_candidates(
    mentions: list[Mention], keys: dict[str, str], clusters: _Clusters, settings: EntityResolutionSettings
) -> list[Link]:
    """Candidate links from identifiers, blocked by digest and by mask. Mask collisions become cannot-links."""
    by_id = {m.mention_id: m for m in mentions}
    by_digest: dict[str, list[str]] = defaultdict(list)
    by_mask: dict[str, list[str]] = defaultdict(list)
    for m in mentions:
        if m.cpf_digest:
            by_digest[m.cpf_digest].append(m.mention_id)
        if m.cpf_masked:
            by_mask[m.cpf_masked].append(m.mention_id)
    candidates = [
        Link(other, "cpf_digest_exact", RULES["cpf_digest_exact"], ids[0], {"cpf_digest": "match"})
        for ids in by_digest.values()
        for other in ids[1:]
    ]
    for mask, ids in by_mask.items():
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                similarity = name_similarity(keys[a], keys[b])
                evidence = {
                    "masked_cpf": mask,
                    "name_a": by_id[a].name,
                    "name_b": by_id[b].name,
                    "name_similarity": round(similarity, 3),
                }
                if keys[a] == keys[b]:
                    rule = "masked_cpf_and_name_exact"
                elif similarity >= settings.name_similarity_threshold:
                    rule = "masked_cpf_and_name_similar"
                else:  # same six visible digits, different person: a mask collision
                    clusters.cannot.add(frozenset((a, b)))
                    continue
                candidates.append(Link(b, rule, RULES[rule], a, evidence))
    return candidates


def _context_roots(m: Mention, roots: list[str], clusters: _Clusters, by_id: dict[str, Mention]) -> list[str]:
    """Clusters in which some servant/candidate mention places the person in the right office on that date."""
    if not m.context.get("on"):
        return []
    day = date.fromisoformat(m.context["on"])
    agency, legislative = m.context.get("agency"), bool(m.context.get("legislative"))
    return [
        root
        for root in roots
        if any(held_role_on(by_id[x].context, day, agency, legislative) for x in clusters.members[root])
    ]


def _attach_name_only(
    mentions: list[Mention], keys: dict[str, str], clusters: _Clusters, links: dict[str, Link]
) -> list[ReviewCandidate]:
    by_id = {m.mention_id: m for m in mentions}
    roots_by_name: dict[str, set[str]] = defaultdict(set)
    for m in mentions:
        if m.has_identifier:
            roots_by_name[keys[m.mention_id]].add(clusters.find(m.mention_id))
    review: list[ReviewCandidate] = []
    for m in sorted((m for m in mentions if not m.has_identifier), key=lambda m: m.mention_id):
        if m.mention_id in links:  # already placed by a manual override
            continue
        # Roots move as clusters grow; re-resolve them each time.
        named = sorted({clusters.find(r) for r in roots_by_name.get(keys[m.mention_id], set())})
        consistent = _context_roots(m, named, clusters, by_id)
        if len(consistent) == 1:
            anchor = sorted(clusters.members[consistent[0]])[0]
            if clusters.union(m.mention_id, anchor):
                evidence = {"name": m.name, "role_context": m.role, "on": m.context.get("on")}
                rule = "name_with_role_context"
                links[m.mention_id] = Link(m.mention_id, rule, RULES[rule], anchor, evidence)
                continue
        if named:
            reason = (
                "ambiguous: several people share this name"
                if len(named) > 1
                else "name matches but no role/date context confirms it"
            )
            review.append(ReviewCandidate(m.mention_id, named, "name_only", RULES["name_only"], reason))
    return review


def _resolve_people(
    mentions: list[Mention], overrides: list[Override], settings: EntityResolutionSettings
) -> tuple[list[set[str]], dict[str, Link], list[ReviewCandidate], list[Override]]:
    by_id = {m.mention_id: m for m in mentions}
    keys = {m.mention_id: person_name_key(m.name) for m in mentions}
    cannot = {frozenset((o.mention_a, o.mention_b)) for o in overrides if o.kind == "cannot_link"}
    stale = [o for o in overrides if o.mention_a not in by_id or o.mention_b not in by_id]
    clusters = _Clusters(by_id, cannot)
    links: dict[str, Link] = {}

    # 1. Strong evidence (identifiers). 2. Human must-links first, then rules by descending confidence.
    candidates = _strong_candidates(mentions, keys, clusters, settings)
    for o in overrides:
        if o.kind == "must_link" and o not in stale:
            clusters.union(o.mention_a, o.mention_b, force=True)
            evidence = {"author": o.author, "reason": o.reason}
            links[o.mention_b] = Link(o.mention_b, "manual_must_link", 1.0, o.mention_a, evidence)
    for link in sorted(candidates, key=lambda c: (-c.confidence, c.mention_id, c.matched_mention_id or "")):
        other = link.matched_mention_id or ""
        if link.confidence < settings.auto_merge_threshold or clusters.find(link.mention_id) == clusters.find(other):
            continue
        if clusters.union(link.mention_id, other):
            _record(links, link)

    # 3. Name-only mentions: attach by name + role context, otherwise queue for review.
    review = _attach_name_only(mentions, keys, clusters, links)
    return clusters.groups(), links, review, stale


def _resolve_by_key(mentions: list[Mention], key_fn: Any) -> list[set[str]]:
    groups: dict[str, set[str]] = defaultdict(set)
    for m in mentions:
        groups[key_fn(m)].add(m.mention_id)
    return list(groups.values())


def _stable_id(prefix: str, members: Iterable[Mention]) -> str:
    anchors = sorted(
        m.cpf_digest or f"{m.cpf_masked}|{person_name_key(m.name)}" if m.has_identifier else m.mention_id
        for m in members
    )
    return f"{prefix}:{hashlib.sha256(anchors[0].encode()).hexdigest()[:16]}"


def _assign_ids(
    groups: list[tuple[str, set[str], str]], previous: dict[str, str]
) -> tuple[dict[frozenset[str], str], dict[str, str]]:
    """Reuse the previous id with the largest overlap so ids survive re-runs and merges; record redirects."""
    ids: dict[frozenset[str], str] = {}
    claimed: set[str] = set()
    redirects: dict[str, str] = {}
    for entity_type, members, natural_id in sorted(groups, key=lambda g: (-len(g[1]), sorted(g[1])[0])):
        if entity_type != "person":
            ids[frozenset(members)] = natural_id
            continue
        overlap = Counter(previous[m] for m in members if m in previous)
        reuse = next(
            (eid for eid, _ in sorted(overlap.items(), key=lambda kv: (-kv[1], kv[0])) if eid not in claimed), None
        )
        chosen = reuse or natural_id
        if chosen in claimed:  # identical identity strings split by a cannot-link: disambiguate deterministically
            chosen = f"person:{hashlib.sha256((natural_id + '|' + min(members)).encode()).hexdigest()[:16]}"
        claimed.add(chosen)
        ids[frozenset(members)] = chosen
        for old in overlap:
            if old != chosen:
                redirects[old] = chosen
    return ids, redirects


def resolve(
    mentions: list[Mention],
    settings: EntityResolutionSettings,
    overrides: list[Override] | None = None,
    previous: dict[str, str] | None = None,
) -> Resolution:
    overrides = overrides or []
    previous = previous or {}
    by_id = {m.mention_id: m for m in mentions}
    people = [m for m in mentions if m.entity_type == "person"]
    person_groups, links, review, stale = _resolve_people(people, overrides, settings)

    typed_groups: list[tuple[str, set[str], str]] = []
    for group in person_groups:
        typed_groups.append(("person", group, _stable_id("person", (by_id[x] for x in group))))
    for group in _resolve_by_key([m for m in mentions if m.entity_type == "company"], lambda m: cnpj_root(m.cnpj)):
        typed_groups.append(("company", group, f"company:{cnpj_root(by_id[next(iter(group))].cnpj or '')}"))
    for group in _resolve_by_key([m for m in mentions if m.entity_type == "party"], lambda m: cnpj_root(m.cnpj)):
        typed_groups.append(("party", group, f"party:{cnpj_root(by_id[next(iter(group))].cnpj or '')}"))
    for group in _resolve_by_key(
        [m for m in mentions if m.entity_type == "agency"], lambda m: f"{m.source_id}:{m.external_id}"
    ):
        first = by_id[next(iter(group))]
        typed_groups.append(("agency", group, f"agency:{first.source_id}:{first.external_id}"))
    for group in _resolve_by_key(
        [m for m in mentions if m.entity_type == "municipality"], lambda m: m.context["ibge_code"]
    ):
        typed_groups.append(("municipality", group, f"municipality:{by_id[next(iter(group))].context['ibge_code']}"))

    ids, redirects = _assign_ids(typed_groups, previous)
    entities: dict[str, ResolvedEntity] = {}
    assignment: dict[str, str] = {}
    for entity_type, group, _ in typed_groups:
        entity_id = ids[frozenset(group)]
        members = sorted((by_id[x] for x in group), key=lambda m: m.mention_id)
        if entity_type == "company":
            _company_links(members, links, settings)
        elif entity_type != "person":
            for m in members:
                links[m.mention_id] = Link(m.mention_id, "identifier_exact", 1.0, None, {"key": entity_id})
        anchor = next((m for m in members if m.has_identifier), members[0])
        for m in members:
            if m.mention_id not in links:
                rule = "anchor" if m is anchor or entity_type != "person" else "unlinked"
                links[m.mention_id] = Link(m.mention_id, rule, 1.0, None, {})
            assignment[m.mention_id] = entity_id
        entities[entity_id] = ResolvedEntity(
            entity_id=entity_id,
            entity_type=entity_type,
            canonical_name=_canonical_name(entity_type, members),
            confidence=min(links[m.mention_id].confidence for m in members),
            attributes=_attributes(entity_type, members),
            mention_ids=[m.mention_id for m in members],
        )
    return Resolution(entities, links, assignment, review, redirects, stale)


def _company_links(members: list[Mention], links: dict[str, Link], settings: EntityResolutionSettings) -> None:
    registry = [m for m in members if m.role == "registry"]
    headquarters = next((m for m in registry if (m.cnpj or "")[8:12] == "0001"), registry[0] if registry else None)
    reference_name = company_name_key(headquarters.name) if headquarters else None
    for m in members:
        if m is headquarters:
            continue
        exact = headquarters is not None and m.cnpj == headquarters.cnpj
        rule = "cnpj_exact" if exact or headquarters is None else "cnpj_root"
        evidence: dict[str, Any] = {"cnpj": m.cnpj, "cnpj_root": cnpj_root(m.cnpj or "")}
        if reference_name and m.name:
            similarity = name_similarity(reference_name, company_name_key(m.name))
            evidence["name_similarity_to_registry"] = round(similarity, 3)
            if similarity < settings.company_name_warning_threshold:
                evidence["warning"] = "printed name differs from registry name; check the source document"
        links[m.mention_id] = Link(
            m.mention_id, rule, RULES[rule], headquarters.mention_id if headquarters else None, evidence
        )


def _canonical_name(entity_type: str, members: list[Mention]) -> str:
    named = [m for m in members if m.name]
    if not named:
        return ""
    if entity_type == "company":
        registry = [m for m in named if m.role == "registry" and (m.cnpj or "")[8:12] == "0001"]
        if registry:
            return registry[0].name
    counts = Counter(m.name for m in named)
    return max(counts, key=lambda name: (display_quality(name), counts[name], name))


def _attributes(entity_type: str, members: list[Mention]) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "sources": sorted({m.source_id for m in members}),
        "roles": sorted({m.role for m in members}),
        "aliases": sorted({m.name for m in members if m.name}),
    }
    if entity_type == "person":
        masks = sorted({m.cpf_masked for m in members if m.cpf_masked})
        attributes["cpf_masked"] = masks[0] if len(masks) == 1 else None
        attributes["has_cpf_digest"] = any(m.cpf_digest for m in members)
    if entity_type in {"company", "party"}:
        attributes["cnpj_root"] = cnpj_root(next(m.cnpj for m in members if m.cnpj) or "")
        attributes["establishments"] = sorted({m.cnpj for m in members if m.cnpj})
    if entity_type == "municipality":
        attributes["ibge_code"] = members[0].context["ibge_code"]
    if entity_type == "agency":
        attributes["kind"] = members[0].context.get("kind")
    return attributes
