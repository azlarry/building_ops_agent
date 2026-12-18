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


def _sim_now(store):
    from bops.sim import parse

    now = store.get_meta("now")
    if now is None:
        typer.echo("No simulation in this database. Run `bops sim init` first.", err=True)
        raise typer.Exit(1)
    return parse(now)


def _settings(db: Optional[str] = None, model: Optional[str] = None,
              base_url: Optional[str] = None) -> Settings:
    s = Settings()
    s.db = db or s.db
    s.model = model or s.model
    s.base_url = base_url or s.base_url
    return s


def _trace_dir(db_path: str) -> str:
    from pathlib import Path

    return str(Path(db_path).parent / "traces")


@app.command()
def ask(
    question: str = typer.Argument(..., help="Question for the agent."),
    model: Optional[str] = typer.Option(None, help="Model name (default: $BOPS_MODEL)."),
    base_url: Optional[str] = typer.Option(None, help="OpenAI-compatible endpoint."),
    db: Optional[str] = DbOption,
    max_steps: int = typer.Option(10, help="Step limit."),
    timeout: float = typer.Option(300.0, help="Wall-clock limit for the run, seconds."),
    reasoning: bool = typer.Option(False, help="Also print the model's reasoning."),
) -> None:
    """Ask the agent a question about the simulated building."""
    import json

    from bops.agent import Limits
    from bops.agent.factory import make_agent

    settings = _settings(db, model, base_url)
    store = _store(settings.db)
    _sim_now(store)
    agent = make_agent(settings, store, limits=Limits(max_steps=max_steps, timeout_s=timeout),
                       trace_dir=_trace_dir(store.path))
    result = None
    for ev in agent.iter_run(question):
        d = ev.data
        if ev.type == "run_started":
            typer.echo(f"run {d['run_id']}  model={d['model']}  sim time {d['sim_time']}")
        elif ev.type == "model_reply" and reasoning and d.get("reasoning"):
            typer.echo(f"  thinking: {d['reasoning'][:400]}")
        elif ev.type == "tool_call":
            typer.echo(f"  -> {d['name']} {json.dumps(d['args'], ensure_ascii=False)}")
        elif ev.type == "tool_result":
            preview = json.dumps(d["result"], ensure_ascii=False)
            typer.echo(f"  <- {'ok' if d['ok'] else 'error'} ({d['duration_ms']:.0f} ms) "
                       f"{preview[:160]}")
        elif ev.type == "final":
            result = d["result"]
    typer.echo("")
    typer.echo(result.answer)
    typer.echo("")
    typer.echo(f"status={result.status} stop={result.stop_reason} steps={result.steps} "
               f"model_calls={result.model_calls} tokens={sum(result.usage.values())} "
               f"time={result.duration_s}s")
    raise typer.Exit(1 if result.stop_reason == "model_error" else 0)


@app.command()
def web(
    port: int = typer.Option(8000, help="Port on 127.0.0.1."),
    db: Optional[str] = DbOption,
    model: Optional[str] = typer.Option(None, help="Model name (default: $BOPS_MODEL)."),
    base_url: Optional[str] = typer.Option(None, help="OpenAI-compatible endpoint."),
    scenario: str = typer.Option("demo_week", help="Scenario if the database is empty."),
    speed: float = typer.Option(60.0, help="Simulated seconds per real second."),
) -> None:
    """Serve the web page on 127.0.0.1 (local only, no login)."""
    import uvicorn

    from bops.web.app import create_app

    settings = _settings(db, model, base_url)
    app_ = create_app(settings, scenario=scenario, speed=speed)
    typer.echo(f"http://127.0.0.1:{port}  db={settings.db}  model={settings.model}")
    uvicorn.run(app_, host="127.0.0.1", port=port, log_level="warning")


@app.command()
def tools() -> None:
    """List the tools and their tiers."""
    from bops.tools import default_registry

    for t in default_registry().tools.values():
        typer.echo(f"{t.name:14} {t.tier.value:6} {t.description}")


@app.command()
def call(
    tool: str = typer.Argument(..., help="Tool name."),
    args: str = typer.Argument("{}", help="Arguments as a JSON object."),
    db: Optional[str] = DbOption,
) -> None:
    """Call a tool directly, outside the agent, and print its JSON result."""
    import json

    from bops.tools import ToolContext, default_registry

    store = _store(db)
    outcome = default_registry().call(tool, json.loads(args),
                                      ToolContext(store, _sim_now(store), "cli"))
    typer.echo(json.dumps(outcome.payload(), indent=2, ensure_ascii=False))
    raise typer.Exit(0 if outcome.ok else 1)


@app.command()
def runs(limit: int = typer.Option(10), db: Optional[str] = DbOption) -> None:
    """List recent agent runs."""
    store = _store(db)
    for r in store.query("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)):
        typer.echo(f"{r['id']}  {r['started_at']}  {r['model']:14} "
                   f"{(r['status'] or '-'):13} {(r['stop_reason'] or '-'):16} "
                   f"{r['question'][:60]}")


@app.command()
def trace(run_id: str = typer.Argument(..., help="Run id (see `bops runs`)."),
          db: Optional[str] = DbOption) -> None:
    """Print one run's trace as a tree."""
    from bops.trace import load_spans, render_tree

    spans = load_spans(_store(db), run_id)
    if not spans:
        typer.echo(f"no spans for run {run_id}", err=True)
        raise typer.Exit(1)
    typer.echo(render_tree(spans))


if __name__ == "__main__":
    app()
