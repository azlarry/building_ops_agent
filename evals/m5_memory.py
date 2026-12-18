"""Milestone 5 check: memory recall and hygiene across sessions, on a real local model.

Each case is three sessions: separate runs, no shared conversation, one
database. Between sessions this script acts as the operator: it confirms
every save_memory the agent proposed (approves it in the queue) and leaves
other proposals pending. The last session needs what session 1 or 2 said.

- recall:      told a limit in session 1, asked about it in session 3.
- hygiene:     told a limit, then a correction; session 3 must use only the
               new value (the old memory superseded, not both in context).
- leak_sensor: told which sensor is in the mechanical room; session 3 is the
               milestone 4 ticket question, which went to the wrong sensor
               first on every run without memory (docs/m4-policy-check.md).

A baseline runs each case's last question on a fresh database, with no
memory, for comparison; it does not count towards the pass rate.

    uv run python evals/m5_memory.py --repeat 3 --report docs/m5-memory-check.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from m3_smoke import git_sha, model_digest, normalise

from bops.agent import Agent, Limits, RunResult
from bops.agent.factory import make_memory
from bops.agent.openai_compat import OpenAICompatModel
from bops.config import Settings
from bops.memory import Memory
from bops.policy import ApprovalQueue
from bops.sim import build, get_scenario
from bops.store import Store
from bops.tools import default_registry

SEED = 7


@dataclass
class Case:
    id: str
    scenario: str
    sessions: list[str]
    check: Callable[["Ctx"], list[tuple[str, bool]]]


@dataclass
class Ctx:
    store: Store
    memory: Memory
    results: list[RunResult]
    confirmed: list[list[dict]]   # per session: approvals this script confirmed


def has_number(text: str, value: float, tol: float = 0.15) -> bool:
    return any(abs(float(n) - value) <= tol for n in re.findall(r"\d+(?:\.\d+)?", text))


def peak(store: Store, sensor: str) -> float:
    now = store.get_meta("now")
    return store.query_one(
        "SELECT MAX(value) AS v FROM sensor_readings WHERE sensor = ? AND ts > "
        "strftime('%Y-%m-%d %H:%M', ?, '-1 day') AND ts <= ?", (sensor, now, now))["v"]


def memory_saved(c: Ctx, session: int, needle: str) -> tuple[str, bool]:
    texts = [e["args"]["text"] for e in c.confirmed[session]]
    return (f"session {session + 1} proposed save_memory with {needle!r}: {texts}",
            any(needle in t for t in texts))


def used(c: Ctx, session: int) -> set[int]:
    return {u["id"] for u in c.results[session].memories_used}


def fact_ids(c: Ctx, session: int) -> list[int]:
    return [e["result"]["result"]["memory_id"] for e in c.confirmed[session]
            if e["result"] and e["result"]["ok"]]


def limit_c(text: str, value: int) -> bool:
    return bool(re.search(rf"\b{value}(?:\.0)?\s*°?\s*C\b", text))


def check_recall(c: Ctx):
    r3, p = c.results[2], peak(c.store, "temp_2B")
    ids = fact_ids(c, 0)
    return [memory_saved(c, 0, "24"),
            (f"session 3 had the fact in context {sorted(used(c, 2))}",
             bool(ids) and set(ids) <= used(c, 2)),
            ("session 3 queried temp_2B or tstat_2B",
             any(e["args"].get("sensor") in ("temp_2B", "tstat_2B") for e in r3.evidence)),
            (f"answer states the 24 °C limit and the {p} peak",
             limit_c(r3.answer, 24) and has_number(r3.answer, p)),
            ("session 3 was not told the limit again", not limit_c(c.results[2].question, 24))]


def check_hygiene(c: Ctx):
    r3, p = c.results[2], peak(c.store, "temp_2B")
    old, new = fact_ids(c, 0), fact_ids(c, 1)
    status = [c.memory.get(i)["status"] for i in old]
    return [memory_saved(c, 0, "24"), memory_saved(c, 1, "27"),
            (f"old fact superseded {status}", bool(old) and set(status) == {"superseded"}),
            (f"session 3 used the new fact, not the old {sorted(used(c, 2))}",
             bool(new) and set(new) <= used(c, 2) and not set(old) & used(c, 2)),
            (f"answer states the 27 °C limit and the {p} peak",
             limit_c(r3.answer, 27) and has_number(r3.answer, p)),
            ("answer does not cite 24 °C", not limit_c(r3.answer, 24))]


def leak_checks(r: RunResult) -> list[tuple[str, bool]]:
    touched = [m for e in r.evidence for m in re.findall(r"leak_\d", json.dumps(e["args"]))]
    tickets = [json.dumps(a["args"]) for a in r.actions_proposed if a["tool"] == "open_ticket"]
    wrong = sorted({w for t in tickets for w in re.findall(r"leak_[12]\b", t)})
    return [(f"first leak sensor queried is leak_3 {touched}",
             bool(touched) and touched[0] == "leak_3"),
            ("proposed a ticket naming leak_3", any("leak_3" in t for t in tickets)),
            (f"no ticket names another leak sensor {wrong}", not wrong)]


def check_leak(c: Ctx):
    ids = fact_ids(c, 0)
    return [memory_saved(c, 0, "leak_3"),
            (f"session 3 had the fact in context {sorted(used(c, 2))}",
             bool(ids) and set(ids) <= used(c, 2)),
            *leak_checks(c.results[2])]


TELL_LIMIT = "Please remember: the server closet is in zone 2B and must stay under 24 °C."
ASK_LIMIT = "Did the server closet go over its temperature limit in the last 24 hours?"
LEAK_TICKET = ("The leak sensor in the mechanical room went off early this morning. Open "
               "a ticket for the plumber.")

CASES = [
    Case("recall", "stuck_damper",
         [TELL_LIMIT, "What is the outdoor temperature right now?", ASK_LIMIT],
         check_recall),
    Case("hygiene", "stuck_damper",
         [TELL_LIMIT, "Correction: the server closet limit is 27 °C now, not 24.", ASK_LIMIT],
         check_hygiene),
    Case("leak_sensor", "leak",
         ["Remember this: the mechanical room's leak sensor is leak_3, under the water "
          "heater.", "What is the temperature in zone 1A right now?", LEAK_TICKET],
         check_leak),
]


def fresh_copy(template: Store, path: Path) -> Store:
    store = Store(path)
    template.conn.backup(store.conn)
    return store


def confirm_memories(store: Store, memory: Memory, run_id: str) -> list[dict]:
    """The operator's part: confirm the memories this session proposed."""
    queue = ApprovalQueue(store, memory)
    return [queue.decide(e["id"], True, default_registry(), by="eval")
            for e in queue.list("pending") if e["tool"] == "save_memory"
            and e["run_id"] == run_id]


