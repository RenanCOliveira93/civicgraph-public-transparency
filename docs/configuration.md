# Configuration reference

Configuration is resolved by [ADR-0002](adr/0002-environment-configuration.md): code defaults → `config/base.toml`
→ `config/<env>.toml` → secret files (`*_FILE`) → environment variables. Nested keys use a double underscore:
`[logging] level` in TOML is `CIVICGRAPH_LOGGING__LEVEL` in the environment.

Inspect the effective values (secrets redacted) with `uv run civicgraph config show`.

## Bootstrap

| Variable | Default | Description |
|----------|---------|-------------|
| `CIVICGRAPH_ENV` | `local` | Selects `config/<env>.toml`. One of `local`, `test`, `ci`, `staging`, `prod`. `staging` and `prod` enable hardening checks (no `dev-only` secrets, JSON logs). Unknown values fail. |
| `CIVICGRAPH_CONFIG_DIR` | `config` | Directory holding the TOML layers. Relative to the working directory. The container image sets it to `/app/config`. |

## `[logging]`

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `level` / `CIVICGRAPH_LOGGING__LEVEL` | `INFO` (`DEBUG` local, `WARNING` test) | Root log level: `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `format` / `CIVICGRAPH_LOGGING__FORMAT` | `text` (`json` in ci/staging/prod) | `json` emits one object per line for log shippers. Mandatory in staging/prod. Both formats redact unmasked CPFs. |

## `[paths]`

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `data_dir` / `CIVICGRAPH_PATHS__DATA_DIR` | `data` | Root for local data. |
| `raw_dir` / `CIVICGRAPH_PATHS__RAW_DIR` | `data/raw` | Immutable, content-addressed raw payloads (git-ignored). |
| `synthetic_dir` / `CIVICGRAPH_PATHS__SYNTHETIC_DIR` | `data/synthetic` | Committed synthetic demo sources. |

## `[security]` (secrets — environment or `*_FILE` only; never TOML)

| Variable | Default | Description |
|----------|---------|-------------|
| `CIVICGRAPH_SECURITY__PII_HMAC_KEY` / `..._FILE` | `dev-only-…` | Key for HMAC-SHA256 digests of personal identifiers (CPF). Lets entity resolution compare people without storing the identifier. Rotating it invalidates stored digests: re-run normalization and resolution. Rejected in staging/prod while it contains `dev-only`. |

## `[database]`

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `CIVICGRAPH_DATABASE__URL` / `..._FILE` (secret) | `sqlite:///data/catalog.sqlite` | SQLAlchemy URL of the catalog. Secret because PostgreSQL URLs carry the password. Local demo uses SQLite; `staging`/`prod` must use `postgresql+psycopg://…` (startup fails otherwise). |
| `echo` / `CIVICGRAPH_DATABASE__ECHO` | `false` | Log every SQL statement (debugging only). |

## `[http]` (all HTTP connectors)

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `timeout_s` / `CIVICGRAPH_HTTP__TIMEOUT_S` | `30.0` | Per-request timeout. |
| `max_retries` / `CIVICGRAPH_HTTP__MAX_RETRIES` | `4` | Retries for 429, 5xx and transport errors (other 4xx fail immediately). |
| `backoff_base_s` / `CIVICGRAPH_HTTP__BACKOFF_BASE_S` | `1.0` (`0` in test) | Exponential backoff base: `base * 2^attempt` + up to 50 % jitter. `Retry-After` wins when present (capped at 300 s). |
| `max_requests_per_s` / `CIVICGRAPH_HTTP__MAX_REQUESTS_PER_S` | `2.0` | Client-side rate limit per process. Keep it low: these are public services. |
| `user_agent` / `CIVICGRAPH_HTTP__USER_AGENT` | `CivicGraph/0.1 (+repo URL)` | Identifies the client to publishers. |

