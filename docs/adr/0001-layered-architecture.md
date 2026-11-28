# ADR-0001: Layered architecture with one-way dependencies

- Status: Accepted
- Date: 2026-11-28

## Context
CivicGraph turns heterogeneous official records (procurement, spending, payroll, electoral finance, legislative
activity) into a graph that answers questions with evidence. Three properties matter more than raw capability:

1. **Replayability** – any answer must be traceable back to the exact bytes an official portal published.
2. **Explainability** – entity merges and graph relations must say *why* they exist.
3. **Containment of the LLM** – a language model may phrase an answer; it may not invent facts or relations.

These are easier to guarantee when each concern lives in a layer with a narrow input and output.

## Decision
A single Python package, `civicgraph`, with one sub-package per layer. Data flows left to right; imports only
point to the left (or to `contracts`/`config`, which everyone may use):

```
connectors -> raw -> normalization -> entity_resolution -> graph -> retrieval -> api
                                                                         ^
                                                          evaluation ----+      frontend (static, talks to api)
catalog (PostgreSQL bookkeeping) is used by raw, normalization, entity_resolution and api.
```

| Layer | Owns | Never does |
|-------|------|------------|
| `connectors` | HTTP/file access to one source, pagination, rate limits | parse or interpret records |
| `raw` | content-addressed immutable payloads, `source_hash` | modify payloads |
| `normalization` | parsing into data contracts, cleaning names/documents/dates/money | merge entities |
| `entity_resolution` | rule-based linking with confidence + evidence, manual overrides | write the graph |
| `graph` | Neo4j schema, idempotent loading, whitelisted Cypher templates | accept free-form Cypher |
| `retrieval` | vector search, graph traversal, reranking, guardrails, answer assembly | call connectors |
| `api` | HTTP, authentication, RBAC, audit | contain business rules |
| `evaluation` | gold sets, metrics, CI gate | change production data |

## Alternatives considered
- **Microservices per layer** – independent scaling, but network boundaries, deployment and contract versioning
  cost more than they buy at a one-municipality scale.
- **Notebook-driven ETL + separate app** – fast to start, but provenance and idempotency end up implicit.
- **Framework-centric (LangChain/LlamaIndex graph indexes end-to-end)** – less code, but the framework would own
  entity extraction and graph writes, which conflicts with explainable, rule-based resolution.

## Consequences
- Every layer is unit-testable with fakes for the layer to its left.
- Splitting a layer into its own service later only needs a transport; the boundaries already exist.
- More modules and explicit contracts than a prototype would need.

## Acceptance criteria
- Each layer package exists and documents its responsibility in its `__init__` docstring.
- `tests/unit/test_architecture.py` fails if a layer imports from a layer to its right.
