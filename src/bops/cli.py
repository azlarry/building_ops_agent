"""Command-line interface (Typer)."""

from __future__ import annotations

from typing import Optional

import typer

from bops import __version__
from bops.config import Settings

app = typer.Typer(help="Building operations agent.", no_args_is_help=True)
sim_app = typer.Typer(help="Simulator: build a scenario, show its state.", no_args_is_help=True)
app.add_typer(sim_app, name="sim")
approvals_app = typer.Typer(help="Approval queue: writes the agent proposed, waiting for "
                                 "the operator.", no_args_is_help=True)
app.add_typer(approvals_app, name="approvals")
memory_app = typer.Typer(help="Memory: facts, preferences and episodes, with provenance.",
                         no_args_is_help=True)
app.add_typer(memory_app, name="memory")
jobs_app = typer.Typer(help="Scheduled jobs: checks the agent runs on a schedule, in "
                            "simulated time.", no_args_is_help=True)
app.add_typer(jobs_app, name="jobs")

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


@sim_app.command("advance")
def sim_advance(
    minutes: int = typer.Argument(..., help="Simulated minutes to advance."),
    run_jobs: bool = typer.Option(True, help="Run scheduled jobs at each due slot on "
                                             "the way (needs the model server)."),
    db: Optional[str] = DbOption,
) -> None:
    """Advance the simulation, running due jobs slot by slot."""
    from datetime import timedelta

    from bops.agent.factory import make_scheduler
    from bops.sim import Simulator, fmt

    settings = _settings(db)
    store = _store(settings.db)
    _sim_now(store)
    sim = Simulator.from_store(store)
    sim.sync_controls()
    end = sim.now + timedelta(minutes=minutes)
    done = []
    if run_jobs:
        sched = make_scheduler(settings, store, trace_dir=_trace_dir(store.path))
        done = sched.run_until(sim, end)
    else:
        sim.run_until(end)
    for jr in done:
        typer.echo(f"{jr['scheduled_for']}  job #{jr['job_id']}  {jr['status']:13} "
                   f"alerts={jr['alerts']}  run {jr['run_id'] or '-'}"
                   + (f"  error: {jr['error']}" if jr["error"] else ""))
    typer.echo(f"now {fmt(sim.now)} ({len(done)} job runs)")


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
    budget: Optional[int] = typer.Option(None, help="Context budget, estimated tokens per "
                                                    "model call (default: $BOPS_CONTEXT_BUDGET "
                                                    "or 6000)."),
) -> None:
    """Ask the agent a question about the simulated building."""
    import json

    from bops.agent import Limits
    from bops.agent.factory import make_agent

    settings = _settings(db, model, base_url)
    settings.context_budget = budget or settings.context_budget
    store = _store(settings.db)
    _sim_now(store)
    agent = make_agent(settings, store, limits=Limits(max_steps=max_steps, timeout_s=timeout),
                       trace_dir=_trace_dir(store.path))
    result = None
    for ev in agent.iter_run(question):
        d = ev.data
        if ev.type == "run_started":
            typer.echo(f"run {d['run_id']}  model={d['model']}  sim time {d['sim_time']}")
        elif ev.type == "memory":
            for h in d["hits"]:
                typer.echo(f"  memory #{h['id']} {h['kind']} ({', '.join(h['why'])}): "
                           f"{h['text'][:100]}")
        elif ev.type == "model_reply" and reasoning and d.get("reasoning"):
            typer.echo(f"  thinking: {d['reasoning'][:400]}")
        elif ev.type == "tool_call":
            typer.echo(f"  -> {d['name']} {json.dumps(d['args'], ensure_ascii=False)}")
        elif ev.type == "policy":
            if d["decision"] == "queue" and d["ok"]:
                why = list(dict.fromkeys([d["rule"], *d["flags"]]))
                typer.echo(f"  !! queued for approval as #{d['approval_id']} "
                           f"({', '.join(why)})")
            elif d["decision"] == "run":
                typer.echo(f"  !! allowed without approval ({d['rule']})")
        elif ev.type == "guard":
            for f in d["findings"]:
                typer.echo(f"  !! suspicious text in {d['tool']} {f['where']}: "
                           f"{', '.join(f['matched'])}")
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
    for a in result.actions_proposed:
        typer.echo(f"waiting for approval: #{a['approval_id']} {a['tool']}  "
                   f"(bops approvals show {a['approval_id']})")
    raise typer.Exit(1 if result.stop_reason == "model_error" else 0)


