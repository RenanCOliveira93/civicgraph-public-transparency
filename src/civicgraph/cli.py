"""Command-line entry point: ``civicgraph --help``."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import typer
from sqlalchemy import func, select

from civicgraph import __version__
from civicgraph.catalog.db import init_schema, make_engine
from civicgraph.catalog.models import (
    Checkpoint,
    Entity,
    EntityMention,
    EntityRedirect,
    ErRun,
    IngestionRun,
    RecordVersion,
)
from civicgraph.config import get_settings
from civicgraph.contracts.schema_export import SCHEMA_DIR, export_schemas
from civicgraph.entity_resolution.service import EntityResolutionService
from civicgraph.evaluation.er_metrics import evaluate, load_truth
from civicgraph.flows.factory import build_connector, build_parser, build_raw_store, build_sessions, enabled_sources
from civicgraph.flows.ingestion import IngestionService
from civicgraph.graph.queries import TEMPLATES
from civicgraph.graph.service import build_graph_data, open_graph_store, write_graph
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
er_app = typer.Typer(no_args_is_help=True, help="Entity resolution.")
app.add_typer(er_app, name="er")
graph_app = typer.Typer(no_args_is_help=True, help="Temporal graph (build and whitelisted queries).")
app.add_typer(graph_app, name="graph")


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


@er_app.command("run")
def er_run() -> None:
    """Resolve entities from the current records of every source whose latest ingestion succeeded."""
    settings = get_settings()
    result = EntityResolutionService(settings, build_sessions(settings)).run()
    with build_sessions(settings)() as session:
        stats = session.get(ErRun, result.run_id)
        typer.echo(json.dumps({"er_run_id": result.run_id, **(stats.stats if stats else {})}, indent=2))


@er_app.command("evaluate")
def er_evaluate(truth: Path | None = typer.Option(None, help="Ground-truth people.csv")) -> None:
    """Pairwise precision/recall, false merges and false splits against the synthetic ground truth."""
    settings = get_settings()
    truth_path = truth or settings.paths.synthetic_dir / "_ground_truth" / "people.csv"
    result = EntityResolutionService(settings, build_sessions(settings)).run()
    metrics = evaluate(result.mentions, result.resolution.assignment, load_truth(truth_path))
    typer.echo(json.dumps(metrics.as_dict(), indent=2))
    for a, b in metrics.false_merges[:10]:
        typer.echo(f"false merge: {a} <-> {b}")
    for a, b in metrics.false_splits[:10]:
        typer.echo(f"false split: {a} <-> {b}")


@er_app.command("override")
def er_override(
    kind: str = typer.Argument(..., help="must_link | cannot_link"),
    mention_a: str = typer.Argument(...),
    mention_b: str = typer.Argument(...),
    reason: str = typer.Option(..., help="Why (kept in the audit trail)"),
    author: str = typer.Option("cli", help="Who decided"),
) -> None:
    """Record a human identity decision; it wins over every rule on the next `er run`."""
    settings = get_settings()
    override_id = EntityResolutionService(settings, build_sessions(settings)).add_override(
        kind, mention_a, mention_b, author, reason
    )
    typer.echo(f"override {override_id} recorded; run `civicgraph er run` to apply")


@er_app.command("explain")
def er_explain(entity_id: str) -> None:
    """Show every mention of an entity with the rule, confidence and evidence that put it there."""
    settings = get_settings()
    with build_sessions(settings)() as session:
        redirect = session.get(EntityRedirect, entity_id)
        if redirect is not None:
            typer.echo(f"{entity_id} was merged into {redirect.new_entity_id}")
            entity_id = redirect.new_entity_id
        entity = session.get(Entity, entity_id)
        if entity is None:
            raise typer.BadParameter(f"unknown entity {entity_id}")
        mentions = session.scalars(select(EntityMention).where(EntityMention.entity_id == entity_id)).all()
        typer.echo(
            json.dumps(
                {
                    "entity_id": entity.entity_id,
                    "type": entity.entity_type,
                    "name": entity.canonical_name,
                    "confidence": entity.confidence,
                    "attributes": entity.attributes,
                    "mentions": [
                        {
                            "mention_id": m.mention_id,
                            "name": m.name_as_published,
                            "rule": m.rule,
                            "confidence": m.confidence,
                            "matched": m.matched_mention_id,
                            "evidence": m.evidence,
                        }
                        for m in mentions
                    ],
                },
                indent=2,
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    app()


@graph_app.command("build")
def graph_build(
    dry_run: bool = typer.Option(False, "--dry-run", help="Build in memory and print the summary only"),
) -> None:
    """Build the graph from the catalog and the latest entity resolution; write it to Neo4j if configured."""
    settings = get_settings()
    sessions = build_sessions(settings)
    if dry_run or settings.graph.backend == "memory":
        data = build_graph_data(sessions)
        typer.echo(json.dumps({"backend": "memory", **data.summary()}, indent=2))
        return
    typer.echo(json.dumps({"backend": "neo4j", **write_graph(settings, sessions)}, indent=2, default=str))


@graph_app.command("templates")
def graph_templates() -> None:
    """List the whitelisted query templates and their parameters."""
    for name, (model, description) in TEMPLATES.items():
        params = ", ".join(f"{k}{'' if f.is_required() else '?'}" for k, f in model.model_fields.items())
        typer.echo(f"{name}({params})\n    {description}")


@graph_app.command("query")
def graph_query(
    template: str = typer.Argument(..., help="Template name (see `civicgraph graph templates`)"),
    param: list[str] = typer.Option([], "--param", "-p", help="key=value; repeat for several"),
    paths: bool = typer.Option(False, "--paths", help="Include graph paths with evidence ids"),
) -> None:
    """Run one whitelisted template against the configured backend."""
    if template not in TEMPLATES:
        raise typer.BadParameter(f"unknown template; allowed: {', '.join(TEMPLATES)}")
    params: dict[str, object] = {}
    for item in param:
        key, sep, value = item.partition("=")
        if not sep:
            raise typer.BadParameter(f"expected key=value, got {item!r}")
        params[key] = value.split(",") if key == "labels" else value
    settings = get_settings()
    store = open_graph_store(settings, build_sessions(settings))
    result = store.run(template, params)
    payload = result.model_dump(mode="json", exclude=set() if paths else {"paths"})
    typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
    close = getattr(store, "close", None)
    if close is not None:
        close()
