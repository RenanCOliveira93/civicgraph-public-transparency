# ADR-0002: Environment-layered configuration, secrets only from env/files

- Status: Accepted
- Date: 2026-11-28

## Context
The same code runs on a laptop, in pytest, on Jenkins agents and in production. Non-secret defaults should be
reviewable in Git; secrets must never be. Misconfiguration in production (a forgotten development key, text logs
that the log shipper cannot parse) should stop the process instead of degrading silently.

## Decision
`pydantic-settings` with custom sources, highest precedence first:

1. constructor kwargs (tests only);
2. `CIVICGRAPH_<SECTION>__<FIELD>` environment variables (`*_FILE` variables excluded here);
3. secret files: `CIVICGRAPH_<SECTION>__<FIELD>_FILE=/path` (Docker/Kubernetes secrets);
4. `config/<env>.toml`, where `env` comes from `CIVICGRAPH_ENV` (`local`, `test`, `ci`, `staging`, `prod`);
5. `config/base.toml`;
6. code defaults.

Guards:
- Every section uses `extra="forbid"`: typos fail at startup.
- A TOML file that declares a `SecretStr` field fails to load.
- In `staging`/`prod`, any secret containing the `dev-only` marker, or non-JSON logs, fails validation.
- `civicgraph config show` prints the effective configuration with secrets redacted.

## Alternatives considered
- **`.env` only** – simple, but per-environment defaults are not versioned or reviewable.
- **Dynaconf / Hydra** – richer layering and interpolation, but another dependency and no native Pydantic typing.
- **A secrets manager SDK in the app** – right for a cloud deployment; the `*_FILE` convention keeps the app
  agnostic (Vault agent, K8s secrets, Docker secrets all produce files).

## Consequences
- Adding a setting means: a field on a section model, an optional TOML default, a row in
  `docs/configuration.md`.
- `get_settings()` is cached; tests clear the cache in an autouse fixture.

## Acceptance criteria (tested in `tests/unit/test_config.py`)
- `CIVICGRAPH_ENV=test` loads `config/test.toml` on top of `base.toml`.
- Environment variables override TOML; `*_FILE` secrets are read; missing secret files fail.
- `prod` with a development secret fails; TOML with a secret fails; unknown keys and environments fail.
