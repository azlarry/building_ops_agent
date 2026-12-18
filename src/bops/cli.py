"""Command-line interface (Typer)."""

from __future__ import annotations

import typer

from bops import __version__

app = typer.Typer(help="Building operations agent.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """Building operations agent: simulator, tools and agent loop."""


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