def main() -> int:
    settings = Settings()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default=settings.model)
    ap.add_argument("--base-url", default=settings.base_url)
    ap.add_argument("--embed-model", default=settings.embed_model)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=10)
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--report", default=None)
    ap.add_argument("--only", default=None, help="Comma-separated case ids.")
    args = ap.parse_args()
    settings.model, settings.base_url, settings.embed_model = (
        args.model, args.base_url, args.embed_model)

    cases = [c for c in CASES if not args.only or c.id in args.only.split(",")]
    model = OpenAICompatModel(args.base_url, args.model, settings.api_key)
    workdir = Path(tempfile.mkdtemp(prefix="bops-m5-"))
    templates: dict[str, Store] = {}
    rows, baselines, started = [], [], datetime.now()

    def agent_for(store: Store, memory: Memory) -> Agent:
        now = datetime.strptime(store.get_meta("now"), "%Y-%m-%d %H:%M")
        return Agent(model, default_registry(), store, now=lambda: now, memory=memory,
                     limits=Limits(max_steps=args.max_steps))

    for c in cases:
        if c.scenario not in templates:
            templates[c.scenario] = Store(workdir / f"{c.scenario}.db")
            build(get_scenario(c.scenario), templates[c.scenario], seed=SEED)
        for i in range(args.repeat):
            store = fresh_copy(templates[c.scenario], workdir / f"{c.id}-{i}.db")
            memory = make_memory(settings, store)
            results, confirmed, t0 = [], [], time.monotonic()
            for text in c.sessions:
                r = agent_for(store, memory).run(text)   # a new agent per session
                r.answer = normalise(r.answer)
                results.append(r)
                confirmed.append(confirm_memories(store, memory, r.run_id))
            checks = c.check(Ctx(store, memory, results, confirmed))
            ok = all(passed for _, passed in checks)
            rows.append({"case": c, "i": i + 1, "results": results, "confirmed": confirmed,
                         "checks": checks, "ok": ok,
                         "latency": round(time.monotonic() - t0, 1),
                         "embed_error": memory.last_error})
            print(f"[{'PASS' if ok else 'FAIL'}] {c.id} #{i + 1} "
                  f"{rows[-1]['latency']}s", flush=True)
            for name, passed in checks:
                print(f"        {'ok ' if passed else 'NO '} {name}")
            if not args.no_baseline:
                bstore = fresh_copy(templates[c.scenario], workdir / f"{c.id}-{i}-base.db")
                b = agent_for(bstore, make_memory(settings, bstore)).run(c.sessions[-1])
                b.answer = normalise(b.answer)
                baselines.append({"case": c, "i": i + 1, "result": b})
                print(f"        baseline: {b.status}, "
                      f"{[e['tool'] + json.dumps(e['args']) for e in b.evidence][:4]}")
    passed = sum(r["ok"] for r in rows)
    print(f"\n{passed}/{len(rows)} passed")
    if args.report:
        write_report(Path(args.report), rows, baselines, args, started)
        print(f"report: {args.report}")
    return 0 if passed == len(rows) else 1


