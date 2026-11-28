# Known limitations

A running log of what the system does **not** do yet, or does with caveats. Each entry names the step that
introduced it and, when planned, the step expected to address it.

## Foundation (step 0)
- The secret scanner is pattern-based. It catches common key formats, credential URLs, quoted secret
  assignments and check-digit-valid formatted CPFs; it does not detect high-entropy strings in general, unformatted
  11-digit CPFs (too many false positives with other numbers) or secrets in binary files. GitHub secret scanning
  should stay enabled on the remote.
- Configuration has no hot reload; settings are read once per process.

## Data contracts and synthetic data (step 1)
- Synthetic data is cleaner than real portals: no encoding mojibake inside UTF-8 files, no missing columns, no
  partial-month publications, no retroactive restatements of whole files. Real connectors will surface more errors.
- Masked CPFs expose six digits; two different people can share a mask. Entity resolution treats a mask as strong
  but not conclusive evidence.
- Licenses of real sources were checked once (2026-11-28) from publisher pages; the Câmara dos Deputados terms
  cover the portal in general, not the API specifically. Re-check before production.
- Companies cannot donate to campaigns since 2015 (STF, ADI 4650); the `company` donor kind exists only for
  historical data and is not generated.
- Contract versions are enforced by a schema-diff test, not by a schema registry; consumers outside this
  repository are not notified of changes.

## Ingestion (step 2)
- Catalog schema is created with `create_all` plus a version row; there are no migrations yet (Alembic is the
  planned path before any production deployment).
- Backfill is not atomic across cursors; an interrupted backfill leaves the source partially rebuilt until re-run.
- Withdrawal detection only works for full-snapshot sources. For the Câmara connector a reimbursement deleted by the
  publisher stays current in the catalog.
- The raw store is local disk. No replication, no object lock; S3/MinIO is an interface swap, not implemented.
- Referential checks run inside one source only; cross-source coverage is measured in entity resolution.
- The Câmara connector was tested against recorded/mocked responses only in CI; field names follow the public API
  documentation and may change.
- The partner registry has no row id; partnership external ids are derived from company + document + name + role,
  so a renamed partner appears as a new record instead of a new version.
- Rate limiting is per process; two concurrent workers double the request rate.

## Entity resolution (step 3)
- Metrics are measured on synthetic data whose traps we designed (precision 1.0 / recall 1.0 there). They do not
  predict real-data performance; real portals will produce more name-only mentions and lower recall.
- Name-only mentions without role context are never merged; an unknown signatory appearing on ten contracts
  becomes ten single-mention entities until a human links them.
- Role context covers signatories (servant of the signing agency on the date) and council authors/voters
  (councillor in term). Other contexts (e.g. donor ↔ partner by address) are not used, by design (no address data).
- Masks are compared exactly; a source that masks different digits (e.g. first three) would never link.
- Full recomputation each run; concurrent ER runs are not coordinated.
- Company resolution trusts the CNPJ; a wrong CNPJ printed by a portal links a payment to the wrong company. The
  name-mismatch warning makes that visible but does not prevent it.
- The review queue is regenerated on each run; decisions are recorded as overrides via CLI (API in step 7).

## Temporal graph (step 4)
- The graph is the **current** state with valid-time attributes; questions about what a portal published at an
  earlier date must go to the catalog (`record_versions`), not the graph.
- `graph build` is a full rebuild; there is no incremental update and no automatic trigger after ingestion/ER yet.
  Between a new ingestion and the next build, Neo4j serves the previous build (its `GraphMeta.built_at` says when).
- Edge confidence is the weakest entity-resolution link of its endpoints; it does not express uncertainty about the
  source record itself (a wrong value published by the portal is reproduced faithfully).
- Only nine question shapes exist. Anything else is answered as "not supported" rather than improvised.
- `shortest_paths` enumerates all shortest paths in memory (capped at 20 000) and in Neo4j (`allShortestPaths`,
  uncapped but bounded by `max_hops ≤ 6`); dense hubs could make this slow at national scale.
- A shortest path is a documentary connection, not evidence of influence: a donor and a supplier being three hops
  apart says nothing about intent. The answer layer (step 6) must say so.
- Lookup is substring matching on folded names, no full-text index or fuzzy search.
