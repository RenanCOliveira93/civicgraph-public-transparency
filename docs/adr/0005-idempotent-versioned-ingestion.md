# ADR-0005: Content-addressed raw store and versioned, idempotent ingestion

- Status: Accepted
- Date: 2026-11-28

## Context
Portals republish whole files, correct past values (contract amendments), silently drop rows and change parsers'
assumptions over time. We need to (a) re-run ingestion any number of times without duplicating anything,
(b) keep the history of what each source said and when, (c) rebuild everything after a parser fix without
re-downloading, and (d) resume after a crash.

## Decision
- **Raw layer**: payload bytes stored at `raw/<source>/<sha256[:2]>/<sha256>`, written atomically and read-only;
  reads verify the hash. `raw_objects` (identity `(source_id, source_hash)`) holds content metadata;
  `payload_observations` records *where and when* bytes were seen (cursor, file, URL, retrieved_at), because the same
  bytes can appear in several snapshots.
- **Records**: natural key `(source_id, record_type, external_id)`; `record_hash` = sha256 of the canonical JSON of
  the record **without provenance**.
  - same hash as the current version → no write (only `last_seen_run_id`);
  - different hash → close the current version (`observed_to`) and insert `version + 1`;
  - full-snapshot sources: current records of a type present in the cursor but missing from it are marked
    `withdrawn`;
  - the same key twice in one cursor: identical → counted as duplicate; different → quarantined as `conflict`.
- **Cursors and checkpoints**: connectors expose ordered cursors (snapshot date, month). Each cursor is applied in
  one transaction and then checkpointed.
- **Modes**: `incremental` applies cursors after the checkpoint (the Câmara connector re-reads a 2-month lookback for
  late reimbursements). `backfill` deletes the source's record versions and replays every observed payload from the
  raw store in cursor order, then fetches cursors the store does not have. Raw bytes are the source of truth.
- **Runs**: every execution is an `ingestion_runs` row with status `succeeded | blocked | failed`, stats and error.

## Alternatives considered
- **Upsert in place** – simplest, but loses "the value changed on date X", which matters for audits.
- **Lakehouse table formats (Delta/Iceberg) with time travel** – the right tool at large scale; heavy for one
  municipality and a laptop demo. The record-version table gives the same answers for our volumes.
- **Hash per row instead of per payload in the raw layer** – finer-grained, but the raw layer must stay a byte-exact
  copy of what was published so citations can point to it.
- **S3/MinIO now** – the `RawStore` protocol has the same put/get shape; the local backend keeps the demo
  service-free. Swapping is a backend change only.

## Consequences
- History is append-only; storage grows with each changed version (small: JSON per record).
- Backfill is safe at any time but not atomic across cursors: a crash mid-backfill leaves the source partially
  rebuilt until the next run (recorded as `failed`).
- System time (`observed_from/to`) is separate from business time (`valid_from/to` in provenance).

## Acceptance criteria (tests/unit/test_ingestion.py; same scenario on PostgreSQL in tests/integration)
- Re-running with no new cursor creates nothing.
- Snapshot 2 creates version 2 of `CT-2025-002` and withdraws `OB999998`; three unchanged files dedupe by hash.
- The duplicate row is counted once; the bad-CNPJ row is quarantined.
- Backfill replays 10 payloads from the raw store and reproduces the incremental state exactly.
- A failing run is recorded as `failed` without a checkpoint.
