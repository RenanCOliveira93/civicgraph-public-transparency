# ADR-0007: Prefect as a thin orchestration layer; connectors are polite and opt-in

- Status: Accepted
- Date: 2026-11-28

## Context
Ingestion must run on a schedule with retries and visible run history, but the logic must stay testable without an
orchestrator. Real portals rate-limit and change; scraping without care harms public infrastructure.

## Decision
- `IngestionService` holds all logic and is called by the CLI (`civicgraph ingest run`) and by Prefect.
- `flows/prefect_flows.py`: one task per source (`retries=2`), one flow that runs sources in dependency order
  (registry → electoral → portal → council). `civicgraph flows serve --cron ...` schedules incremental runs.
- Prefect is a dependency group (`orchestration`, installed by default) so the core package stays light.
- HTTP connectors use `PoliteClient`: global request rate (`http.max_requests_per_s`), exponential backoff with
  jitter, `Retry-After` honoured, non-retryable 4xx fail fast, identifying `User-Agent`.
- Real-source connectors are disabled by default and require an explicit scope (e.g. Câmara `deputy_ids` and
  `years`); there is no "crawl everything" mode.

## Alternatives considered
- **Airflow** – mature, but heavier to run locally (scheduler, webserver, metadata DB) for a handful of flows.
- **Dagster** – asset model fits well; larger conceptual surface than needed now.
- **Cron + CLI** – works, but no retries/run history UI.

## Consequences
- Prefect-specific behaviour (retries, caching) is not covered by unit tests; the task function is tested via
  `.fn`. Running the flow end to end needs a Prefect API (ephemeral by default).
