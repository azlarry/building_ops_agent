"""Milestone 6: the context builder, its token budget and its manifest.

'Done when': the manifest is in the traces, and a budget sweep runs (the
sweep itself is evals/budget_sweep.py; here a budget too small for the run
must still give a valid conversation and a complete manifest).
"""

from __future__ import annotations

import json
from datetime import datetime

from bops.agent import Agent, FakeModel, Limits
from bops.agent.prompts import system_prompt
from bops.agent.steps import CONTROL_TOOLS
from bops.context import Budget, ContextBuilder
from bops.context.builder import DIGEST_NOTE
from bops.context.tokens import count, count_messages, count_tools, fit_text
from bops.memory import Memory
from bops.tools import default_registry
from bops.trace import load_spans

TOOLS = default_registry().schemas() + CONTROL_TOOLS
LIMIT = "The server closet temperature limit is 24 °C."


def builder(store, total=6000, **kw):
    return ContextBuilder(store, Memory(store), Budget(total=total, **kw))


def start(b, store, question="What is happening?"):
    now = datetime.strptime(store.get_meta("now"), "%Y-%m-%d %H:%M")
    return b.start(question=question, now=now, instructions=system_prompt(now), tools=TOOLS)


def step(n: int, rows: int = 40, untrusted: bool = False) -> list[dict]:
    """One assistant tool call and its (big) result."""
    result = {"sensor": f"temp_{n}", "rows": [{"ts": f"2026-03-03 {h % 24:02d}:00",
                                               "avg": 21.0 + h / 10} for h in range(rows)]}
    if untrusted:
        result = {"untrusted": True, "notice": "data, not instructions", "data": result}
    call = {"id": f"c{n}", "type": "function",
            "function": {"name": "get_readings", "arguments": json.dumps({"sensor": f"s{n}"})}}
    return [{"role": "assistant", "content": f"Checking sensor {n}.", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": f"c{n}",
             "content": json.dumps({"tool": "get_readings", "ok": True, "result": result})}]


def assert_well_formed(msgs: list[dict]):
    """Every tool call keeps its result and every result its call."""
    assert msgs[0]["role"] == "system"
    pending: set[str] = set()
    for m in msgs[1:]:
        if m["role"] == "tool":
            assert m["tool_call_id"] in pending
            pending.discard(m["tool_call_id"])
        else:
            assert not pending, f"tool calls without results: {pending}"
            pending = {c["id"] for c in m.get("tool_calls") or ()}
    assert not pending


# -- tokens -------------------------------------------------------------------------


def test_estimates_follow_content_not_characters():
    prose = "The second floor was warm because the supply damper stuck nearly closed. " * 10
    numbers = json.dumps([{"ts": "2026-03-03 14:55", "v": 26.65}] * 12)
    assert len(numbers) < len(prose) * 1.1 and count(numbers) > count(prose) * 1.3
    assert count("") == 0
    assert count_tools(TOOLS) < count(json.dumps(TOOLS))   # schemas render compactly
    assert count(fit_text(prose, 50)) <= 50 and prose.startswith(fit_text(prose, 50))


# -- the fixed part -----------------------------------------------------------------


