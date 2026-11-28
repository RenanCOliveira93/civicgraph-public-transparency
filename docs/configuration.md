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
