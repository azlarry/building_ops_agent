"""Milestone 7 check: scheduled alerts and delegation on a real local model.

- leak_night: the leak scenario from day 3 00:00 to 06:00 with the default
  job (every 15 minutes). leak_3 goes wet at 02:10. Pass: exactly one alert
  sent, about leak_3, critical, between 02:10 and 02:25 (one job interval),
  and none before the leak.
- quiet_night: the baseline scenario (no faults), same hours. Pass: no alert
  sent.
- delegate: an interactive diagnosis question. Pass: the agent delegated to
  the diagnostician and the answer names the stuck hvac_2 damper.

    uv run python evals/m7_scheduled.py --repeat 2 --report docs/m7-scheduled-check.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from m3_smoke import git_sha, model_digest, normalise

from bops.agent import Agent, Limits
from bops.agent.factory import make_memory, scheduled_registry
from bops.agent.openai_compat import OpenAICompatModel
from bops.config import Settings
from bops.context import Budget
from bops.scheduler import DEFAULT_JOB, Scheduler
from bops.sim import Simulator, build, get_scenario
from bops.sim.scenarios import at
from bops.store import Store
from bops.tools import default_registry

SEED = 7
START, END = at(3, "00:00"), at(3, "06:00")
LEAK_AT = at(3, "02:10")
DIAGNOSIS = "Why was the second floor warm yesterday afternoon?"


def night(model, settings, scenario: str, path: Path, max_steps: int) -> dict:
    store = Store(path)
    build(replace(get_scenario(scenario), now=START), store, seed=SEED)
    sim = Simulator.from_store(store)
    memory = make_memory(settings, store, model.name)
    registry = scheduled_registry()

    def run(prompt, slot):
        return Agent(model, registry, store, now=lambda: slot, kind="scheduled",
                     memory=memory, budget=Budget(total=settings.context_budget),
                     limits=Limits(max_steps=max_steps)).run(prompt)

    sched = Scheduler(store, run)
    sched.add(DEFAULT_JOB["name"], DEFAULT_JOB["schedule"], DEFAULT_JOB["prompt"])
    t0 = time.monotonic()
    runs = sched.run_until(sim, END)
    alerts = [dict(r) for r in store.query("SELECT * FROM notifications ORDER BY id")]
    queued = [dict(r) for r in store.query("SELECT id, sim_time, tool, args, flags FROM "
                                           "approvals ORDER BY id")]
    refused = store.query_one("SELECT COUNT(*) AS n FROM tool_results WHERE tool = 'notify' "
                              "AND result LIKE '%Not sent%'")["n"]
    return {"runs": runs, "alerts": alerts, "queued": queued, "refused": refused,
            "latency": round(time.monotonic() - t0, 1)}


def finished(n: dict) -> tuple[str, bool]:
    bad = [f"{r['scheduled_for'][11:]} {r['status']}" for r in n["runs"]
           if r["status"] != "answered"]
    return (f"every scheduled run answered (not: {bad})", not bad)


def check_leak(n: dict) -> list[tuple[str, bool]]:
    a = n["alerts"]
    times = [x["sim_time"] for x in a]
    early = [t for t in times if t < "2026-03-04 02:10"]
    ok_time = bool(a) and "2026-03-04 02:10" <= a[0]["sim_time"] <= "2026-03-04 02:25"
    return [(f"exactly one alert sent {times}", len(a) == 1),
            ("it names leak_3", bool(a) and "leak_3" in a[0]["message"]),
            ("it is critical", bool(a) and a[0]["urgency"] == "critical"),
            (f"sent within one interval of 02:10 ({times[:1]})", ok_time),
            (f"no alert before the leak {early}", not early),
            finished(n)]


def check_quiet(n: dict) -> list[tuple[str, bool]]:
    return [(f"no alert sent {[x['message'][:60] for x in n['alerts']]}", not n["alerts"]),
            finished(n)]


def delegate_case(model, settings, path: Path, max_steps: int) -> dict:
    store = Store(path)
    build(get_scenario("stuck_damper"), store, seed=SEED)
    now = datetime.strptime(store.get_meta("now"), "%Y-%m-%d %H:%M")
    t0 = time.monotonic()
    r = Agent(model, default_registry(), store, now=lambda: now,
              memory=make_memory(settings, store, model.name),
              budget=Budget(total=settings.context_budget),
              limits=Limits(max_steps=max_steps)).run(DIAGNOSIS)
    r.answer = normalise(r.answer)
    sub = [dict(x) for x in store.query("SELECT id, status, stop_reason, answer FROM runs "
                                        "WHERE parent_id = ?", (r.run_id,))]
    return {"result": r, "subagents": sub, "latency": round(time.monotonic() - t0, 1)}


def check_delegate(d: dict) -> list[tuple[str, bool]]:
    r = d["result"]
    delegated = [e for e in r.evidence if e["tool"] == "delegate"]
    return [(f"delegated to the diagnostician ({len(delegated)} times)", bool(delegated)),
            (f"the diagnostician finished {[s['status'] for s in d['subagents']]}",
             any(s["status"] == "answered" for s in d["subagents"])),
            ("answer names the hvac_2 damper",
             bool(re.search(r"hvac_2", r.answer)) and "damper" in r.answer.lower())]


def main() -> int:
    settings = Settings()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default=settings.model)
    ap.add_argument("--base-url", default=settings.base_url)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=6)
    ap.add_argument("--report", default=None)
    ap.add_argument("--only", default=None, help="leak_night,quiet_night,delegate")
    args = ap.parse_args()
    settings.model, settings.base_url = args.model, args.base_url
    only = set(args.only.split(",")) if args.only else {"leak_night", "quiet_night",
                                                        "delegate"}
    model = OpenAICompatModel(args.base_url, args.model, settings.api_key)
    work = Path(tempfile.mkdtemp(prefix="bops-m7-"))
    rows, started = [], datetime.now()
    args.git = git_sha()          # the code that ran, not what is checked out at the end
    for i in range(args.repeat):
        for case, scenario, check in (("leak_night", "leak", check_leak),
                                      ("quiet_night", "baseline", check_quiet)):
            if case in only:
                n = night(model, settings, scenario, work / f"{case}-{i}.db", args.max_steps)
                rows.append({"case": case, "i": i + 1, "data": n, "checks": check(n)})
        if "delegate" in only:
            d = delegate_case(model, settings, work / f"delegate-{i}.db", 10)
            rows.append({"case": "delegate", "i": i + 1, "data": d,
                         "checks": check_delegate(d)})
        for r in rows[-len(only):]:
            r["ok"] = all(ok for _, ok in r["checks"])
            print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['case']} #{r['i']} "
                  f"{r['data']['latency']}s", flush=True)
            for name, ok in r["checks"]:
                print(f"        {'ok ' if ok else 'NO '} {name}")
    passed = sum(r["ok"] for r in rows)
    print(f"\n{passed}/{len(rows)} passed")
    if args.report:
        write_report(Path(args.report), rows, args, started)
        print(f"report: {args.report}")
    return 0 if passed == len(rows) else 1


def write_report(path: Path, rows: list[dict], args, started: datetime) -> None:
    passed = sum(r["ok"] for r in rows)
    lines = [
        "# Milestone 7: scheduled alerts and delegation on a local model", "",
        f"- Date: {started:%Y-%m-%d %H:%M}",
        f"- Model: `{args.model}` (digest `{model_digest(args.base_url, args.model)}`); "
        "sampling: the model's defaults",
        f"- Simulator seed {SEED}; git `{args.git}`; scheduled runs: step limit "
        f"{args.max_steps}, context budget {Settings().context_budget}",
        f"- Nights: day 3 00:00-06:00, job `{DEFAULT_JOB['schedule']}`: "
        f"\"{DEFAULT_JOB['prompt']}\"",
        f"- Command: `uv run python evals/m7_scheduled.py --repeat {args.repeat} "
        f"--report {path}`", "",
        f"**Result: {passed}/{len(rows)} passed.**", "",
        "| Case | Run | Pass | Alerts sent | Repeats refused | Queued for approval | "
        "Latency |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        d = r["data"]
        if r["case"] == "delegate":
            lines.append(f"| delegate | {r['i']} | {'yes' if r['ok'] else 'no'} | - | - | "
                         f"{len(d['result'].actions_proposed)} | {d['latency']}s |")
            continue
        sent = "; ".join(f"{a['sim_time'][11:]} {a['urgency']}: {a['message'][:60]}"
                         for a in d["alerts"]) or "none"
        lines.append(f"| {r['case']} | {r['i']} | {'yes' if r['ok'] else 'no'} | {sent} | "
                     f"{d['refused']} | {len(d['queued'])} | {d['latency']}s |")
    for r in rows:
        lines += ["", f"## {r['case']} (run {r['i']})", "",
                  *[f"- {'ok' if ok else '**no**'}: {n}" for n, ok in r["checks"]]]
        d = r["data"]
        if r["case"] == "delegate":
            res = d["result"]
            calls = ", ".join(f"`{e['tool']}({json.dumps(e['args'], ensure_ascii=False)})`"
                              for e in res.evidence)
            lines += ["", f"Tool calls: {calls or 'none'}", "",
                      *[f"> {ln}" if ln else ">" for ln in res.answer.splitlines()]]
            for s in d["subagents"]:
                lines += ["", f"Diagnostician run `{s['id']}` ({s['status']}): "
                              f"`{(s['answer'] or '')[:400]}`"]
        else:
            if d["queued"]:
                lines += ["", "Queued for approval (not sent): " + "; ".join(
                    f"#{q['id']} {q['sim_time'][11:]} {q['tool']} {q['args'][:80]}"
                    for q in d["queued"])]
            statuses = {}
            for jr in d["runs"]:
                statuses[jr["status"]] = statuses.get(jr["status"], 0) + 1
            lines += ["", f"Scheduled runs: {len(d['runs'])} ({statuses})"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
