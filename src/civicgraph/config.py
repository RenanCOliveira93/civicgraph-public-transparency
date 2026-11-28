"""Environment-aware configuration.

Precedence (highest first):

1. keyword arguments passed to ``Settings(...)`` (tests only)
2. environment variables ``CIVICGRAPH_<SECTION>__<FIELD>``
3. secret files referenced by ``CIVICGRAPH_<SECTION>__<FIELD>_FILE`` (Docker/K8s secrets)
4. ``config/<env>.toml``
5. ``config/base.toml``
6. defaults declared in this module

TOML files are committed to the repository, so they may never contain a secret: loading one that does
raises ``ConfigError``. Every variable is documented in ``docs/configuration.md``.
"""

from __future__ import annotations

import os
import tomllib
import typing
from collections.abc import Mapping
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

ENV_PREFIX = "CIVICGRAPH_"
NESTED_DELIMITER = "__"
DEV_SECRET_MARKER = "dev-only"  # noqa: S105 - marker, not a secret


class ConfigError(RuntimeError):
    """Raised when configuration is unsafe or inconsistent."""


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    CI = "ci"
    STAGING = "staging"
    PROD = "prod"

    @property
    def is_deployed(self) -> bool:
        return self in {Environment.STAGING, Environment.PROD}


class _Section(BaseModel):
    """Config sections reject unknown keys so a typo in TOML or an env var fails loudly."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class LoggingSettings(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["text", "json"] = "text"


class PathSettings(_Section):
    data_dir: Path = Path("data")
    raw_dir: Path = Path("data/raw")
    synthetic_dir: Path = Path("data/synthetic")


class SecuritySettings(_Section):
    # Key for HMAC-SHA256 of personal identifiers (CPF). Lets entity resolution match people without
    # storing the identifier itself. Rotating it invalidates every stored digest (full re-run needed).
    pii_hmac_key: SecretStr = SecretStr(f"{DEV_SECRET_MARKER}-pii-hmac-key-change-me")


class DatabaseSettings(_Section):
    # SQLAlchemy URL of the catalog. A secret because PostgreSQL URLs embed the password. The default is a local
    # SQLite file so the demo runs without services; staging/prod must use PostgreSQL.
    url: SecretStr = SecretStr("sqlite:///data/catalog.sqlite")
    echo: bool = False


class HttpSettings(_Section):
    timeout_s: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=4, ge=0, le=10)
    backoff_base_s: float = Field(default=1.0, ge=0)
    max_requests_per_s: float = Field(default=2.0, gt=0)
    user_agent: str = "CivicGraph/0.1 (+https://github.com/RenanCOliveira93/civicgraph-public-transparency)"


class CamaraConnectorSettings(_Section):
    enabled: bool = False
    base_url: str = "https://dadosabertos.camara.leg.br/api/v2"
    deputy_ids: tuple[int, ...] = ()
    years: tuple[int, ...] = ()
    page_size: int = Field(default=100, ge=1, le=100)


class ConnectorSettings(_Section):
    synthetic_enabled: bool = True
    camara_deputados: CamaraConnectorSettings = Field(default_factory=CamaraConnectorSettings)


class QualitySettings(_Section):
    max_invalid_rate: float = Field(default=0.02, ge=0, le=1)
    max_duplicate_rate: float = Field(default=0.01, ge=0, le=1)
    min_referential_integrity: float = Field(default=0.98, ge=0, le=1)
    max_staleness_days: int = Field(default=45, ge=1)


class EntityResolutionSettings(_Section):
    # Links at or above this confidence merge clusters automatically.
    auto_merge_threshold: float = Field(default=0.85, ge=0, le=1)
    # Links in [review_threshold, auto_merge_threshold) go to the review queue instead.
    review_threshold: float = Field(default=0.60, ge=0, le=1)
    # Minimum token-sort similarity for two names sharing a masked CPF to be treated as the same person.
    name_similarity_threshold: float = Field(default=0.90, ge=0, le=1)
    # Below this, a CNPJ match whose printed name differs from the registry name is flagged (not unlinked).
    company_name_warning_threshold: float = Field(default=0.60, ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> EntityResolutionSettings:
        if self.review_threshold > self.auto_merge_threshold:
            raise ValueError("review_threshold must not exceed auto_merge_threshold")
        return self


class Neo4jSettings(_Section):
    uri: str = "bolt://localhost:7687"
    user: str = "neo4j"
    # Mounted from a secret file in deployed environments (CIVICGRAPH_GRAPH__NEO4J__PASSWORD_FILE).
    password: SecretStr = SecretStr(f"{DEV_SECRET_MARKER}-neo4j-password")
    database: str = "neo4j"


class GraphSettings(_Section):
    # "memory" builds the graph from the catalog on every process start (demo, CI, unit tests);
    # "neo4j" queries the graph written by `civicgraph graph build`.
    backend: Literal["memory", "neo4j"] = "memory"
    # Rows per UNWIND batch when writing to Neo4j.
    write_batch_size: int = Field(default=1000, ge=1, le=50_000)
    neo4j: Neo4jSettings = Field(default_factory=Neo4jSettings)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=NESTED_DELIMITER,
        extra="forbid",
        frozen=True,
    )

    env: Environment = Environment.LOCAL
    config_dir: Path = Path("config")
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    paths: PathSettings = Field(default_factory=PathSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    http: HttpSettings = Field(default_factory=HttpSettings)
    connectors: ConnectorSettings = Field(default_factory=ConnectorSettings)
    quality: QualitySettings = Field(default_factory=QualitySettings)
    entity_resolution: EntityResolutionSettings = Field(default_factory=EntityResolutionSettings)
    graph: GraphSettings = Field(default_factory=GraphSettings)

    @model_validator(mode="after")
    def _deployed_environments_are_hardened(self) -> Settings:
        if not self.env.is_deployed:
            return self
        weak = [path for path, value in iter_secrets(self) if DEV_SECRET_MARKER in value.get_secret_value()]
        if weak:
            raise ConfigError(f"env={self.env}: development secrets still in use for {sorted(weak)}")
        if self.logging.format != "json":
            raise ConfigError(f"env={self.env}: logging.format must be 'json' for log shipping")
        if not self.database.url.get_secret_value().startswith("postgresql"):
            raise ConfigError(f"env={self.env}: database.url must point to PostgreSQL")
        if self.graph.backend != "neo4j":
            raise ConfigError(f"env={self.env}: graph.backend must be 'neo4j'")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            EnvWithoutFileReferences(settings_cls),
            SecretFileSource(settings_cls),
            LayeredTomlSource(settings_cls),
        )


# --------------------------------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------------------------------


def _secret_paths(model: type[BaseModel], prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """Dotted paths of every SecretStr field, used to keep secrets out of committed TOML."""
    found: set[tuple[str, ...]] = set()
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if annotation is SecretStr or SecretStr in typing.get_args(annotation):
            found.add((*prefix, name))
        elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
            found |= _secret_paths(annotation, (*prefix, name))
    return found


def iter_secrets(model: BaseModel, prefix: str = "") -> typing.Iterator[tuple[str, SecretStr]]:
    for name in type(model).model_fields:
        value = getattr(model, name)
        path = f"{prefix}{name}"
        if isinstance(value, SecretStr):
            yield path, value
        elif isinstance(value, BaseModel):
            yield from iter_secrets(value, f"{path}.")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _flatten(data: dict[str, Any], prefix: tuple[str, ...] = ()) -> typing.Iterator[tuple[str, ...]]:
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _flatten(value, (*prefix, key))
        else:
            yield (*prefix, key)


class LayeredTomlSource(PydanticBaseSettingsSource):
    """Reads ``base.toml`` then ``<env>.toml`` from the config directory and deep-merges them."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        raise NotImplementedError  # __call__ is overridden

    def __call__(self) -> dict[str, Any]:
        env = os.environ.get(f"{ENV_PREFIX}ENV", Environment.LOCAL.value)
        Environment(env)  # fail fast on typos such as "production"
        config_dir = Path(os.environ.get(f"{ENV_PREFIX}CONFIG_DIR", "config"))
        secret_paths = _secret_paths(self.settings_cls)
        merged: dict[str, Any] = {}
        for name in ("base", env):
            path = config_dir / f"{name}.toml"
            if not path.is_file():
                continue
            with path.open("rb") as fh:
                data = tomllib.load(fh)
            leaked = [".".join(p) for p in _flatten(data) if p in secret_paths]
            if leaked:
                raise ConfigError(f"{path} declares secret fields {leaked}; use env vars or *_FILE instead")
            if "env" in data:
                raise ConfigError(f"{path} must not set 'env'; it is selected by {ENV_PREFIX}ENV")
            merged = _deep_merge(merged, data)
        return merged


class EnvWithoutFileReferences(EnvSettingsSource):
    """Standard env source minus ``*_FILE`` variables, which ``SecretFileSource`` resolves instead."""

    def _load_env_vars(self) -> Mapping[str, str | None]:
        return {k: v for k, v in super()._load_env_vars().items() if not k.endswith("_file")}


class SecretFileSource(PydanticBaseSettingsSource):
    """Maps ``CIVICGRAPH_SECURITY__PII_HMAC_KEY_FILE=/run/secrets/x`` to ``security.pii_hmac_key``."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        raise NotImplementedError

    def __call__(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, file_path in os.environ.items():
            if not (key.startswith(ENV_PREFIX) and key.endswith("_FILE")):
                continue
            parts = key[len(ENV_PREFIX) : -len("_FILE")].lower().split(NESTED_DELIMITER)
            path = Path(file_path)
            if not path.is_file():
                raise ConfigError(f"{key} points to a missing file")
            node = result
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = path.read_text(encoding="utf-8").strip()
        return result


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests call ``get_settings.cache_clear()`` after changing the environment."""
    return Settings()
