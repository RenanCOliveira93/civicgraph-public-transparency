"""Engine/session helpers for the catalog."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from civicgraph.catalog.models import SCHEMA_VERSION, Base, SchemaInfo
from civicgraph.config import Settings


def make_engine(settings: Settings) -> Engine:
    url = settings.database.url.get_secret_value()
    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, echo=settings.database.echo, future=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


def init_schema(engine: Engine) -> None:
    """Create tables if missing and record the schema version. Idempotent."""
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        current = session.scalar(select(SchemaInfo.version).order_by(SchemaInfo.version.desc()))
        if current is None:
            session.add(SchemaInfo(version=SCHEMA_VERSION, applied_at=datetime.now(UTC)))
        elif current > SCHEMA_VERSION:
            raise RuntimeError(f"catalog schema v{current} is newer than this code (v{SCHEMA_VERSION})")


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def transaction(factory: sessionmaker[Session]) -> Iterator[Session]:
    with factory() as session, session.begin():
        yield session
