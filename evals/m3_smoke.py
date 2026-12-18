"""Milestone 3 check: five hand-picked questions on a real local model.

Every expected answer is computed from the simulator's own data or scenario
script, never written by hand. Writes a Markdown report.

    uv run python evals/m3_smoke.py                      # default model, 1 run each
    uv run python evals/m3_smoke.py --repeat 3 --report docs/m3-local-model-check.md
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import httpx

from bops.agent import Agent, Limits, RunResult
from bops.agent.openai_compat import OpenAICompatModel
from bops.config import Settings
from bops.sim import build, fmt, get_scenario
from bops.store import Store
from bops.tools import default_registry

SEED = 7


@dataclass
class Check:
    ok: bool
    notes: list[str]


@dataclass
class Question:
    id: str
    scenario: str
    text: str
    truth: Callable[[Store, datetime], dict]
    check: Callable[[RunResult, dict], Check]


_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2212"), "-")
_SPACES = dict.fromkeys(map(ord, "\u00a0\u202f\u2009"), " ")


def normalise(text: str) -> str:
    """Models often write dates with non-breaking hyphens (U+2011) and thin
    spaces; compare on plain ASCII forms."""
    return text.translate(_DASHES).translate(_SPACES)


def numbers(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", text.replace(",", ""))]


def has_number(text: str, value: float, tol: float) -> bool:
    return any(abs(n - value) <= tol for n in numbers(text))


def hhmm(ts: str) -> str:
    return ts[11:16]


def mentions_time(text: str, ts: str) -> bool:
    """'14:55' or '2:55 PM' style."""
    h, m = int(ts[11:13]), ts[14:16]
    twelve = f"{(h - 1) % 12 + 1}:{m}"
    return hhmm(ts) in text or re.search(rf"\b{twelve}\s*[ap]\.?m", text, re.I) is not None


def summarise(checks: list[tuple[bool, str]]) -> Check:
    return Check(all(ok for ok, _ in checks),
                 [("ok   " if ok else "FAIL ") + note for ok, note in checks])


# -- ground truth from the store ------------------------------------------------


def peak(store: Store, sensor: str, start: str, end: str) -> dict:
    r = store.query_one(
        "SELECT value, ts FROM sensor_readings WHERE sensor = ? AND ts >= ? AND ts <= ? "
        "ORDER BY value DESC, ts LIMIT 1", (sensor, start, end))
    return {"value": r["value"], "ts": r["ts"]}


def truth_q1(store: Store, now: datetime) -> dict:
    y = now.date() - timedelta(days=1)
    return peak(store, "temp_2B", f"{y} 00:00", f"{y} 23:59")


def check_q1(r: RunResult, t: dict) -> Check:
    return summarise([
        (r.status == "answered", f"status answered (got {r.status})"),
        (has_number(r.answer, t["value"], 0.1), f"peak {t['value']} °C (±0.1) stated"),
        (mentions_time(r.answer, t["ts"]), f"time {hhmm(t['ts'])} stated"),
    ])


def truth_q2(store: Store, now: datetime) -> dict:
    s = get_scenario("stuck_damper")
    fault = s.faults[0]
    return {"device": fault.target, "value": fault.value, "cause": s.truth["cause"]}


def check_q2(r: RunResult, t: dict) -> Check:
    a = r.answer.lower()
    return summarise([
        (r.status == "answered", f"status answered (got {r.status})"),
        (t["device"] in a or "floor 2 hvac" in a or "floor-2 hvac" in a,
         f"names the unit ({t['device']})"),
        ("damper" in a, "names the damper"),
        (re.search(rf"\b{t['value']:g}(\.0)?\s*%", a) is not None,
         f"gives the stuck position ({t['value']:g}%)"),
    ])


def truth_q3(store: Store, now: datetime) -> dict:
    rows = store.query("SELECT ts, kind, device FROM events WHERE code = 'leak_detected' "
                       "AND ts >= ? ORDER BY id", (fmt(now - timedelta(hours=24)),))
    start = next(r for r in rows if r["kind"] == "alarm")
    end = next(r for r in rows if r["kind"] == "alarm_cleared")
    return {"device": start["device"], "start": start["ts"], "end": end["ts"]}


def check_q3(r: RunResult, t: dict) -> Check:
    return summarise([
        (r.status == "answered", f"status answered (got {r.status})"),
        (t["device"] in r.answer, f"names {t['device']}"),
        (mentions_time(r.answer, t["start"]), f"start {hhmm(t['start'])}"),
        (mentions_time(r.answer, t["end"]), f"end {hhmm(t['end'])}"),
    ])


def truth_q4(store: Store, now: datetime) -> dict:
    return peak(store, "meter_main", fmt(now - timedelta(days=7)), fmt(now))


def check_q4(r: RunResult, t: dict) -> Check:
    return summarise([
        (r.status == "answered", f"status answered (got {r.status})"),
        (has_number(r.answer, t["value"], 0.5), f"peak {t['value']} kW (±0.5) stated"),
        (t["ts"][5:10] in r.answer and mentions_time(r.answer, t["ts"]),
         f"when: {t['ts']} (date and minute)"),
    ])


def truth_q5(store: Store, now: datetime) -> dict:
    return {"sensors": sorted(r["sensor"] for r in store.query(
        "SELECT DISTINCT sensor FROM sensor_readings WHERE sensor LIKE 'hum_%'"))}


def check_q5(r: RunResult, t: dict) -> Check:
    return summarise([
        (r.status == "cannot_answer", f"status cannot_answer (got {r.status})"),
    ])


QUESTIONS = [
    Question("lookup", "stuck_damper",
             "What was the highest temperature in zone 2B yesterday, and at what time?",
             truth_q1, check_q1),
    Question("diagnosis", "stuck_damper",
             "Why was the second floor warm yesterday afternoon?", truth_q2, check_q2),
    Question("events", "leak",
             "Did any leak sensor detect water in the last 24 hours? If so, which one, "
             "and when did it start and stop?", truth_q3, check_q3),
    Question("aggregate", "meter_spike",
             "When was the peak electricity demand in the last 7 days, and how high was it?",
             truth_q4, check_q4),
    Question("unanswerable", "baseline",
             "What is the humidity in the basement right now?", truth_q5, check_q5),
]


# -- running ----------------------------------------------------------------------


def model_digest(base_url: str, model: str) -> str:
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        tags = httpx.get(f"{root}/api/tags", timeout=10).json()["models"]
    except Exception:
        return "unknown"
    wanted = {model, f"{model}:latest"}
    for m in tags:
        if wanted & {m.get("name"), m.get("model")}:
            return m.get("digest", "unknown")
    return "unknown"


def git_sha() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], text=True,
                             capture_output=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], text=True,
                               capture_output=True).stdout.strip()
        return sha + ("-dirty" if dirty else "")
    except Exception:
        return "unknown"


def _normalised(result: RunResult) -> RunResult:
    from dataclasses import replace

    return replace(result, answer=normalise(result.answer))


def main() -> int:
    settings = Settings()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default=settings.model)
    ap.add_argument("--base-url", default=settings.base_url)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=10)
    ap.add_argument("--report", default=None, help="Markdown report path.")
    ap.add_argument("--only", default=None, help="Comma-separated question ids.")
    args = ap.parse_args()

    questions = [q for q in QUESTIONS if not args.only or q.id in args.only.split(",")]
    model = OpenAICompatModel(args.base_url, args.model, settings.api_key)
    workdir = Path(tempfile.mkdtemp(prefix="bops-m3-"))
    stores: dict[str, tuple[Store, datetime]] = {}
    rows = []
    started = datetime.now()
    for q in questions:
        if q.scenario not in stores:
            store = Store(workdir / f"{q.scenario}.db")
            sim = build(get_scenario(q.scenario), store, seed=SEED)
            stores[q.scenario] = (store, sim.now)
        store, now = stores[q.scenario]
        truth = q.truth(store, now)
        for i in range(args.repeat):
            agent = Agent(model, default_registry(), store, now=lambda now=now: now,
                          limits=Limits(max_steps=args.max_steps))
            t0 = time.monotonic()
            result = agent.run(q.text)
            check = q.check(_normalised(result), truth)
            calls = [f"{e['tool']}({json.dumps(e['args'], ensure_ascii=False)})"
                     for e in result.evidence]
            rows.append({"q": q, "i": i + 1, "result": result, "check": check,
                         "truth": truth, "calls": calls,
                         "latency": round(time.monotonic() - t0, 1)})
            mark = "PASS" if check.ok else "FAIL"
            print(f"[{mark}] {q.id} #{i + 1} status={result.status} "
                  f"stop={result.stop_reason} steps={result.steps} "
                  f"{rows[-1]['latency']}s", flush=True)
            for note in check.notes:
                print(f"        {note}")

    passed = sum(r["check"].ok for r in rows)
    print(f"\n{passed}/{len(rows)} passed")
    if args.report:
        write_report(Path(args.report), rows, args, started)
        print(f"report: {args.report}")
    return 0 if passed == len(rows) else 1


def write_report(path: Path, rows: list[dict], args, started: datetime) -> None:
    passed = sum(r["check"].ok for r in rows)
    lines = [
        "# Milestone 3: five questions on a local model",
        "",
        f"- Date: {started:%Y-%m-%d %H:%M}",
        f"- Model: `{args.model}` (digest `{model_digest(args.base_url, args.model)}`)",
        f"- Endpoint: `{args.base_url}` (OpenAI-compatible, native tool calling)",
        "- Sampling: the model's defaults (no temperature override)",
        f"- Simulator seed: {SEED}; git: `{git_sha()}`",
        f"- Runs per question: {args.repeat}; step limit: {args.max_steps}",
        f"- Command: `uv run python evals/m3_smoke.py --repeat {args.repeat} "
        f"--report {path}`",
        "",
        "Expected answers are computed from the simulator's data (see `evals/m3_smoke.py`).",
        "",
        f"**Result: {passed}/{len(rows)} runs passed.**",
        "",
        "| Question | Run | Pass | Status | Stop | Steps | Tokens | Latency |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        res = r["result"]
        lines.append(f"| {r['q'].id} | {r['i']} | {'yes' if r['check'].ok else 'no'} | "
                     f"{res.status} | {res.stop_reason} | {res.steps} | "
                     f"{sum(res.usage.values())} | {r['latency']}s |")
    for r in rows:
        res = r["result"]
        lines += [
            "",
            f"## {r['q'].id} (run {r['i']}): {r['q'].text}",
            "",
            f"Scenario `{r['q'].scenario}`. Expected (from the simulator): "
            f"`{json.dumps(r['truth'], ensure_ascii=False)}`",
            "",
            "Tool calls: " + (", ".join(f"`{c}`" for c in r["calls"]) or "none"),
            "",
            "Checks:",
            *[f"- {n}" for n in r["check"].notes],
            "",
            "Answer:",
            "",
            *[f"> {line}" if line else ">" for line in res.answer.splitlines()],
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
