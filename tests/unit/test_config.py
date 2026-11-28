from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from civicgraph.cli import app
from civicgraph.config import ConfigError, Environment, Settings

STRONG = "a-production-grade-random-value-0123456789"


def test_test_environment_loads_its_toml() -> None:
    settings = Settings()
    assert settings.env is Environment.TEST
    assert settings.logging.level == "WARNING"  # config/test.toml
    assert settings.paths.raw_dir == Path(".pytest_raw")  # config/test.toml
    assert settings.paths.synthetic_dir == Path("data/synthetic")  # config/base.toml


def test_local_environment_overrides_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_ENV", "local")
    assert Settings().logging.level == "DEBUG"


def test_environment_variable_beats_toml(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_LOGGING__LEVEL", "ERROR")
    assert Settings().logging.level == "ERROR"


def test_secret_file_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    secret = tmp_path / "pii_key"
    secret.write_text(STRONG + "\n")
    monkeypatch.setenv("CIVICGRAPH_SECURITY__PII_HMAC_KEY_FILE", str(secret))
    assert Settings().security.pii_hmac_key.get_secret_value() == STRONG


def test_missing_secret_file_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CIVICGRAPH_SECURITY__PII_HMAC_KEY_FILE", str(tmp_path / "nope"))
    with pytest.raises(ConfigError, match="missing file"):
        Settings()


def test_prod_rejects_development_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_ENV", "prod")
    with pytest.raises(ConfigError, match=r"security\.pii_hmac_key"):
        Settings()


def test_prod_accepts_real_secret_and_forces_json_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_ENV", "prod")
    monkeypatch.setenv("CIVICGRAPH_SECURITY__PII_HMAC_KEY", STRONG)
    monkeypatch.setenv("CIVICGRAPH_DATABASE__URL", "postgresql+psycopg://civic@db/civicgraph")
    monkeypatch.setenv("CIVICGRAPH_GRAPH__NEO4J__PASSWORD", STRONG)
    settings = Settings()
    assert settings.logging.format == "json"
    assert settings.graph.backend == "neo4j"
    monkeypatch.setenv("CIVICGRAPH_LOGGING__FORMAT", "text")
    with pytest.raises(ConfigError, match="json"):
        Settings()


def test_toml_may_not_contain_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "base.toml").write_text('[security]\npii_hmac_key = "leaked"\n')
    monkeypatch.setenv("CIVICGRAPH_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ConfigError, match="secret fields"):
        Settings()


def test_unknown_environment_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_ENV", "production")
    with pytest.raises(ValueError, match="production"):
        Settings()


def test_unknown_keys_are_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "base.toml").write_text("[logging]\nlevle = 'INFO'\n")
    monkeypatch.setenv("CIVICGRAPH_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="levle"):
        Settings()


def test_cli_config_show_redacts_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_SECURITY__PII_HMAC_KEY", STRONG)
    result = CliRunner().invoke(app, ["config", "show"])
    assert result.exit_code == 0
    assert STRONG not in result.output
    assert json.loads(result.output)["security"]["pii_hmac_key"] == "**********"


def test_prod_requires_postgresql(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_ENV", "prod")
    monkeypatch.setenv("CIVICGRAPH_SECURITY__PII_HMAC_KEY", STRONG)
    monkeypatch.setenv("CIVICGRAPH_GRAPH__NEO4J__PASSWORD", STRONG)
    with pytest.raises(ConfigError, match="PostgreSQL"):
        Settings()


def test_list_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_CONNECTORS__CAMARA_DEPUTADOS__DEPUTY_IDS", "[204554, 220593]")
    assert Settings().connectors.camara_deputados.deputy_ids == (204554, 220593)


def test_prod_requires_neo4j_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIVICGRAPH_ENV", "prod")
    monkeypatch.setenv("CIVICGRAPH_SECURITY__PII_HMAC_KEY", STRONG)
    monkeypatch.setenv("CIVICGRAPH_DATABASE__URL", "postgresql+psycopg://civic@db/civicgraph")
    with pytest.raises(ConfigError, match=r"graph\.neo4j\.password"):
        Settings()
    monkeypatch.setenv("CIVICGRAPH_GRAPH__NEO4J__PASSWORD", STRONG)
    monkeypatch.setenv("CIVICGRAPH_GRAPH__BACKEND", "memory")
    with pytest.raises(ConfigError, match=r"graph\.backend"):
        Settings()
