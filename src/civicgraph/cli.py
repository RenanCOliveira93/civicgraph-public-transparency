"""Command-line entry point: ``civicgraph --help``."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import typer
from sqlalchemy import func, select

from civicgraph import __version__
from civicgraph.catalog.db import init_schema, make_engine
from civicgraph.catalog.models import Checkpoint, IngestionRun, RecordVersion
from civicgraph.config import get_settings
from civicgraph.contracts.schema_export import SCHEMA_DIR, export_schemas
from civicgraph.flows.factory import build_connector, build_parser, build_raw_store, build_sessions, enabled_sources
from civicgraph.flows.ingestion import IngestionService
from civicgraph.observability.logging import configure_logging
from civicgraph.synthetic.generator import SEED, generate

app = typer.Typer(no_args_is_help=True, add_completion=False, help="CivicGraph command line.")
config_app = typer.Typer(no_args_is_help=True, help="Inspect configuration.")
app.add_typer(config_app, name="config")
contracts_app = typer.Typer(no_args_is_help=True, help="Data contracts.")
app.add_typer(contracts_app, name="contracts")
synthetic_app = typer.Typer(no_args_is_help=True, help="Synthetic demonstration data.")
app.add_typer(synthetic_app, name="synthetic")
db_app = typer.Typer(no_args_is_help=True, help="Catalog database.")
app.add_typer(db_app, name="db")
ingest_app = typer.Typer(no_args_is_help=True, help="Ingestion (connectors -> raw -> records).")
app.add_typer(ingest_app, name="ingest")
flows_app = typer.Typer(no_args_is_help=True, help="Prefect flows.")
app.add_typer(flows_app, name="flows")


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


@config_app.command("show")
def config_show() -> None:
    """Print the effective configuration with secrets redacted."""
    settings = get_settings()
    typer.echo(json.dumps(settings.model_dump(mode="json"), indent=2))


@contracts_app.command("export")
def contracts_export(target: Path = typer.Option(SCHEMA_DIR, help="Output directory")) -> None:
    """Write the JSON Schema of every record contract (commit the result)."""
    for path in export_schemas(target):
        typer.echo(path)


@synthetic_app.command("generate")
def synthetic_generate(
    out: Path | None = typer.Option(None, help="Output directory (default: paths.synthetic_dir)"),
    seed: int = typer.Option(SEED, help="Random seed; the committed dataset uses the default"),
) -> None:
    """Regenerate the fictional Nova Aurélia dataset (byte-identical for the same seed)."""
    target = out or get_settings().paths.synthetic_dir
    for path in generate(target, seed=seed):
        typer.echo(path)


@db_app.command("init")
def db_init() -> None:
    """Create catalog tables (idempotent)."""
    settings = get_settings()
    init_schema(make_engine(settings))
    typer.echo("catalog ready")


@ingest_app.command("run")
def ingest_run(
    source: list[str] = typer.Option([], "--source", "-s", help="Source id(s); default: every enabled source"),
    mode: str = typer.Option("incremental", help="incremental | backfill"),
) -> None:
    """Ingest sources without Prefect (same code path the flows use)."""
    if mode not in ("incremental", "backfill"):
        raise typer.BadParameter("mode must be incremental or backfill")
    settings = get_settings()
    configure_logging(settings)
    service = IngestionService(settings, build_sessions(settings), build_raw_store(settings))
    failed = False
    for source_id in source or enabled_sources(settings):
        result = service.run(
            build_connector(source_id, settings),
            build_parser(source_id, settings),
            mode,  # type: ignore[arg-type]
        )
        failed |= result.status != "succeeded"
        failures = [f"{q.check_name}[{q.record_type}]" for q in result.quality if not q.passed]
        typer.echo(
            json.dumps(
                {"source": source_id, "status": result.status, **asdict(result.stats), "failed_checks": failures},
                ensure_ascii=False,
            )
        )
    raise typer.Exit(code=1 if failed else 0)


@ingest_app.command("status")
def ingest_status() -> None:
    """Latest run, checkpoint and current record counts per source."""
    settings = get_settings()
    sessions = build_sessions(settings)
    with sessions() as session:
        for source_id, cursor in session.execute(select(Checkpoint.source_id, Checkpoint.cursor)).all():
            run = session.scalars(
                select(IngestionRun).where(IngestionRun.source_id == source_id).order_by(IngestionRun.started_at.desc())
            ).first()
            counts = dict(
                session.execute(
                    select(RecordVersion.record_type, func.count())
                    .where(RecordVersion.source_id == source_id, RecordVersion.is_current.is_(True))
                    .group_by(RecordVersion.record_type)
                ).all()
            )
            typer.echo(
                json.dumps(
                    {
                        "source": source_id,
                        "checkpoint": cursor,
                        "last_status": run.status if run else None,
                        "current_records": counts,
                    }
                )
            )


@flows_app.command("run")
def flows_run(mode: str = typer.Option("incremental"), source: list[str] = typer.Option([], "--source", "-s")) -> None:
    """Run the Prefect ingestion flow once (ephemeral Prefect API unless PREFECT_API_URL is set)."""
    from civicgraph.flows.prefect_flows import ingestion_flow  # noqa: PLC0415 - Prefect import is slow

    if mode not in ("incremental", "backfill"):
        raise typer.BadParameter("mode must be incremental or backfill")
    result = ingestion_flow(mode="backfill" if mode == "backfill" else "incremental", sources=source or None)
    typer.echo(json.dumps(result, indent=2))


@flows_app.command("serve")
def flows_serve(cron: str = typer.Option("0 4 * * *", help="Schedule for incremental runs")) -> None:
    """Serve the ingestion flow on a cron schedule (needs a Prefect server: PREFECT_API_URL)."""
    from civicgraph.flows.prefect_flows import ingestion_flow  # noqa: PLC0415

    ingestion_flow.serve(name="civicgraph-incremental", cron=cron, parameters={"mode": "incremental"})


if __name__ == "__main__":
    app()
