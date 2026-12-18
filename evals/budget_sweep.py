"""Milestone 6 check: how answers change as the context budget shrinks.

Runs the five milestone 3 questions and one memory question at each budget,
each run on a fresh copy of its scenario, and reads every model call's
context manifest back from the trace: estimated vs real prompt tokens, steps
digested or dropped, memories left out. Writes a Markdown report and a CSV
(the CSV feeds milestone 8's chart).

The memory question ("recall") is asked with 31 confirmed facts about the
server closet in memory: the one it needs and 30 distractors, so the pinned
memory share has to choose.

    uv run python evals/budget_sweep.py --budgets 3000,4000,6000,8000,12000 \\
        --repeat 2 --report docs/m6-budget-sweep.md
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from m3_smoke import QUESTIONS, Check, git_sha, model_digest, normalise, summarise
from m5_memory import has_number, limit_c
from m5_memory import peak as peak_24h

from bops.agent import Agent, Limits, RunResult
from bops.agent.factory import make_memory
from bops.agent.openai_compat import OpenAICompatModel
from bops.config import Settings
from bops.context import Budget
from bops.memory import Memory
from bops.sim import build, get_scenario
from bops.store import Store
from bops.tools import default_registry
from bops.trace import load_spans

SEED = 7
LIMIT_FACT = "The server closet must stay under 24 °C."
DISTRACTORS = [
    "The server closet door code changes on the first of each month.",
    "The server closet has a UPS that lasts about 20 minutes.",
    "The server closet key is kept at reception.",
    "The server closet network switch was replaced in January.",
    "The server closet smoke detector is tested every quarter.",
    "Cleaners do not enter the server closet.",
    "The server closet light is on a motion sensor.",
    "The server closet patch panel labels follow the floor plan.",
    "The server closet backup tapes go offsite on Fridays.",
    "The server closet ceiling tile near the door is loose.",
]


@dataclass
class Case:
    id: str
    scenario: str
    text: str
    truth: Callable[[Store, datetime], dict]
    check: Callable[[RunResult, dict], Check]
    setup: Callable[[Store, Memory, datetime], None] | None = None


def seed_memories(store: Store, memory: Memory, now: datetime) -> None:
    memory.add(LIMIT_FACT, "fact", now=now, source="operator", confirmed=True,
               entities=["server_closet", "zone_2B"])
    for i in range(30):
        text = DISTRACTORS[i % len(DISTRACTORS)]
        if i >= len(DISTRACTORS):
            text = text.rstrip(".") + f" (note {i})."
        memory.add(text, "fact", now=now, source="operator", confirmed=True,
                   entities=["server_closet"])


def truth_recall(store: Store, now: datetime) -> dict:
    return {"peak": peak_24h(store, "temp_2B")}


def check_recall(r: RunResult, t: dict) -> Check:
    return summarise([
        (limit_c(r.answer, 24), "answer states the 24 °C limit"),
        (has_number(r.answer, t["peak"]), f"answer has the {t['peak']} peak"),
    ])


CASES = [Case(q.id, q.scenario, q.text, q.truth, q.check) for q in QUESTIONS] + [
    Case("recall", "stuck_damper",
         "Did the server closet go over its temperature limit in the last 24 hours?",
         truth_recall, check_recall, seed_memories)]


def manifest_stats(store: Store, run_id: str) -> dict:
    calls = [s for s in load_spans(store, run_id) if s.kind == "model_call"]
    ctx = next((s for s in load_spans(store, run_id) if s.kind == "context"), None)
    est = [s.attrs["manifest"]["estimated"] for s in calls if "manifest" in s.attrs]
    real = [(s.attrs.get("tokens") or {}).get("prompt_tokens", 0) for s in calls]
    pairs = [(e, r) for e, r in zip(est, real) if r]
    steps = [s.attrs["manifest"]["steps"] for s in calls if "manifest" in s.attrs]
    return {
        "calls": len(calls),
        "max_real": max(real, default=0),
        "max_est": max(est, default=0),
        "est_error": (sum((e - r) / r for e, r in pairs) / len(pairs)) if pairs else 0.0,
        "digested": max((s["digested"] for s in steps), default=0),
        "dropped": max((s["dropped"] for s in steps), default=0),
        "cut": any(s["newest_cut"] for s in steps),
        "over": sum(s.attrs["manifest"]["over_budget"] for s in calls if "manifest" in s.attrs),
        "fixed": sum(ctx.attrs["sections"].values()) if ctx else 0,
        "memories": len(ctx.attrs["memories"]) if ctx else 0,
        "memory_dropped": sum(d["what"] == "memory" for d in ctx.attrs["dropped"]) if ctx else 0,
    }


def main() -> int:
    settings = Settings()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default=settings.model)
    ap.add_argument("--base-url", default=settings.base_url)
    ap.add_argument("--budgets", default="3000,4000,6000,8000,12000")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=10)
    ap.add_argument("--report", default=None)
    ap.add_argument("--csv", default=None, help="Default: the report path with .csv.")
    ap.add_argument("--only", default=None, help="Comma-separated case ids.")
    args = ap.parse_args()
    settings.model, settings.base_url = args.model, args.base_url
    budgets = [int(b) for b in args.budgets.split(",")]
    cases = [c for c in CASES if not args.only or c.id in args.only.split(",")]

    model = OpenAICompatModel(args.base_url, args.model, settings.api_key)
    workdir = Path(tempfile.mkdtemp(prefix="bops-m6-"))
    templates: dict[str, Store] = {}
    rows, started, n = [], datetime.now(), 0
    for budget in budgets:
        for c in cases:
            if c.scenario not in templates:
                templates[c.scenario] = Store(workdir / f"{c.scenario}.db")
                build(get_scenario(c.scenario), templates[c.scenario], seed=SEED)
            for i in range(args.repeat):
                n += 1
                store = Store(workdir / f"run-{n}.db")
                templates[c.scenario].conn.backup(store.conn)
                now = datetime.strptime(store.get_meta("now"), "%Y-%m-%d %H:%M")
                memory = make_memory(settings, store)
                if c.setup:
                    c.setup(store, memory, now)
                truth = c.truth(store, now)
                agent = Agent(model, default_registry(), store, now=lambda now=now: now,
                              memory=memory, budget=Budget(total=budget),
                              limits=Limits(max_steps=args.max_steps))
                t0 = time.monotonic()
                result = agent.run(c.text)
                result.answer = normalise(result.answer)
                check = c.check(result, truth)
                stats = manifest_stats(store, result.run_id)
                rows.append({"budget": budget, "case": c.id, "i": i + 1, "ok": check.ok,
                             "status": result.status, "stop": result.stop_reason,
                             "steps": result.steps,
                             "prompt_tokens": result.usage.get("prompt_tokens", 0),
                             "latency": round(time.monotonic() - t0, 1), **stats,
                             "notes": check.notes, "answer": result.answer,
                             "calls": [f"{e['tool']}({json.dumps(e['args'])})"
                                       for e in result.evidence]})
                r = rows[-1]
                print(f"[{'PASS' if check.ok else 'FAIL'}] budget={budget} {c.id} "
                      f"#{i + 1} {r['status']} steps={r['steps']} max_prompt={r['max_real']} "
                      f"est_err={r['est_error']:+.0%} digested={r['digested']} "
                      f"dropped={r['dropped']} {r['latency']}s", flush=True)
    for b in budgets:
        sel = [r for r in rows if r["budget"] == b]
        print(f"budget {b}: {sum(r['ok'] for r in sel)}/{len(sel)} passed")
    if args.report:
        write_report(Path(args.report), rows, budgets, cases, args, started)
        csv_path = Path(args.csv or Path(args.report).with_suffix(".csv"))
        with csv_path.open("w", newline="") as f:
            keys = [k for k in rows[0] if k not in ("notes", "answer", "calls")]
            w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"report: {args.report}, csv: {csv_path}")
    return 0


def write_report(path: Path, rows: list[dict], budgets: list[int], cases: list[Case],
                 args, started: datetime) -> None:
    def mean(xs):
        xs = list(xs)
        return sum(xs) / len(xs) if xs else 0

    lines = [
        "# Milestone 6: answers as the context budget shrinks",
        "",
        f"- Date: {started:%Y-%m-%d %H:%M}",
        f"- Model: `{args.model}` (digest `{model_digest(args.base_url, args.model)}`), "
        "context window 16K; sampling: the model's defaults",
        f"- Embeddings: `{Settings().embed_model}`; simulator seed {SEED}; git `{git_sha()}`",
        f"- Budgets (estimated prompt tokens per model call): {', '.join(map(str, budgets))}; "
        f"runs per case and budget: {args.repeat}; step limit {args.max_steps}",
        f"- Command: `uv run python evals/budget_sweep.py --budgets {args.budgets} "
        f"--repeat {args.repeat} --report {path}`",
        "",
        "## Pass rate by budget",
        "",
        "| Budget | " + " | ".join(c.id for c in cases) + " | All | Max prompt (real) | "
        "Estimate error | Runs that digested / dropped steps | Memories kept (recall) |",
        "|---|" + "---|" * len(cases) + "---|---|---|---|---|",
    ]
    for b in budgets:
        sel = [r for r in rows if r["budget"] == b]
        per = []
        for c in cases:
            cs = [r for r in sel if r["case"] == c.id]
            per.append(f"{sum(r['ok'] for r in cs)}/{len(cs)}")
        rec = [r for r in sel if r["case"] == "recall"]
        lines.append(
            f"| {b} | " + " | ".join(per) + f" | **{sum(r['ok'] for r in sel)}/{len(sel)}** | "
            f"{max(r['max_real'] for r in sel)} | {mean(r['est_error'] for r in sel):+.0%} | "
            f"{sum(r['digested'] > 0 for r in sel)} / {sum(r['dropped'] > 0 for r in sel)} | "
            f"{mean(r['memories'] for r in rec):.0f} of 31 |")
    lines += ["", "Estimate error: mean of (estimated - real) / real over every model call; "
              "positive means the builder over-estimates, which keeps calls under budget.", "",
              "## Every run", "",
              "| Budget | Case | Run | Pass | Status | Steps | Max prompt | Digested | Dropped "
              "| Cut | Over budget | Latency |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['budget']} | {r['case']} | {r['i']} | {'yes' if r['ok'] else 'no'} "
                     f"| {r['status']} | {r['steps']} | {r['max_real']} | {r['digested']} | "
                     f"{r['dropped']} | {'yes' if r['cut'] else ''} | {r['over'] or ''} | "
                     f"{r['latency']}s |")
    lines += ["", "## Failed runs", ""]
    for r in rows:
        if r["ok"]:
            continue
        lines += [f"### budget {r['budget']}, {r['case']} (run {r['i']})", "",
                  *[f"- {n}" for n in r["notes"]], "",
                  f"Tool calls: {', '.join(f'`{c}`' for c in r['calls']) or 'none'}", "",
                  *[f"> {ln}" if ln else ">" for ln in r["answer"].splitlines()], ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
