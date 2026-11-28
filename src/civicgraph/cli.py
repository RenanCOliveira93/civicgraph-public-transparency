"""Command-line entry point: ``civicgraph --help``."""

from __future__ import annotations

import json

import typer

from civicgraph import __version__
from civicgraph.config import get_settings

app = typer.Typer(no_args_is_help=True, add_completion=False, help="CivicGraph command line.")
config_app = typer.Typer(no_args_is_help=True, help="Inspect configuration.")
app.add_typer(config_app, name="config")


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


@config_app.command("show")
def config_show() -> None:
    """Print the effective configuration with secrets redacted."""
    settings = get_settings()
    typer.echo(json.dumps(settings.model_dump(mode="json"), indent=2))


if __name__ == "__main__":
    app()
