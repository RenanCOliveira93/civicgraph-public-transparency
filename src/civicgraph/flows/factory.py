"""Builds connectors, parsers and services from settings (composition root for pipelines and the CLI)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from civicgraph.catalog.db import init_schema, make_engine, session_factory
from civicgraph.config import Settings
from civicgraph.connectors.base import Connector
from civicgraph.connectors.camara import CamaraDeputadosConnector
from civicgraph.connectors.http import PoliteClient
from civicgraph.connectors.synthetic import SyntheticSnapshotConnector
from civicgraph.contracts.sources import SOURCES
from civicgraph.normalization.parsers import get_parser
from civicgraph.normalization.parsing import Parser, PiiHasher
from civicgraph.raw.store import LocalRawStore

SYNTHETIC_ORDER = (
    "synthetic_company_registry",
    "synthetic_electoral",
    "synthetic_municipal_portal",
    "synthetic_city_council",
)


def enabled_sources(settings: Settings) -> list[str]:
    sources: list[str] = []
    if settings.connectors.synthetic_enabled:
        sources.extend(SYNTHETIC_ORDER)
    if settings.connectors.camara_deputados.enabled:
        sources.append("camara_deputados")
    return sources


def build_connector(source_id: str, settings: Settings, **kwargs: Any) -> Connector:
    if source_id not in SOURCES:
        raise KeyError(f"unknown source {source_id}")
    if SOURCES[source_id].synthetic:
        return SyntheticSnapshotConnector(source_id, settings.paths.synthetic_dir)
    if source_id == "camara_deputados":
        client = kwargs.get("client") or PoliteClient(settings.http)
        return CamaraDeputadosConnector(settings.connectors.camara_deputados, client)
    raise KeyError(f"no connector implemented for {source_id}")


def build_parser(source_id: str, settings: Settings) -> Parser:
    hasher = PiiHasher(settings.security.pii_hmac_key.get_secret_value().encode())
    parser: Parser = get_parser(source_id, hasher)
    return parser


def build_sessions(settings: Settings) -> sessionmaker[Session]:
    engine = make_engine(settings)
    init_schema(engine)
    return session_factory(engine)


def build_raw_store(settings: Settings) -> LocalRawStore:
    return LocalRawStore(settings.paths.raw_dir)