@app.command()
def mcp(db: Optional[str] = DbOption) -> None:
    """Serve the tools over MCP on stdin/stdout, for an outside client.

    Reads run; writes are queued for approval and never run here."""
    from bops.agent.factory import make_memory
    from bops.tools.mcp import McpServer

    settings = _settings(db)
    store = _store(settings.db)
    _sim_now(store)
    McpServer(store, memory=make_memory(settings, store)).serve()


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
    """Call a read tool directly, outside the agent, and print its JSON result.
    Write tools are refused: they run only through the approval queue."""
    import json

    from bops.tools import ToolContext, default_registry

    store = _store(db)
    outcome = default_registry().call(tool, json.loads(args),
                                      ToolContext(store, _sim_now(store), "cli"))
    typer.echo(json.dumps(outcome.payload(), indent=2, ensure_ascii=False))
    raise typer.Exit(0 if outcome.ok else 1)


def _approval_line(e: dict) -> str:
    import json

    flags = f"  [{', '.join(e['flags'])}]" if e["flags"] else ""
    return (f"#{e['id']:<4} {e['status']:9} {e['sim_time']}  {e['tool']} "
            f"{json.dumps(e['args'], ensure_ascii=False)}{flags}")


@approvals_app.command("list")
def approvals_list(
    all_: bool = typer.Option(False, "--all", help="Include decided entries."),
    db: Optional[str] = DbOption,
) -> None:
    """List pending approvals (or all of them)."""
    from bops.policy import ApprovalQueue

    entries = ApprovalQueue(_store(db)).list(None if all_ else "pending")
    if not entries:
        typer.echo("no approvals" if all_ else "no pending approvals")
    for e in entries:
        typer.echo(_approval_line(e))
        typer.echo(f"      reason: {e['reason'][:150]}")


@approvals_app.command("show")
def approvals_show(approval_id: int, db: Optional[str] = DbOption) -> None:
    """Show one approval: the call, reason, evidence, flags and decision."""
    import json

    from bops.policy import ApprovalQueue

    e = ApprovalQueue(_store(db)).get(approval_id)
    if e is None:
        typer.echo(f"no approval #{approval_id}", err=True)
        raise typer.Exit(1)
    typer.echo(json.dumps(e, indent=2, ensure_ascii=False, default=str))


def _decide(approval_id: int, approve: bool, note: str, by: str, db: Optional[str]) -> None:
    import json

    from bops.agent.factory import make_memory
    from bops.policy import ApprovalError, ApprovalQueue
    from bops.tools import default_registry

    settings = _settings(db)
    store = _store(settings.db)
    try:
        e = ApprovalQueue(store, make_memory(settings, store)).decide(
            approval_id, approve, default_registry(), by=by, note=note)
    except ApprovalError as err:
        typer.echo(str(err), err=True)
        raise typer.Exit(1)
    typer.echo(_approval_line(e))
    if e["result"] is not None:
        res = e["result"]
        typer.echo(f"ran {'ok' if res['ok'] else 'with an error'} at sim time "
                   f"{res['sim_time']}: {json.dumps(res['result'], ensure_ascii=False)}")
        if not res["ok"]:
            raise typer.Exit(1)


@approvals_app.command("approve")
def approvals_approve(
    approval_id: int,
    note: str = typer.Option("", help="Note kept with the decision."),
    by: str = typer.Option("operator", help="Who decided."),
    db: Optional[str] = DbOption,
) -> None:
    """Approve a pending entry and run it (once)."""
    _decide(approval_id, True, note, by, db)


