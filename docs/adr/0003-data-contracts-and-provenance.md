# ADR-0003: Pydantic data contracts with mandatory provenance

- Status: Accepted
- Date: 2026-11-28

## Context
Every answer must cite the exact source version behind each fact. Sources differ in encoding, date and money
formats, and identifier styles. Personal data (CPF) must be minimized (LGPD art. 6, III). We need a single
definition of a valid record that ingestion, entity resolution, the graph loader and the evaluation all share.

## Decision
- One Pydantic v2 model per record type (`civicgraph.contracts.records`), all `extra="forbid"` and frozen.
- Every record has `external_id` and a nested `Provenance` (source, URL, retrieved/published dates, validity
  interval, `source_hash`, license, record locator). `Provenance` rejects naive timestamps, inverted intervals and
  publication dates after retrieval.
- Canonical identifier types: `CNPJ` (14 chars, numeric or alphanumeric with valid check digits), `MaskedCPF`
  (only `***.ddd.ddd-**`), `PersonDigest` (HMAC of a full CPF when a source publishes one), `Money`
  (non-negative, two decimals).
- `CONTRACT_VERSION` per type; JSON Schemas are committed in `contracts/schemas/` and a test fails when a model
  changes without regenerating them, or changes shape without a version bump.
- A source registry with license metadata; connectors may only ingest registered sources.

## Alternatives considered
- **Great Expectations / Pandera** – strong for tabular checks and profiling; weaker for nested provenance and
  cross-field invariants, and duplicates the Pydantic models the API already needs. Row-level statistical checks
  are added in the quality layer (step 2) on top of contracts.
- **Avro/Protobuf schemas** – better for cross-language streaming; unnecessary for a Python-only batch pipeline.
- **Store full CPF encrypted** – enables better matching but keeps a sensitive identifier with no purpose that
  masking + HMAC does not already serve.

## Consequences
- Records that fail a contract are quarantined with the error (step 2), never silently coerced.
- Contract changes are visible in code review through the schema diff.
- Masked CPFs collide (six visible digits); entity resolution must combine them with names and context and
  report confidence accordingly (ADR on entity resolution, step 3).

## Acceptance criteria (tests/unit/test_contracts.py)
- Invalid provenance (naive datetime, inverted interval, bad hash) is rejected.
- Every record type requires `provenance` and `external_id`.
- Committed schemas match the models; shape change without version bump fails.
- CNPJ validation supports the alphanumeric format (Receita example `12.ABC.345/01DE-35`).