## `[connectors]`

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `synthetic_enabled` / `CIVICGRAPH_CONNECTORS__SYNTHETIC_ENABLED` | `true` (`false` in staging/prod) | Include the four synthetic Nova Aurélia sources in `ingest run` / the flow. |
| `camara_deputados.enabled` / `CIVICGRAPH_CONNECTORS__CAMARA_DEPUTADOS__ENABLED` | `false` | Opt-in real connector (Câmara dos Deputados open data, CEAP expenses). |
| `camara_deputados.base_url` | `https://dadosabertos.camara.leg.br/api/v2` | API base URL. |
| `camara_deputados.deputy_ids` / `..._DEPUTY_IDS` | `[]` | Explicit deputy ids to ingest (JSON list in env vars, e.g. `[204554]`). Required when enabled. |
| `camara_deputados.years` / `..._YEARS` | `[]` | Years of CEAP expenses; one cursor per month up to the current month. Required when enabled. |
| `camara_deputados.page_size` | `100` | Items per page (API maximum 100). |

## `[quality]` (see ADR-0006)

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `max_invalid_rate` / `CIVICGRAPH_QUALITY__MAX_INVALID_RATE` | `0.02` | Error if quarantined-invalid / total rows of a record type exceeds it. Blocks the run. |
| `max_duplicate_rate` / `..._MAX_DUPLICATE_RATE` | `0.01` | Warning threshold for exact duplicates inside a cursor. |
| `min_referential_integrity` / `..._MIN_REFERENTIAL_INTEGRITY` | `0.98` | Error if fewer references resolve inside the source (expense→contract, contract→bid, …). |
| `max_staleness_days` / `..._MAX_STALENESS_DAYS` | `45` | Warning if the newest business date is older than this at retrieval (spending/procurement only). |

## `[entity_resolution]` (see ADR-0008)

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `auto_merge_threshold` / `CIVICGRAPH_ENTITY_RESOLUTION__AUTO_MERGE_THRESHOLD` | `0.85` | Links at or above this confidence merge automatically. Raising it above 0.88 disables role-context linking; above 0.90 also disables typo-tolerant mask matching. |
| `review_threshold` / `..._REVIEW_THRESHOLD` | `0.60` | Candidate links between this and the auto threshold go to the review queue. Must not exceed `auto_merge_threshold`. |
| `name_similarity_threshold` / `..._NAME_SIMILARITY_THRESHOLD` | `0.90` | Token-sort similarity two names sharing a masked CPF need to be considered the same person; below it the pair becomes a cannot-link (mask collision). |
| `company_name_warning_threshold` / `..._COMPANY_NAME_WARNING_THRESHOLD` | `0.60` | A CNPJ match whose printed name is less similar than this to the registry name gets a `warning` in its evidence. |

## `[graph]` (see ADR-0009)

| Key / variable | Default | Description |
|----------------|---------|-------------|
| `backend` / `CIVICGRAPH_GRAPH__BACKEND` | `memory` (`neo4j` in staging/prod, enforced) | `memory` rebuilds the graph from the catalog in each process (demo, CI); `neo4j` reads the graph written by `civicgraph graph build`. |
| `write_batch_size` / `CIVICGRAPH_GRAPH__WRITE_BATCH_SIZE` | `1000` | Rows per `UNWIND` batch when writing to Neo4j. Larger batches are faster but hold bigger transactions. |
| `neo4j.uri` / `CIVICGRAPH_GRAPH__NEO4J__URI` | `bolt://localhost:7687` (`bolt://neo4j:7687` in staging/prod) | Bolt URI. Use `neo4j://` for a cluster with routing. |
| `neo4j.user` / `CIVICGRAPH_GRAPH__NEO4J__USER` | `neo4j` | Database user. |
| `neo4j.password` / `CIVICGRAPH_GRAPH__NEO4J__PASSWORD` or `..._PASSWORD_FILE` | `dev-only-…` (rejected in staging/prod) | **Secret.** Locally `make secrets` writes `deploy/secrets/neo4j_password` and the matching `neo4j_auth` used by the container (`NEO4J_AUTH_FILE`). |
| `neo4j.database` / `CIVICGRAPH_GRAPH__NEO4J__DATABASE` | `neo4j` | Database name (Community edition has only `neo4j`). |

## Test-only

| Variable | Description |
|----------|-------------|
| `PYTEST_POSTGRES_URL` | PostgreSQL URL for `pytest -m integration`; set by `make test-integration`. Outside the `CIVICGRAPH_` prefix on purpose. |
| `PYTEST_NEO4J_URI` / `PYTEST_NEO4J_PASSWORD` | Disposable Neo4j for the parity test (`bolt://127.0.0.1:57687`, `test-only-password`); set by `make test-integration`. |