@approvals_app.command("reject")
def approvals_reject(
    approval_id: int,
    note: str = typer.Option("", help="Why; the agent is told."),
    by: str = typer.Option("operator", help="Who decided."),
    db: Optional[str] = DbOption,
) -> None:
    """Reject a pending entry; nothing runs."""
    _decide(approval_id, False, note, by, db)


def _memory(db: Optional[str]):
    from bops.agent.factory import make_memory

    settings = _settings(db)
    store = _store(settings.db)
    return make_memory(settings, store), store


def _memory_line(m: dict) -> str:
    flag = "confirmed" if m["confirmed"] else f"unconfirmed, expires {m['expires_at']}"
    state = "" if m["status"] == "active" else f" [{m['status']}]"
    return (f"#{m['id']:<4} {m['kind']:10} {m['sim_time']}  {m['source']:9} "
            f"({flag}){state}\n      {m['text']}")


@memory_app.command("list")
def memory_list(
    all_: bool = typer.Option(False, "--all", help="Include superseded and expired."),
    kind: Optional[str] = typer.Option(None, help="fact, preference or episode."),
    db: Optional[str] = DbOption,
) -> None:
    """List memories, newest first."""
    mem, _ = _memory(db)
    rows = mem.list(None if all_ else "active", kind)
    if not rows:
        typer.echo("no memories")
    for m in rows:
        typer.echo(_memory_line(m))


@memory_app.command("show")
def memory_show(memory_id: int, db: Optional[str] = DbOption) -> None:
    """Show one memory with its provenance (source, run, approval, use)."""
    import json

    mem, _ = _memory(db)
    m = mem.get(memory_id)
    if m is None:
        typer.echo(f"no memory #{memory_id}", err=True)
        raise typer.Exit(1)
    typer.echo(json.dumps(m, indent=2, ensure_ascii=False))


@memory_app.command("add")
def memory_add(
    text: str = typer.Argument(..., help="The fact or preference, one sentence."),
    kind: str = typer.Option("fact", help="fact or preference."),
    entity: list[str] = typer.Option([], "--entity", help="What it is about (repeatable)."),
    db: Optional[str] = DbOption,
) -> None:
    """Add a confirmed memory as the operator."""
    from bops.memory import MemoryStoreError

    mem, store = _memory(db)
    if kind not in ("fact", "preference"):
        typer.echo("kind must be fact or preference", err=True)
        raise typer.Exit(1)
    try:
        m = mem.add(text, kind, now=_sim_now(store), source="operator", confirmed=True,
                    entities=entity)
    except MemoryStoreError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    typer.echo(_memory_line(m))
    typer.echo(f"      entities: {', '.join(m['entities']) or '-'}")


@memory_app.command("edit")
def memory_edit(memory_id: int, text: str = typer.Argument(..., help="Corrected text."),
                db: Optional[str] = DbOption) -> None:
    """Correct a memory: the new text supersedes the old row, which is kept."""
    from bops.memory import MemoryStoreError

    mem, store = _memory(db)
    try:
        m = mem.edit(memory_id, text, now=_sim_now(store))
    except MemoryStoreError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    typer.echo(f"#{memory_id} superseded by:")
    typer.echo(_memory_line(m))


@memory_app.command("delete")
def memory_delete(memory_id: int, db: Optional[str] = DbOption) -> None:
    """Delete a memory and its entity links."""
    mem, _ = _memory(db)
    if not mem.delete(memory_id):
        typer.echo(f"no memory #{memory_id}", err=True)
        raise typer.Exit(1)
    typer.echo(f"deleted #{memory_id}")


@memory_app.command("search")
def memory_search(query: str, limit: int = typer.Option(5),
                  db: Optional[str] = DbOption) -> None:
    """Retrieve memories as a run would, with the signals that found each."""
    mem, store = _memory(db)
    hits = mem.retrieve(query, _sim_now(store), k=limit)
    if not hits:
        typer.echo("no memories found")
    for h in hits:
        typer.echo(f"{h.score:.4f}  [{', '.join(h.why)}]  " + _memory_line(h.memory))
    if mem.last_error:
        typer.echo(f"(embeddings unavailable: {mem.last_error})", err=True)


