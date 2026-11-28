# Architecture Decision Records

Each ADR records one decision: context, decision, alternatives, consequences, and the acceptance criteria that
prove it. Status is `Accepted` unless marked otherwise; superseded ADRs stay in place with a pointer.

| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-layered-architecture.md) | Layered architecture with one-way dependencies | Accepted |
| [0002](0002-environment-configuration.md) | Environment-layered configuration, secrets only from env/files | Accepted |
| [0003](0003-data-contracts-and-provenance.md) | Pydantic data contracts with mandatory provenance | Accepted |
| [0004](0004-synthetic-demo-data.md) | Deterministic synthetic demo data in collision-free namespaces | Accepted |
| [0005](0005-idempotent-versioned-ingestion.md) | Content-addressed raw store and versioned, idempotent ingestion | Accepted |
| [0006](0006-quality-gates-and-quarantine.md) | Data-quality gates and quarantine | Accepted |
| [0007](0007-prefect-thin-orchestration.md) | Prefect as a thin orchestration layer; polite, opt-in connectors | Accepted |
| [0008](0008-explainable-entity-resolution.md) | Rule-based, explainable entity resolution with human overrides | Accepted |
| [0009](0009-temporal-graph-and-whitelisted-queries.md) | Temporal property graph, whitelisted query templates, two interchangeable backends | Accepted |
