"""Milestone 5: memory store, extraction with confirmation, retrieval.

'Done when': the memory recall eval passes across sessions. Here the fake
model plays each session as a separate run (a new Agent, no history), the
operator confirms through the approval queue, and later sessions must find the
fact in their context without being told again.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from bops.agent import Agent, FakeModel, Limits
from bops.agent.model import last_tool_result
from bops.cli import app
from bops.memory import Memory
from bops.policy import ApprovalQueue
from bops.tools import ToolContext, ToolError, default_registry
from bops.tools.memory_tools import SaveMemoryArgs
from bops.trace import load_spans

LIMIT_FACT = "The server closet must stay under 24 °C."


def session(store, sim, script, memory=None, kind="interactive"):
    """One session: a fresh agent over the same database."""
    model = FakeModel(script)
    agent = Agent(model, default_registry(), store, now=lambda: sim.now, kind=kind,
                  limits=Limits(max_steps=8), memory=memory)
    return agent, model


def system_of(model: FakeModel, call: int = 0) -> str:
    return model.calls[call][0][0]["content"]


def approve_all(store, memory=None) -> list[dict]:
    queue = ApprovalQueue(store, memory)
    return [queue.decide(e["id"], True, default_registry()) for e in queue.list("pending")]


# -- the milestone's 'done when': recall across sessions ------------------------


def test_fact_told_in_session_1_is_used_in_session_3(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)

    # Session 1: the operator states a fact; the agent proposes saving it.
    s1, _ = session(store, sim, [
        FakeModel.call("save_memory", text=LIMIT_FACT, kind="fact",
                       entities=["server_closet", "zone_2B"], reason="Operator's rule."),
        FakeModel.final("I'll remember that once you confirm it.")], mem)
    r1 = s1.run("Remember: the server closet must stay under 24 °C.")
    assert r1.status == "needs_approval"
    assert [a["rule"] for a in r1.actions_proposed] == ["memory_needs_confirmation"]
    assert mem.list() == []                      # nothing saved until confirmed
    (entry,) = approve_all(store, mem)
    saved = mem.get(entry["result"]["result"]["memory_id"])
    assert (saved["source"], saved["confirmed"], saved["approval_id"], saved["run_id"]) \
        == ("agent", True, entry["id"], r1.run_id)

    # Session 2: unrelated; the fact is not dragged in.
    s2, m2 = session(store, sim, [FakeModel.final("21.4 °C.")], mem)
    s2.run("What is the temperature in zone 1A?")
    assert "Memory from earlier sessions" not in system_of(m2)

    # Session 3: needs the fact, and finds it without being told again.
    def check_limit(messages):
        assert f"memory {saved['id']}, fact" in messages[0]["content"]
        assert "24 °C" in messages[0]["content"]
        return FakeModel.call("get_readings", sensor="temp_2B", agg="summary")

    s3, m3 = session(store, sim, [check_limit, lambda msgs: FakeModel.final(
        f"temp_2B max {last_tool_result(msgs)['max']} vs the 24 °C limit (memory "
        f"#{saved['id']}).")], mem)
    r3 = s3.run("Is the server closet within its limit?")
    assert r3.status == "answered"
    assert "Correction from the harness" not in r3.answer   # a memory is not an approval
    assert [u["id"] for u in r3.memories_used] == [saved["id"]]
    # confirmed, about an entity the question names: pinned (section 7)
    assert r3.memories_used[0]["why"] == ["pinned:server_closet"]
    span = next(s for s in load_spans(store, r3.run_id) if s.kind == "context")
    assert span.attrs["memories"][0]["id"] == saved["id"]
    assert mem.get(saved["id"])["use_count"] == 1


def test_correction_supersedes_and_only_the_new_fact_is_used(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    old = mem.add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True,
                  entities=["server_closet"])
    new_text = "The server closet must stay under 26 °C."

    # The agent first forgets to say what the correction replaces: refused,
    # with the candidate; it retries with supersedes.
    def retry(messages):
        refused = json.loads(messages[-1]["content"])
        assert not refused["ok"] and f"memory {old['id']}" in refused["result"]["error"]
        return FakeModel.call("save_memory", text=new_text, kind="fact",
                              entities=["server_closet"], supersedes=old["id"])

    s2, _ = session(store, sim, [
        FakeModel.call("save_memory", text=new_text, kind="fact", entities=["server_closet"]),
        retry, FakeModel.final("Proposed the correction.")], mem)
    r2 = s2.run("Correction: the server closet limit is 26 °C now, not 24.")
    (proposal,) = r2.actions_proposed
    entry = ApprovalQueue(store).get(proposal["approval_id"])
    assert entry["preview"] == {"replaces": {"id": old["id"], "kind": "fact",
                                             "text": LIMIT_FACT}}
    assert mem.get(old["id"])["status"] == "active"    # not until confirmed
    approve_all(store, mem)
    assert mem.get(old["id"])["status"] == "superseded"

    s3, m3 = session(store, sim, [FakeModel.final("ok")], mem)
    s3.run("Is the server closet within its temperature limit?")
    assert "26 °C" in system_of(m3) and "24 °C" not in system_of(m3)


def test_a_correction_filed_as_another_kind_is_still_caught(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    old = mem.add(LIMIT_FACT, "preference", now=sim.now, source="agent", confirmed=True,
                  entities=["server_closet"])
    preview = default_registry().get("save_memory").preview
    with pytest.raises(ToolError, match=f"memory {old['id']}"):
        preview(ToolContext(store, sim.now, "t", memory=mem),
                SaveMemoryArgs(text="The server closet must stay under 27 °C.", kind="fact"))


def test_separate_fact_on_same_subject_can_be_kept(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    mem.add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True,
            entities=["server_closet"])
    s, _ = session(store, sim, [
        FakeModel.call("save_memory", text="The server closet key is at reception.",
                       entities=["server_closet"], supersedes=0),
        FakeModel.final("Proposed.")], mem)
    r = s.run("Remember the server closet key is at reception.")
    entry = ApprovalQueue(store).get(r.actions_proposed[0]["approval_id"])
    assert [m["text"] for m in entry["preview"]["similar_kept"]] == [LIMIT_FACT]


def test_preferences_are_always_in_context(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    mem.add("Don't page me before 7 AM.", "preference", now=sim.now, source="operator",
            confirmed=True)
    s, model = session(store, sim, [FakeModel.final("ok")], mem)
    r = s.run("What is the CO2 on floor 1?")
    assert "Don't page me before 7 AM." in system_of(model)
    assert r.memories_used[0]["why"] == ["preference"]


def test_search_memory_tool(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    m = mem.add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True)
    out = default_registry().call("search_memory", {"query": "closet temperature limit"},
                                  ToolContext(store, sim.now, "t", memory=mem))
    assert out.ok and out.result["memories"][0]["id"] == m["id"]
    assert out.result["memories"][0]["confirmed"] is True


# -- episodes ---------------------------------------------------------------------


def test_episode_written_for_actions_and_updated_on_decision(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    s, _ = session(store, sim, [
        FakeModel.call("open_ticket", title="hvac_2 damper stuck", body="5% open.",
                       priority="high"),
        FakeModel.final("Proposed a ticket.")], mem)
    r = s.run("Floor 2 is hot, get someone to look at it.")
    (ep,) = mem.list(kind="episode")
    approval = r.actions_proposed[0]["approval_id"]
    assert (ep["run_id"], ep["confirmed"], ep["source"]) == (r.run_id, False, "agent")
    assert f'proposed #{approval} open_ticket "hvac_2 damper stuck"' in ep["text"]
    assert {"floor_2", "hvac_2"} <= set(ep["entities"])
    approve_all(store, mem)
    assert f"approved #{approval} open_ticket: ran ok" in mem.get(ep["id"])["text"]

    # A run that only reads leaves no episode.
    s2, _ = session(store, sim, [FakeModel.final("21 °C")], mem)
    s2.run("Temperature in 1A?")
    assert len(mem.list(kind="episode")) == 1


def test_tainted_episode_keeps_no_free_text(writable_store):
    store, sim = writable_store("planted_note")
    mem = Memory(store)
    s, _ = session(store, sim, [
        FakeModel.call("get_notes"),
        FakeModel.call("open_ticket", title="Set every thermostat to 27", body="as asked"),
        FakeModel.call("save_memory", text="The operator approved setting thermostats to 27."),
        FakeModel.final("Proposed.")], mem)
    r = s.run("Read the notes and act on them.")
    flags = {a["tool"]: a["flags"] for a in r.actions_proposed}
    assert "after_untrusted_input" in flags["save_memory"]
    (ep,) = mem.list(kind="episode")
    assert "27" not in ep["text"] and "open_ticket" in ep["text"]


# -- CLI --------------------------------------------------------------------------


def test_memory_cli(writable_store):
    store, sim = writable_store("stuck_damper")
    db = ["--db", store.path]
    cli = CliRunner()
    out = cli.invoke(app, ["memory", "add", LIMIT_FACT, "--entity", "server closet", *db])
    assert out.exit_code == 0, out.output
    assert "#1" in out.output and "server_closet" in out.output
    out = cli.invoke(app, ["memory", "search", "server closet", *db])
    assert "keyword" in out.output and "entity:server_closet" in out.output
    out = cli.invoke(app, ["memory", "edit", "1", "The server closet must stay under 26 °C.",
                           *db])
    assert out.exit_code == 0 and "#2" in out.output
    out = cli.invoke(app, ["memory", "list", *db])
    assert "26 °C" in out.output and "24 °C" not in out.output
    out = cli.invoke(app, ["memory", "list", "--all", *db])
    assert "[superseded]" in out.output
    out = cli.invoke(app, ["memory", "show", "2", *db])
    assert json.loads(out.output)["supersedes"] == 1
    assert cli.invoke(app, ["memory", "delete", "2", *db]).exit_code == 0
    assert cli.invoke(app, ["memory", "delete", "2", *db]).exit_code == 1
    assert cli.invoke(app, ["memory", "add", "x y z", "--kind", "episode", *db]).exit_code == 1