def _scheduler(db: Optional[str]):
    from bops.scheduler import Scheduler

    def no_runs(prompt, slot):
        raise RuntimeError("this command does not run jobs")

    return Scheduler(_store(db), no_runs)


@jobs_app.command("add")
def jobs_add(
    name: str = typer.Argument(..., help="A short unique name."),
    schedule: str = typer.Option("every 15m", help='"every 15m", "every 1h" or five cron '
                                                    'fields, e.g. "0 7 * * 1-5".'),
    prompt: Optional[str] = typer.Option(None, help="What the run checks (default: alarms "
                                                    "and comfort range)."),
    db: Optional[str] = DbOption,
) -> None:
    """Add a scheduled job."""
    from bops.scheduler import DEFAULT_JOB, JobError

    try:
        job = _scheduler(db).add(name, schedule, prompt or DEFAULT_JOB["prompt"])
    except JobError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    typer.echo(f"#{job.id} {job.name}  {job.schedule.text}  next {job.next_run_at}")


@jobs_app.command("list")
def jobs_list(db: Optional[str] = DbOption) -> None:
    """List jobs with their next slot."""
    jobs = _scheduler(db).jobs()
    if not jobs:
        typer.echo("no jobs (add one: bops jobs add check)")
    for j in jobs:
        typer.echo(f"#{j.id:<3} {j.name:12} {j.schedule.text:14} "
                   f"{'enabled ' if j.enabled else 'disabled'} next {j.next_run_at or '-'}  "
                   f"last {j.last_run_at or '-'}")
        typer.echo(f"     {j.prompt[:100]}")


@jobs_app.command("runs")
def jobs_runs(limit: int = typer.Option(20), db: Optional[str] = DbOption) -> None:
    """Recent job runs: slot, status, alerts sent, run id (see bops trace)."""
    for jr in _scheduler(db).runs(limit):
        typer.echo(f"{jr['scheduled_for']}  {jr['name']:12} {jr['status']:13} "
                   f"alerts={jr['alerts']}  {jr['run_id'] or '-'}"
                   + (f"  ({jr['error']})" if jr["error"] else ""))


def _job_set(job_id: int, enabled: bool | None, db: Optional[str]) -> None:
    from bops.scheduler import JobError

    sched = _scheduler(db)
    try:
        if enabled is None:
            sched.remove(job_id)
        else:
            sched.set_enabled(job_id, enabled)
    except JobError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    typer.echo(f"job #{job_id} " + ("removed" if enabled is None
                                    else "enabled" if enabled else "disabled"))


@jobs_app.command("enable")
def jobs_enable(job_id: int, db: Optional[str] = DbOption) -> None:
    """Enable a job."""
    _job_set(job_id, True, db)


@jobs_app.command("disable")
def jobs_disable(job_id: int, db: Optional[str] = DbOption) -> None:
    """Disable a job."""
    _job_set(job_id, False, db)


@jobs_app.command("remove")
def jobs_remove(job_id: int, db: Optional[str] = DbOption) -> None:
    """Remove a job and its run history."""
    _job_set(job_id, None, db)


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
          as_json: bool = typer.Option(False, "--json", help="Every span with all its "
                                       "attributes (full context manifests), one per line."),
          db: Optional[str] = DbOption) -> None:
    """Print one run's trace as a tree."""
    import json
    from dataclasses import asdict

    from bops.trace import load_spans, render_tree

    spans = load_spans(_store(db), run_id)
    if not spans:
        typer.echo(f"no spans for run {run_id}", err=True)
        raise typer.Exit(1)
    if as_json:
        for s in spans:
            typer.echo(json.dumps(asdict(s), ensure_ascii=False, default=str))
    else:
        typer.echo(render_tree(spans))


if __name__ == "__main__":
    app()
