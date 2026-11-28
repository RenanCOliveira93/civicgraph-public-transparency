# ADR-0006: Data-quality gates and quarantine

- Status: Accepted
- Date: 2026-11-28

## Context
Public data is dirty. Rejecting a whole file for one bad row loses good data; accepting everything lets errors
reach the graph and, from there, answers. Some valid rows must also be excluded on purpose (data minimization).

## Decision
- Rows that fail parsing or a contract go to `quarantine` with `reason_kind`:
  `invalid` (format/contract), `policy` (deliberately not ingested, e.g. CEAP suppliers who are natural persons),
  `conflict` (same key, different content in one cursor). Excerpts are CPF-redacted and truncated.
- After each run, checks are computed and stored in `quality_results`:

| Check | Severity | Default threshold |
|-------|----------|-------------------|
| `invalid_rate` per record type | error | ≤ 2 % (`quality.max_invalid_rate`) |
| `duplicate_rate` per record type | warn | ≤ 1 % (`quality.max_duplicate_rate`) |
| `ref:<field>-><type>` referential integrity inside a source | error | ≥ 98 % (`quality.min_referential_integrity`) |
| `completeness:<field>` for selected optional fields | warn | per field |
| `freshness_days` (spending/procurement sources only) | warn | ≤ 45 days (`quality.max_staleness_days`) |

- Any failed `error` check marks the run `blocked`. The graph loader (step 4) only loads sources whose latest
  run is `succeeded`.

## Alternatives considered
- **Great Expectations suites** – richer profiling and data docs, but a second schema language next to Pydantic.
  Can be added later for profiling reports without changing the gate.
- **Fail the whole run on the first bad row** – safest, least useful with real portals.

## Consequences
- Thresholds are configuration, so a known-bad source can be tolerated explicitly per environment.
- Cross-source references (expense supplier ↔ company registry) are not checked here; they are measured as
  coverage in entity resolution (step 3).

## Acceptance criteria
- Synthetic sources ingest with all `error` checks passing; with `max_invalid_rate = 0` the portal run is `blocked`.
- Câmara rows with CPF suppliers are `policy`, negative amounts `invalid`; no full CPF in any excerpt.
