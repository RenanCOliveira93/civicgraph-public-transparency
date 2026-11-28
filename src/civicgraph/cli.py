"""Command-line entry point: ``civicgraph --help``."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from civicgraph import __version__
from civicgraph.config import get_settings
from civicgraph.contracts.schema_export import SCHEMA_DIR, export_schemas
from civicgraph.synthetic.generator import SEED, generate

app = typer.Typer(no_args_is_help=True, add_completion=False, help="CivicGraph command line.")
config_app = typer.Typer(no_args_is_help=True, help="Inspect configuration.")
app.add_typer(config_app, name="config")
contracts_app = typer.Typer(no_args_is_help=True, help="Data contracts.")
app.add_typer(contracts_app, name="contracts")
synthetic_app = typer.Typer(no_args_is_help=True, help="Synthetic demonstration data.")
app.add_typer(synthetic_app, name="synthetic")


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


if __name__ == "__main__":
    app()
