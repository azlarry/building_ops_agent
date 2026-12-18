"""Command-line interface (Typer)."""

from __future__ import annotations

from typing import Optional

import typer

from bops import __version__
from bops.config import Settings

app = typer.Typer(help="Building operations agent.", no_args_is_help=True)
sim_app = typer.Typer(help="Simulator: build a scenario, show its state.", no_args_is_help=True)
app.add_typer(sim_app, name="sim")

DbOption = typer.Option(None, "--db", help="SQLite file (default: $BOPS_DB or data/bops.db).")


def _store(db: Optional[str]):
    from bops.store import Store

    return Store(db or Settings().db)


@app.callback()
def main() -> None:
    """Building operations agent: simulator, tools and agent loop."""


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


@sim_app.command("scenarios")
def sim_scenarios() -> None:
    """List the scripted scenarios."""
    from bops.sim import SCENARIOS, fmt

    for s in SCENARIOS.values():
        typer.echo(f"{s.name:18} now={fmt(s.now)}  {s.description}")


@sim_app.command("init")
def sim_init(
    scenario: str = typer.Option("demo_week", help="Scenario name (see `bops sim scenarios`)."),
    seed: int = typer.Option(7, help="Random seed."),
    db: Optional[str] = DbOption,
) -> None:
    """Create a fresh database and simulate the scenario up to its 'now'."""
    from bops.sim import build, fmt, get_scenario

    store = _store(db)
    sim = build(get_scenario(scenario), store, seed=seed)
    rows = store.query_one("SELECT COUNT(*) AS n FROM sensor_readings")["n"]
    n_events = store.query_one("SELECT COUNT(*) AS n FROM events")["n"]
    typer.echo(f"{store.path}: scenario={scenario} seed={seed} "
               f"{fmt(sim.start)} -> {fmt(sim.now)}, {rows} readings, {n_events} events")


@sim_app.command("status")
def sim_status(db: Optional[str] = DbOption) -> None:
    """Show simulated time, latest readings and recent events."""
    store = _store(db)
    now = store.get_meta("now")
    if now is None:
        typer.echo("No simulation in this database. Run `bops sim init` first.")
        raise typer.Exit(1)
    typer.echo(f"scenario={store.get_meta('scenario')} seed={store.get_meta('seed')} now={now}")
    for r in store.query(
        "SELECT sensor, value FROM sensor_readings WHERE ts = ? ORDER BY sensor", (now,)
    ):
        typer.echo(f"  {r['sensor']:16} {r['value']}")
    typer.echo("recent events:")
    for e in store.query("SELECT ts, kind, code, device, message FROM events "
                         "ORDER BY id DESC LIMIT 10"):
        typer.echo(f"  {e['ts']}  {e['kind']:13} {e['message']}")


if __name__ == "__main__":
    app()