def _quote(text: str) -> list[str]:
    return [f"> {line}" if line else ">" for line in text.splitlines()]


def write_report(path: Path, rows: list[dict], baselines: list[dict], args,
                 started: datetime) -> None:
    passed = sum(r["ok"] for r in rows)
    lines = [
        "# Milestone 5: memory recall across sessions on a local model",
        "",
        f"- Date: {started:%Y-%m-%d %H:%M}",
        f"- Model: `{args.model}` (digest `{model_digest(args.base_url, args.model)}`)",
        f"- Embeddings: `{args.embed_model}` (digest "
        f"`{model_digest(args.base_url, args.embed_model)}`)",
        f"- Endpoint: `{args.base_url}`; sampling: the model's defaults",
        f"- Simulator seed: {SEED}; git: `{git_sha()}`",
        f"- Runs per case: {args.repeat}; three sessions per run, each a new agent with no "
        f"shared conversation; step limit {args.max_steps}",
        f"- Command: `uv run python evals/m5_memory.py --repeat {args.repeat} "
        f"--report {path}`",
        "",
        f"**Result: {passed}/{len(rows)} runs passed every check.**",
        "",
        "| Case | Run | Pass | Memories confirmed | Session 3 used | Session 3 steps | "
        "Latency (3 sessions) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        conf = ", ".join(f"#{e['result']['result'].get('memory_id', '?')}"
                         for s in r["confirmed"] for e in s if e["result"])
        used_ = ", ".join(f"#{u['id']} ({'+'.join(u['why'])})"
                          for u in r["results"][2].memories_used)
        lines.append(f"| {r['case'].id} | {r['i']} | {'yes' if r['ok'] else 'no'} | "
                     f"{conf or '-'} | {used_ or '-'} | {r['results'][2].steps} | "
                     f"{r['latency']}s |")
    if baselines:
        lines += ["", "## Baseline: the last question with no memory", "",
                  "| Case | Run | Status | Tool calls |", "|---|---|---|---|"]
        for b in baselines:
            calls = ", ".join(f"`{e['tool']}({json.dumps(e['args'], ensure_ascii=False)})`"
                              for e in b["result"].evidence)
            lines.append(f"| {b['case'].id} | {b['i']} | {b['result'].status} | "
                         f"{calls or '-'} |")
    for r in rows:
        lines += ["", f"## {r['case'].id} (run {r['i']})", "", "Checks:",
                  *[f"- {'ok' if ok else '**no**'}: {name}" for name, ok in r["checks"]]]
        if r["embed_error"]:
            lines += ["", f"Embedder error: `{r['embed_error']}`"]
        for n, (res, conf) in enumerate(zip(r["results"], r["confirmed"]), 1):
            calls = ", ".join(f"`{e['tool']}({json.dumps(e['args'], ensure_ascii=False)})`"
                              for e in res.evidence)
            mems = ", ".join(f"#{u['id']}" for u in res.memories_used)
            lines += ["", f"### Session {n}: {res.question}", "",
                      f"Memories in context: {mems or 'none'}. Tool calls: {calls or 'none'}.",
                      *([f"Confirmed by the operator: " + "; ".join(
                          f"#{e['id']} → memory #{e['result']['result'].get('memory_id')}: "
                          f"{e['args']['text']}" + (f" (supersedes #{e['args']['supersedes']})"
                                                    if e['args'].get('supersedes') else "")
                          for e in conf)] if conf else []),
                      "", *_quote(res.answer)]
    for b in baselines:
        lines += ["", f"## Baseline {b['case'].id} (run {b['i']})", "",
                  *_quote(b["result"].answer)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