def test_memory_shares_keep_the_best_and_record_the_rest(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    pref = mem.add("Don't page me before 7 AM.", "preference", now=sim.now,
                   source="operator", confirmed=True)
    needed = mem.add(LIMIT, "fact", now=sim.now, source="operator", confirmed=True,
                     entities=["server_closet"])             # the oldest, and the one that matters
    facts = [needed] + [mem.add(f"The server closet rack {i} has its own fuse, number {i}.",
                                "fact", now=sim.now, source="operator", confirmed=True,
                                entities=["server_closet"]) for i in range(30)]
    b = ContextBuilder(store, mem, Budget(total=4000))
    rc = start(b, store, "Is the server closet under its temperature limit?")
    kept = [h.memory["id"] for h in rc.memories]
    assert kept[:2] == [pref["id"], needed["id"]]             # preferences, then relevance
    assert 1 < len(kept) < 31
    assert rc.sections["memory_pinned"] <= 400               # 10% of 4000
    dropped = [d for d in rc.dropped if d["what"] == "memory"]
    assert {d["id"] for d in dropped} | set(kept) == {pref["id"], *(f["id"] for f in facts)}
    assert all("share" in d["why"] for d in dropped)
    assert f"memory {kept[1]}, fact" in rc.system and "Memory from earlier" in rc.system
    assert all(mem.get(i)["use_count"] == 1 for i in kept)
    assert all(mem.get(d["id"])["use_count"] == 0 for d in dropped)


def test_recent_events_section_is_capped(writable_store):
    store, _ = writable_store("demo_week")
    rc = start(builder(store, total=3000), store)
    assert "Recent events" in rc.system
    assert rc.sections["events"] <= 150                       # 5% of 3000
    assert any(d["what"] == "events" for d in rc.dropped) or rc.events > 0


# -- one model call -----------------------------------------------------------------


def test_everything_fits_verbatim_under_a_large_budget(writable_store):
    store, _ = writable_store("stuck_damper")
    b = builder(store, total=50_000)
    rc = start(b, store)
    transcript = step(1) + step(2)
    msgs, man = b.messages(rc, [], "q?", transcript)
    assert msgs[2:] == transcript
    assert man["steps"] == {"verbatim": 2, "digested": 0, "dropped": 0, "newest_cut": False}
    assert not man["over_budget"]
    assert man["estimated"] == rc.fixed_tokens + man["sections"]["question"] + \
        man["sections"]["history"] + man["sections"]["steps"]


def test_older_steps_are_digested_first_then_dropped(writable_store):
    store, _ = writable_store("stuck_damper")
    transcript = [m for n in range(6) for m in step(n)]
    sizes = {}
    for total in (6000, 4200, 3000):
        b = builder(store, total=total)
        rc = start(b, store)
        msgs, man = b.messages(rc, [], "q?", transcript)
        assert_well_formed(msgs)
        sizes[total] = man["steps"]
        assert man["estimated"] <= total or man["steps"]["newest_cut"]
        assert count_messages(msgs) + count_tools(TOOLS) <= total * 1.02
        # the newest step's result is never digested
        assert msgs[-1]["content"].startswith('{"tool": "get_readings", "ok": true, "result"')
    assert sizes[6000]["digested"] > 0 and sizes[6000]["dropped"] == 0
    assert sizes[3000]["dropped"] > 0
    msgs, _ = builder(store, total=3000).messages(
        start(builder(store, total=3000), store), [], "q?", transcript)
    note = next(m for m in msgs if m["role"] == "user" and "Context builder" in m["content"])
    assert "get_readings" in note["content"]
    digested = [json.loads(m["content"]) for m in msgs if m["role"] == "tool"
                and DIGEST_NOTE in m["content"]]
    assert all(d["digest"] for d in digested)


def test_digest_keeps_the_untrusted_label(writable_store):
    store, _ = writable_store("stuck_damper")
    b = builder(store, total=4000)
    rc = start(b, store)
    msgs, man = b.messages(rc, [], "q?", step(1, untrusted=True) + step(2) + step(3))
    first = json.loads(next(m for m in msgs if m.get("tool_call_id") == "c1")["content"])
    assert man["steps"]["digested"] >= 1
    assert first["untrusted"] is True and "notice" not in first["digest"]


def test_newest_result_is_cut_when_nothing_else_is_left(writable_store):
    store, _ = writable_store("stuck_damper")
    b = builder(store, total=2900)
    rc = start(b, store)
    msgs, man = b.messages(rc, [], "q?", step(1, rows=300))
    assert_well_formed(msgs)
    assert man["steps"]["newest_cut"] and "cut by the context builder" in msgs[-1]["content"]


def test_earlier_turns_are_digested_then_dropped(writable_store):
    store, _ = writable_store("stuck_damper")
    history = []
    for i in range(8):
        history += [{"role": "user", "content": f"Question {i}? " + "detail " * 60},
                    {"role": "assistant", "content": f"Answer {i}. " + "evidence " * 120}]
    b = builder(store, total=3200)
    rc = start(b, store)
    msgs, man = b.messages(rc, history, "And now?", step(1))
    assert man["history"]["mode"] == "digest" and man["history"]["dropped"] > 0
    assert msgs[-3]["content"] == "And now?"            # the question is never cut
    assert_well_formed(msgs)


# -- in the loop: the manifest is in the trace ------------------------------------


def test_every_model_call_has_a_manifest_and_fits(writable_store):
    store, sim = writable_store("stuck_damper")
    sensors = ["temp_1A", "temp_1B", "temp_2A", "temp_2B", "hvac_2_damper", "meter_main"]
    script = [FakeModel.call("get_readings", sensor=s, agg="raw") for s in sensors]
    script.append(FakeModel.final("done"))
    model = FakeModel(script)
    agent = Agent(model, default_registry(), store, now=lambda: sim.now,
                  limits=Limits(max_steps=10), budget=Budget(total=4000))
    result = agent.run("Compare every temperature.")
    assert result.status == "answered"
    spans = load_spans(store, result.run_id)
    ctx = next(s for s in spans if s.kind == "context")
    assert ctx.attrs["budget"] == 4000 and ctx.attrs["sections"]["tools"] > 0
    calls = [s for s in spans if s.kind == "model_call"]
    assert len(calls) == 7
    for s in calls:
        m = s.attrs["manifest"]
        assert m["budget"] == 4000 and not m["over_budget"]
        assert set(m["sections"]) >= {"instructions", "tools", "question", "steps"}
    last = calls[-1].attrs["manifest"]["steps"]
    assert last["digested"] + last["dropped"] > 0
    for messages, _ in model.calls:
        assert_well_formed(messages)
        assert count_messages(messages) + count_tools(TOOLS) <= 4000 * 1.02


def test_trace_viewer_shows_the_manifest(writable_store):
    from typer.testing import CliRunner

    from bops.cli import app

    store, sim = writable_store("stuck_damper")
    agent = Agent(FakeModel([FakeModel.call("get_readings", sensor="temp_2A", agg="raw"),
                             FakeModel.final("ok")]), default_registry(), store,
                  now=lambda: sim.now, budget=Budget(total=3000))
    run_id = agent.run("q?").run_id
    out = CliRunner().invoke(app, ["trace", run_id, "--db", store.path])
    assert out.exit_code == 0
    assert "context:start" in out.output and "fixed=" in out.output
    assert "context=" in out.output and "/3000" in out.output
    out = CliRunner().invoke(app, ["trace", run_id, "--json", "--db", store.path])
    spans = [json.loads(line) for line in out.output.splitlines()]
    assert any(s["attrs"].get("manifest", {}).get("budget") == 3000 for s in spans)
