# ADR-0009: Temporal property graph, whitelisted query templates, two interchangeable backends

- Status: Accepted
- Date: 2026-11-28

## Context
Questions such as "which suppliers that won more than one bid have a partner who donated to an elected official?"
are multi-hop joins across four sources. The answer layer (steps 5–6) must return the **path** that supports each
statement, with the evidence of every hop, and must never fabricate a relation. Letting a language model write
Cypher would make the query surface unbounded (injection, accidental full scans, writes) and the results
impossible to regression-test.

## Decision

**Graph = projection of the catalog.** The graph is rebuilt from current record versions of sources whose latest
ingestion succeeded plus the latest entity resolution (`graph/service.py`). History stays in the catalog
(`record_versions`); the graph holds the current state with valid-time attributes. It is disposable and
reproducible: same catalog → same nodes, relationships and properties (`test_build_is_deterministic`).

**Model.**

| Kind | Labels | Identity |
|------|--------|----------|
| Entities (from ER) | `Person`, `Company`, `PoliticalParty`, `PublicAgency`, `Municipality` | ER entity id |
| Facts (one per record) | `Contract`, `Bid`, `Expense`, `Campaign`, `Proposal`, `PublicRole` | `<kind>:<source>:<external_id>` |
| Evidence | `SourceDocument` | `doc:<source>:<sha256>` |

Relationships include `HOLDS_OFFICE`/`WORKS_FOR` (person → role → agency, with `valid_from`/`valid_to`),
`PARTNER_OF` (`since`), `RAN_IN`, `DONATED_TO` (`received_at`, amount), `PARTICIPATED_IN`/`WON_BID`, `SIGNED`,
`AWARDED_TO`, `SUPPLIES` (validity), `COMMITTED`/`LIQUIDATED`/`PAID` (agency → expense, `occurred_at`, amount),
`TO_COMPANY`, `UNDER_CONTRACT`, `SETTLES`, `RESULT_OF`, `PROPOSED`, `VOTED_ON`, `LOCATED_IN`, `PART_OF`,
`EXECUTED_IN` and `DERIVED_FROM` (fact → source document).

Every relationship and fact node carries `evidence_id`, `source_id`, `source_url`, `source_hash`, `retrieved_at`,
`license`, `record_locator` and a `confidence` (the weakest ER link among its endpoints; 1.0 for structural facts).
Donations are relationships, not nodes: a donation has no identity beyond donor, campaign, date and amount, and
as an edge it makes donor → campaign a single hop. Expenses are nodes because three stages, contracts and
commitments point at them. CPF digests never enter the graph; persons carry only the masked CPF.

**Query surface.** Nine whitelisted templates (`graph/queries.py`), each with a strict Pydantic parameter model
(`extra="forbid"`, bounded hops/limits, ordered periods): `entity_lookup`, `entity_profile`,
`company_public_money`, `supplier_links_to_donors`, `supplier_concentration`, `monthly_spending`,
`contracts_active_on`, `person_network`, `shortest_paths`. Each returns `rows`, a `summary` and `paths` whose edges
carry their evidence id and confidence. Upper layers can only choose a template and fill parameters. Values always
travel as Cypher parameters; the only text formatted into queries are whitelisted labels, relationship types and a
validated integer (hop limit), which `test_neo4j_writer_batches_and_never_interpolates_values` checks for writes.

**Two backends, one contract.** `MemoryGraphStore` (pure Python, used in CI, unit tests and the offline demo) and
`Neo4jGraphStore` implement the same `GraphStore` protocol. `tests/integration/test_graph_parity.py` runs 25 cases
covering all templates on both and requires identical JSON output, including path order (ties broken by node and
relationship uids). `shortest_paths` only traverses actor-to-actor relationship types (`TRAVERSABLE`), never hubs
such as `LOCATED_IN` or `DERIVED_FROM`.

**Idempotent load.** Neo4j writes use a uniqueness constraint on `:Node(uid)`, batched `UNWIND … MERGE`, and a
fresh `build_id` per load; after the load, nodes and relationships without the current `build_id` are deleted, so a
withdrawn record or a split entity disappears instead of lingering. A `GraphMeta` node records the last build.

## Alternatives considered
- **LLM-generated Cypher (text-to-Cypher)** – flexible, but unbounded and untestable; one hallucinated join is an
  invented relation. Rejected; new questions require a new reviewed template.
- **Only Neo4j, no memory backend** – CI and the quick start would need a running database; the memory store also
  serves as an executable specification of each template.
- **Recursive SQL on PostgreSQL / Apache AGE** – avoids a second database; variable-length path search and path
  return are clumsier and slower to iterate on. Revisit if operating Neo4j becomes the bottleneck.
- **Bitemporal graph (versioned nodes)** – would let the graph answer "what did the portal say in March?"; the
  catalog already holds versions, so the extra graph complexity is not justified yet.
- **Incremental graph updates** – smaller writes; but every ER re-run can renumber clusters, so a full rebuild with
  stale-element deletion is simpler and correct at municipal scale.

## Consequences
- Adding a question type means writing two implementations plus a parity case; deliberate friction.
- The memory backend loads the whole graph in RAM (fine for a municipality, not for the country).
- `entity_lookup` uses `CONTAINS` on folded aliases without a full-text index: linear scan, acceptable at this size.
- The graph lags the catalog until `graph build` runs; the flow will chain it after ER in a later step.

## Acceptance criteria
- No dangling references; every relationship and fact node has complete evidence; no CPF or digest in the graph.
- Planted scenarios: `supplier_links_to_donors(min_bids=2)` returns exactly Horizonte and Pavimentar (Alfa only
  with `min_bids=1`), Pavimentar's link confidence < 1.0 (registry typo); SEMSA concentration > 0.9 for MedSul;
  SEMOB spending peaks in 2025-12; mayor → Horizonte shortest path is 3 hops via the campaign and the partner;
  the mask twin has no `PARTNER_OF`.
- Invalid or unknown templates/parameters are rejected before any query runs.
- Parity: memory and Neo4j outputs are identical for all 25 cases; writing twice leaves the same counts, and a
  smaller build removes stale elements.
