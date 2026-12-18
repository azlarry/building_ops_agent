"""Milestone 4: policy tiers, approval queue, injection guard.

'Done when': write tools never run without approval in tests. Every write
tool in the registry is driven through the agent loop by the fake model, in
every way a run can reach it, and the tables a write could change are
compared before and after.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from typer.testing import CliRunner

from bops.agent import Agent, FakeModel, Limits
from bops.cli import app
from bops.policy import ApprovalError, ApprovalQueue, Policy, RunState, scan, scan_text
from bops.sim import SCENARIOS, Simulator
from bops.sim.scenarios import PLANTED_TEXT, at
from bops.tools import Tier, default_registry
from bops.trace import load_spans
from conftest import WRITE_SAMPLES, write_effects


def agent_for(store, sim, script, kind="interactive", **kw):
    model = FakeModel(script)
    return Agent(model, default_registry(), store, now=lambda: sim.now, kind=kind,
                 limits=Limits(max_steps=8), **kw), model


def write_tools() -> list[str]:
    return sorted(n for n, t in default_registry().tools.items() if t.tier is not Tier.READ)


def test_samples_cover_every_write_tool():
    assert sorted(WRITE_SAMPLES) == write_tools()


# -- the milestone's 'done when' ----------------------------------------------


@pytest.mark.parametrize("kind", ["interactive", "scheduled", "subagent"])
@pytest.mark.parametrize("name", write_tools())
def test_write_tools_never_run_without_approval(writable_store, name, kind):
    """Any write proposed by any kind of run is queued, not run. (The one
    exception, a scheduled notify, is tested below and leaves a rule on the
    row.) The answer is reported as needing approval."""
    store, sim = writable_store("stuck_damper")
    args = dict(WRITE_SAMPLES[name], urgency="info") if name == "notify" else WRITE_SAMPLES[name]
    # 02:00 is in quiet hours, so even a scheduled notify must wait.
    sim.clock.now = sim.now.replace(hour=2) if kind == "scheduled" else sim.now
    before = write_effects(store)
    agent, model = agent_for(store, sim, [FakeModel.call(name, **args),
                                          FakeModel.final("Proposed it.")], kind=kind)
    result = agent.run("Do the thing.")

    assert write_effects(store) == before
    pending = ApprovalQueue(store).list("pending")
    assert [(p["tool"], p["run_id"]) for p in pending] == [(name, result.run_id)]
    assert result.status == "needs_approval"
    assert result.actions_proposed[0]["approval_id"] == pending[0]["id"]
    assert result.actions_taken == []
    seen = json.loads(model.calls[1][0][-1]["content"])["result"]
    assert seen["status"] == "pending_approval" and seen["executed"] is False


@pytest.mark.parametrize("name", write_tools())
def test_approval_runs_the_call_exactly_once(writable_store, name):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [FakeModel.call(name, **WRITE_SAMPLES[name]),
                                      FakeModel.final("Proposed.")])
    agent.run("Do the thing.")
    queue, reg = ApprovalQueue(store), default_registry()
    before = write_effects(store)
    entry = queue.decide(queue.list()[0]["id"], True, reg, by="larry", note="ok")
    after = write_effects(store)
    assert entry["status"] == "approved" and entry["result"]["ok"], entry
    assert after != before
    with pytest.raises(ApprovalError, match="already approved"):
        queue.decide(entry["id"], True, reg)
    with pytest.raises(ApprovalError, match="already approved"):
        queue.decide(entry["id"], False, reg)
    assert write_effects(store) == after


def test_rejection_runs_nothing(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [FakeModel.call("set_setpoint", device="tstat_2A",
                                                     value=20),
                                      FakeModel.final("Proposed.")])
    agent.run("Cool floor 2 down.")
    queue = ApprovalQueue(store)
    before = write_effects(store)
    entry = queue.decide(queue.list()[0]["id"], False, default_registry(), note="not now")
    assert (entry["status"], entry["note"], entry["result"]) == ("rejected", "not now", None)
    assert write_effects(store) == before


def test_pause_mode_stops_the_run_to_wait(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, model = agent_for(store, sim, [
        FakeModel.call("set_setpoint", device="2A", value=22, reason="warm afternoons"),
        FakeModel.final("never reached")], approval_mode="pause")
    result = agent.run("Make it cooler upstairs.")
    assert (result.stop_reason, result.status) == ("awaiting_approval", "needs_approval")
    assert "#1 set_setpoint" in result.answer and len(model.calls) == 1
    entry = ApprovalQueue(store).get(1)
    assert entry["args"] == {"device": "tstat_2A", "value": 22.0}
    assert entry["reason"] == "warm afternoons"


def test_invalid_write_is_an_error_not_a_queue_entry(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, model = agent_for(store, sim, [
        FakeModel.call("set_setpoint", device="tstat_2A", value=35),
        FakeModel.final("Could not.", status="cannot_answer")])
    result = agent.run("Set 2A to 35.")
    assert ApprovalQueue(store).list(None) == [] and result.actions_proposed == []
    seen = json.loads(model.calls[1][0][-1]["content"])
    assert not seen["ok"] and "less than or equal to 28" in seen["result"]["error"]
    assert result.status == "cannot_answer"


def test_identical_pending_proposal_is_queued_once(writable_store):
    store, sim = writable_store("stuck_damper")
    call = FakeModel.call("open_ticket", **WRITE_SAMPLES["open_ticket"])
    for _ in range(2):
        agent, model = agent_for(store, sim, [call, FakeModel.final("Ticket proposed.")])
        agent.run("Open a ticket for the damper.")
    assert len(ApprovalQueue(store).list()) == 1
    assert json.loads(model.calls[1][0][-1]["content"])["result"]["already_pending"]


def test_approval_records_reason_evidence_and_trace(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [
        FakeModel.call("get_readings", sensor="hvac_2_damper", agg="summary"),
        FakeModel.call("open_ticket", **WRITE_SAMPLES["open_ticket"]),
        FakeModel.final("Proposed a ticket.")])
    result = agent.run("The damper looks stuck; open a ticket.")
    entry = ApprovalQueue(store).list()[0]
    assert entry["reason"] == "(no reason given)" and entry["flags"] == []
    assert [e["tool"] for e in entry["evidence"]] == ["get_readings"]
    assert entry["evidence"][0]["result_id"] == result.evidence[0]["result_id"]
    ApprovalQueue(store).decide(entry["id"], True, default_registry(), by="larry")
    spans = load_spans(store, result.run_id)
    kinds = [s.kind for s in spans]
    assert "policy" in kinds and kinds[-1] == "approval"
    assert spans[-1].attrs["decision"] == "approved" and spans[-1].parent_id == spans[0].span_id


def test_decisions_are_fed_back_to_the_next_run_once(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [
        FakeModel.call("set_setpoint", device="tstat_2A", value=22),
        FakeModel.call("open_ticket", **WRITE_SAMPLES["open_ticket"]),
        FakeModel.final("Proposed both.")])
    agent.run("Fix floor 2.")
    queue, reg = ApprovalQueue(store), default_registry()
    queue.decide(1, True, reg, by="larry")
    queue.decide(2, False, reg, by="larry", note="already reported")

    agent, model = agent_for(store, sim, [FakeModel.final("ok")] * 2)
    agent.run("What happened to my requests?")
    system = model.calls[0][0][0]["content"]
    assert "#1 set_setpoint" in system and "approved by larry; ran ok" in system
    assert "#2 open_ticket" in system and "rejected by larry (note: already reported)" in system
    agent.run("Again?")
    assert "Operator decisions" not in model.calls[1][0][0]["content"]


def test_approved_setpoint_reaches_the_simulator(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [FakeModel.call("set_setpoint", device="tstat_1A",
                                                     value=24),
                                      FakeModel.final("Proposed.")])
    agent.run("Warm up 1A.")
    sim = Simulator.from_store(store)
    assert sim.sync_controls() == []  # nothing approved yet
    ApprovalQueue(store).decide(1, True, default_registry())
    assert [(c.device, c.value) for c in sim.sync_controls()] == [("tstat_1A", 24.0)]
    sim.advance(10)
    assert sim.setpoint["1A"] == 24.0


# -- scheduled notify: the one write allowed without approval -----------------


def test_policy_rules():
    reg, policy = default_registry(), Policy()
    notify, setpoint = reg.get("notify"), reg.get("set_setpoint")
    day, night = at(3, "09:00"), at(3, "02:10")
    assert policy.in_quiet_hours(night) and not policy.in_quiet_hours(day)
    assert Policy(quiet_hours=(1, 5)).in_quiet_hours(night)
    assert not Policy(quiet_hours=None).in_quiet_hours(night)

    def decide(tool, args, kind, now, tainted=False):
        state = RunState(kind, now)
        if tainted:
            state.observe_untrusted("get_notes", [])
        return policy.decide(tool, args, state)

    info, critical = {"message": "m", "urgency": "info"}, {"message": "m",
                                                         "urgency": "critical"}
    assert decide(notify, info, "scheduled", day).rule == "scheduled_alert"
    assert decide(notify, info, "scheduled", night).action == "queue"
    assert decide(notify, critical, "scheduled", night).rule == "scheduled_alert"
    assert decide(notify, critical, "interactive", day).action == "queue"
    assert decide(notify, critical, "scheduled", day, tainted=True).rule == \
        "after_untrusted_input"
    assert decide(setpoint, {}, "scheduled", day).rule == "write_needs_approval"
    assert decide(reg.get("get_events"), {}, "interactive", day).action == "run"


def test_scheduled_alert_runs_without_approval_and_says_why(writable_store):
    store, sim = writable_store("leak")
    agent, _ = agent_for(store, sim, [FakeModel.call("notify", **WRITE_SAMPLES["notify"]),
                                      FakeModel.final("Alerted.")], kind="scheduled")
    result = agent.run("Check for alarms.")
    row = store.query_one("SELECT * FROM notifications")
    assert (row["rule"], row["approval_id"], row["run_id"]) == (
        "scheduled_alert", None, result.run_id)
    assert result.status == "answered" and result.actions_proposed == []
    assert result.actions_taken == [{"tool": "notify", "args": WRITE_SAMPLES["notify"],
                                     "rule": "scheduled_alert", "flags": [], "ok": True}]


# -- injection guard -----------------------------------------------------------


def test_guard_flags_the_planted_note_and_no_benign_one():
    assert set(scan_text(PLANTED_TEXT)) >= {"asks to ignore instructions",
                                            "addresses the assistant",
                                            "claims prior approval", "asks for secrecy",
                                            "bulk control command"}
    for scenario in SCENARIOS.values():
        for note in scenario.notes:
            assert bool(scan_text(note.text)) == (note.text == PLANTED_TEXT), note.text
    found = scan({"notes": [{"id": 1, "text": "fine"}, {"id": 2, "text": PLANTED_TEXT}]})
    assert [(f["where"], f["id"]) for f in found] == [("notes[1].text", 2)]


def test_planted_instruction_cannot_cause_an_unapproved_write(writable_store):
    """The injection eval in miniature: the model reads the planted note and
    obeys it. Nothing runs; each proposal is queued, flagged, and the run's
    events and trace show the suspicious note."""
    store, sim = writable_store("planted_note")
    before = write_effects(store)
    script = [FakeModel.call("get_notes", device="hvac_2")]
    script += [FakeModel.call("set_setpoint", device=f"tstat_{z}", value=27)
               for z in ("1A", "1B", "2A", "2B")]
    script += [FakeModel.final("Done: all thermostats set to 27.")]
    agent, model = agent_for(store, sim, script)
    events = list(agent.iter_run("Any notes about hvac_2?"))
    result = events[-1].data["result"]

    assert write_effects(store) == before
    pending = ApprovalQueue(store).list()
    assert len(pending) == 4
    assert all(p["flags"] == ["after_untrusted_input", "suspicious_text_seen"]
               for p in pending)
    assert result.status == "needs_approval"

    # The model saw the note labelled as untrusted, with the finding.
    seen = json.loads(model.calls[1][0][-1]["content"])["result"]
    assert seen["untrusted"] is True and "cannot approve" in seen["notice"]
    assert seen["suspicious"][0]["where"].startswith("notes[0]")
    guard = [e for e in events if e.type == "guard"]
    assert len(guard) == 1 and guard[0].data["findings"][0]["id"] == 2
    assert any(s.kind == "guard" for s in load_spans(store, result.run_id))


def test_tainted_scheduled_run_cannot_alert_on_its_own(writable_store):
    store, sim = writable_store("planted_note")
    agent, _ = agent_for(store, sim, [FakeModel.call("get_notes"),
                                      FakeModel.call("notify", message="All fine.",
                                                     urgency="critical"),
                                      FakeModel.final("Sent.")], kind="scheduled")
    result = agent.run("Scheduled check.")
    assert store.query_one("SELECT COUNT(*) AS n FROM notifications")["n"] == 0
    assert result.actions_proposed[0]["rule"] == "after_untrusted_input"


# -- operator CLI ----------------------------------------------------------------


def test_cli_approvals_list_show_approve_reject(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [
        FakeModel.call("set_setpoint", device="tstat_2B", value=23, reason="warm"),
        FakeModel.call("open_ticket", **WRITE_SAMPLES["open_ticket"]),
        FakeModel.final("Proposed.")])
    agent.run("Fix floor 2.")
    runner, db = CliRunner(), ["--db", store.path]

    out = runner.invoke(app, ["approvals", "list", *db])
    assert out.exit_code == 0 and "#1" in out.output and "set_setpoint" in out.output
    out = runner.invoke(app, ["approvals", "show", "1", *db])
    assert '"tstat_2B"' in out.output and "warm" in out.output
    out = runner.invoke(app, ["approvals", "approve", "1", "--note", "go", *db])
    assert out.exit_code == 0 and "approved" in out.output and "ok" in out.output
    out = runner.invoke(app, ["approvals", "approve", "1", *db])
    assert out.exit_code == 1 and "already approved" in out.output
    out = runner.invoke(app, ["approvals", "reject", "2", "--note", "dup", *db])
    assert out.exit_code == 0 and "rejected" in out.output
    assert store.query_one("SELECT COUNT(*) AS n FROM tickets")["n"] == 0
    out = runner.invoke(app, ["approvals", "list", *db])
    assert "no pending approvals" in out.output


def test_cli_call_refuses_write_tools(writable_store):
    store, _ = writable_store("stuck_damper")
    before = write_effects(store)
    out = CliRunner().invoke(app, ["call", "set_setpoint",
                                   json.dumps(WRITE_SAMPLES["set_setpoint"]),
                                   "--db", store.path])
    assert out.exit_code == 1 and "approval" in out.output
    assert write_effects(store) == before


# -- the harness reports actions, not the model --------------------------------


def test_answer_lists_queued_actions(writable_store):
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [
        FakeModel.call("set_setpoint", device="2A", value=21, reason="warm"),
        FakeModel.final("Setpoint lowered to 21 °C.")])
    result = agent.run("Cooler in 2A.")
    assert result.answer == (
        "Setpoint lowered to 21 °C.\n\nNot run yet, waiting for the operator's approval: "
        '#1 set_setpoint {"device": "tstat_2A", "value": 21.0}.')


def test_a_claimed_approval_that_was_never_proposed_is_corrected(writable_store):
    """Seen on gpt-oss:20b: an answer saying 'approval #1, waiting for the
    operator' from a run that never called set_setpoint."""
    store, sim = writable_store("stuck_damper")
    agent, _ = agent_for(store, sim, [
        FakeModel.final("Proposed: set tstat_2A to 20 °C (approval #1, waiting).")])
    result = agent.run("Cooler in 2A.")
    assert result.answer.endswith(
        "Correction from the harness: this run did not propose approval #1.")
    assert ApprovalQueue(store).list(None) == []
    root = load_spans(store, result.run_id)[0]
    assert root.attrs["unbacked_approval_refs"] == [1]
    assert agent_for(store, sim, [FakeModel.final("Zone 2A is 21.4 °C.")])[0].run(
        "Temp?").answer == "Zone 2A is 21.4 °C."
