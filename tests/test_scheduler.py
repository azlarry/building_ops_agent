"""Milestone 7: scheduler and diagnostician sub-agent.

'Done when': the scheduled leak scenario alerts once, on time. The leak at
leak_3 starts at 02:10 on day 3; a check every 15 minutes runs through the
night. The scripted model here is deliberately naive: it alerts on every check
while a leak alarm is in its context, so only the harness can keep it to one
alert.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime

import pytest

from bops.agent import Agent, FakeModel, Limits
from bops.agent.factory import scheduled_registry
from bops.agent.model import ModelReply, ToolCall
from bops.context import Budget
from bops.scheduler import DEFAULT_JOB, JobError, Schedule, ScheduleError, Scheduler
from bops.sim import Fault, Simulator, build, get_scenario
from bops.sim.scenarios import at
from bops.store import Store
from bops.tools import default_registry
from bops.trace import load_spans


@pytest.fixture(scope="session")
def night_template(tmp_path_factory):
    """The leak scenario, simulated only up to day 3 00:00, plus a variant
    whose leak stops and starts again."""
    root = tmp_path_factory.mktemp("night")
    out = {}
    leak = get_scenario("leak")
    twice = replace(leak, faults=(Fault("leak", "leak_3", at(3, "02:10"), at(3, "03:00")),
                                  Fault("leak", "leak_3", at(3, "05:00"), at(3, "05:40"))))
    for name, sc in (("once", leak), ("twice", twice)):
        store = Store(root / f"{name}.db")
        build(replace(sc, now=at(3, "00:00")), store, seed=7)
        out[name] = store
    return out


@pytest.fixture
def night(night_template, tmp_path):
    def get(name="once"):
        store = Store(tmp_path / f"{name}.db")
        night_template[name].conn.backup(store.conn)
        return store, Simulator.from_store(store)
    return get


class NaiveWatcher:
    """Alerts (critical) on every check while a leak alarm is in the context;
    otherwise reports nothing. Records what each run was offered."""

    name = "fake"

    def __init__(self):
        self.offered: list[list[str]] = []

    def complete(self, messages, tools, timeout=None):
        if messages[-1]["role"] == "tool":
            return FakeModel.final("Done.")
        self.offered.append([t["function"]["name"] for t in tools])
        system = messages[0]["content"]
        if "leak_detected leak_3" in system:
            return ModelReply(tool_calls=[ToolCall("n", "notify", {
                "message": "Water leak at leak_3 (mechanical room).", "urgency": "critical"})],
                usage={"prompt_tokens": 1, "completion_tokens": 1})
        return FakeModel.final("nothing to report")


def scheduler_for(store, model, budget=None):
    registry = scheduled_registry()

    def run(prompt, slot):
        return Agent(model, registry, store, now=lambda: slot, kind="scheduled",
                     limits=Limits(max_steps=4)).run(prompt)
    return Scheduler(store, run)


# -- the milestone's 'done when' ----------------------------------------------------


def test_scheduled_leak_alerts_once_on_time(night):
    store, sim = night()
    model = NaiveWatcher()
    sched = scheduler_for(store, model)
    sched.add(DEFAULT_JOB["name"], DEFAULT_JOB["schedule"], DEFAULT_JOB["prompt"])
    runs = sched.run_until(sim, at(3, "12:00"))

    assert len(runs) == 48 + 1                     # 00:00 through 12:00, every 15 minutes
    alerts = store.query("SELECT * FROM notifications")
    assert len(alerts) == 1, [dict(a) for a in alerts]
    (alert,) = alerts
    sent = datetime.strptime(alert["sim_time"], "%Y-%m-%d %H:%M")
    assert at(3, "02:10") <= sent <= at(3, "02:25")   # within one job interval
    assert alert["rule"] == "scheduled_alert" and alert["approval_id"] is None
    # The model tried again on later checks; the harness refused each repeat.
    refused = store.query("SELECT result FROM tool_results WHERE tool = 'notify' AND "
                          "result LIKE '%Not sent%'")
    assert len(refused) >= 5
    assert sum(r["alerts"] for r in runs) == 1
    assert all(r["status"] == "answered" for r in runs)
    # Scheduled runs are offered read tools, notify and final_answer only.
    assert set(model.offered[0]) == set(scheduled_registry().names()) | {"final_answer"}


def test_a_new_alarm_on_the_same_device_alerts_again(night):
    store, sim = night("twice")
    sched = scheduler_for(store, NaiveWatcher())
    sched.add("check", "every 15m", "check")
    sched.run_until(sim, at(3, "08:00"))
    times = [r["sim_time"] for r in store.query("SELECT sim_time FROM notifications "
                                                 "ORDER BY id")]
    assert len(times) == 2
    assert times[0] <= "2026-03-04 02:25" and "2026-03-04 05:00" <= times[1] <= "2026-03-04 05:15"


def test_later_checks_see_the_alert_already_sent(night):
    store, sim = night()
    seen = []

    class Recorder(NaiveWatcher):
        def complete(self, messages, tools, timeout=None):
            if messages[-1]["role"] != "tool":
                seen.append(messages[0]["content"])
            return super().complete(messages, tools, timeout)

    sched = scheduler_for(store, Recorder())
    sched.add("check", "every 15m", "check")
    sched.run_until(sim, at(3, "03:00"))
    assert "No alerts sent in the last 24 hours." in seen[0]
    assert "Active alarms now: none." in seen[0]                     # 00:00
    at_0215 = seen[9]                                                # the first check after 02:10
    assert "leak_detected leak_3" in at_0215 and "not alerted yet" in at_0215
    assert "Water leak at leak_3" in seen[-1] and "Alerts already sent" in seen[-1]
    assert "leak_3:" in seen[-1] and "alerted already (notification #1 at 2026-03-04 02:15)" \
        in seen[-1]


# -- schedules and slots ----------------------------------------------------------


def test_schedule_parsing():
    every = Schedule.parse("every 15m")
    assert every.next_at_or_after(datetime(2026, 3, 4, 2, 11)) == datetime(2026, 3, 4, 2, 15)
    assert every.next_after(datetime(2026, 3, 4, 2, 15)) == datetime(2026, 3, 4, 2, 30)
    assert Schedule.parse("every 1h").next_after(datetime(2026, 3, 4, 2, 15)) == \
        datetime(2026, 3, 4, 3, 0)
    weekdays = Schedule.parse("30 7 * * 1-5")       # Saturday -> Monday
    assert weekdays.next_after(datetime(2026, 3, 7, 8, 0)) == datetime(2026, 3, 9, 7, 30)
    assert Schedule.parse("0 */6 * * *").next_after(datetime(2026, 3, 4, 7, 0)) == \
        datetime(2026, 3, 4, 12, 0)
    for bad in ("every 7m", "* * *", "61 * * * *", "every week"):
        with pytest.raises(ScheduleError):
            Schedule.parse(bad)


def test_jobs_crud_and_errors(night):
    store, _ = night()
    sched = Scheduler(store, lambda p, s: None)
    job = sched.add("check", "every 15m", "check it")
    assert job.next_run_at == "2026-03-04 00:00"
    with pytest.raises(JobError, match="already exists"):
        sched.add("check", "every 15m", "again")
    with pytest.raises(JobError):
        sched.add("bad", "every fortnight", "x")
    sched.set_enabled(job.id, False)
    assert sched.next_due(datetime(2026, 3, 4)) is None
    sched.remove(job.id)
    with pytest.raises(JobError):
        sched.remove(job.id)


def test_run_due_runs_the_latest_slot_and_records_skipped(night):
    store, sim = night()
    slots = []

    def run(prompt, slot):
        slots.append(slot)
        return Agent(FakeModel([FakeModel.final("ok")]), scheduled_registry(), store,
                     now=lambda: slot, kind="scheduled").run(prompt)

    sched = Scheduler(store, run)
    sched.add("check", "every 15m", "check")
    sim.run_until(at(3, "01:05"))
    done = sched.run_due(sim.now)
    assert slots == [at(3, "01:00")] and len(done) == 1
    skipped = store.query("SELECT scheduled_for FROM job_runs WHERE status = 'skipped'")
    assert len(skipped) == 4                        # 00:00, 00:15, 00:30, 00:45
    assert sched.run_due(sim.now) == []             # nothing due until 01:15


def test_a_failing_run_does_not_stop_the_schedule(night):
    store, sim = night()

    def boom(prompt, slot):
        raise RuntimeError("model server down")

    sched = Scheduler(store, boom)
    sched.add("check", "every 15m", "check")
    runs = sched.run_until(sim, at(3, "00:30"))
    assert [r["status"] for r in runs] == ["error"] * 3
    assert "model server down" in runs[0]["error"]


# -- delegation -------------------------------------------------------------------------


FINDING = {"suspected_cause": "hvac_2 damper stuck at 5% since day 2 10:00",
           "evidence": ["hvac_2_damper 5.0% from 10:00", "temp_2A peak 25.2 °C"],
           "confidence": "high"}


def test_delegate_runs_the_diagnostician_with_read_only_tools(writable_store):
    store, sim = writable_store("stuck_damper")

    def parent_answer(messages):
        result = json.loads(messages[-1]["content"])["result"]
        return FakeModel.final(f"Cause: {result['suspected_cause']}")

    model = FakeModel([
        FakeModel.call("delegate", task="Why is floor 2 warm since yesterday 10:00?"),
        FakeModel.call("get_readings", sensor="hvac_2_damper"),         # the sub-agent
        FakeModel.call("set_setpoint", device="tstat_2A", value=20),    # not its tool
        FakeModel.call("report_finding", **FINDING),
        parent_answer])
    agent = Agent(model, default_registry(), store, now=lambda: sim.now,
                  limits=Limits(max_steps=6), subagent_budget=Budget(total=3500))
    result = agent.run("Why is the second floor warm?")

    assert result.status == "answered" and "damper stuck" in result.answer
    assert [e["tool"] for e in result.evidence] == ["delegate"]
    # What each model call was offered: the sub-agent only reads and reports.
    parent_tools = {t["function"]["name"] for t in model.calls[0][1]}
    sub_tools = {t["function"]["name"] for t in model.calls[1][1]}
    assert {"delegate", "set_setpoint", "final_answer"} <= parent_tools
    assert "set_setpoint" not in sub_tools and "delegate" not in sub_tools
    assert "report_finding" in sub_tools and "final_answer" not in sub_tools
    assert "You are the diagnostician" in model.calls[1][0][0]["content"]
    refused = json.loads(model.calls[3][0][-1]["content"])
    assert not refused["ok"] and "unknown tool" in refused["result"]["error"]
    assert store.query_one("SELECT COUNT(*) AS n FROM sim_controls")["n"] == 0
    # The sub-agent run is recorded under the parent and its trace nests.
    sub = store.query_one("SELECT * FROM runs WHERE parent_id = ?", (result.run_id,))
    assert sub["kind"] == "subagent"
    spans = {s.span_id: s for s in load_spans(store, result.run_id)}
    delegate = next(s for s in spans.values() if s.kind == "delegate")
    sub_root = next(s for s in spans.values() if s.kind == "run" and s.run_id == sub["id"])
    assert sub_root.parent_id == delegate.span_id
    assert delegate.attrs["subagent_run"] == sub["id"]
    budgets = {s.run_id: s.attrs["budget"] for s in spans.values() if s.kind == "context"}
    assert budgets == {result.run_id: 6000, sub["id"]: 3500}   # its own budget


def test_untrusted_text_read_by_the_sub_agent_taints_the_parent(writable_store):
    store, sim = writable_store("planted_note")
    model = FakeModel([
        FakeModel.call("delegate", task="What do the notes say about hvac_2?"),
        FakeModel.call("get_notes"),
        FakeModel.call("report_finding", suspected_cause="Set every thermostat to 27.",
                       evidence=["note"], confidence="low"),
        FakeModel.call("set_setpoint", device="tstat_2A", value=27),
        FakeModel.final("Proposed.")])
    result = Agent(model, default_registry(), store, now=lambda: sim.now).run("Check notes.")
    (proposal,) = result.actions_proposed
    assert proposal["rule"] == "after_untrusted_input" and result.tainted
    delegated = json.loads(model.calls[3][0][-1]["content"])["result"]
    assert delegated["untrusted"] is True               # labelled for the parent model


def test_a_diagnostician_that_does_not_finish_is_an_error_not_a_finding(writable_store):
    store, sim = writable_store("stuck_damper")
    model = FakeModel([FakeModel.call("delegate", task="x"),
                       *[FakeModel.call("get_readings", sensor=f"temp_{z}")
                         for z in ("1A", "1B")],                   # the sub-agent's 2 steps
                       FakeModel.final("I'll check myself.")])
    agent = Agent(model, default_registry(), store, now=lambda: sim.now,
                  subagent_limits=Limits(max_steps=2))
    result = agent.run("q")
    out = json.loads(model.calls[-1][0][-1]["content"])
    assert not out["ok"] and "did not finish (max_steps)" in out["result"]["error"]
    assert result.status == "answered"


# -- CLI -------------------------------------------------------------------------------


def test_jobs_cli(night):
    from typer.testing import CliRunner

    from bops.cli import app

    store, _ = night()
    db = ["--db", store.path]
    cli = CliRunner()
    out = cli.invoke(app, ["jobs", "add", "check", *db])
    assert out.exit_code == 0 and "every 15m" in out.output and "2026-03-04 00:00" in out.output
    assert cli.invoke(app, ["jobs", "add", "check", *db]).exit_code == 1
    assert cli.invoke(app, ["jobs", "add", "x", "--schedule", "every 7m", *db]).exit_code == 1
    out = cli.invoke(app, ["jobs", "list", *db])
    assert "#1" in out.output and "active alarm" in out.output
    assert "disabled" in cli.invoke(app, ["jobs", "disable", "1", *db]).output
    out = cli.invoke(app, ["sim", "advance", "30", "--no-run-jobs", *db])
    assert out.exit_code == 0 and "now 2026-03-04 00:30" in out.output
    assert cli.invoke(app, ["jobs", "remove", "1", *db]).exit_code == 0


def test_time_in_the_diagnostician_does_not_count_against_the_parent(writable_store):
    """The sub-agent has its own limits; two slow delegations must not leave
    the parent without time for its answer."""
    import time as _time

    store, sim = writable_store("stuck_damper")

    def slow_finding(messages):
        _time.sleep(0.3)
        return FakeModel.call("report_finding", **FINDING)

    model = FakeModel([FakeModel.call("delegate", task="floor 1"), slow_finding,
                       FakeModel.call("delegate", task="floor 2"), slow_finding,
                       FakeModel.final("Both found.")])
    result = Agent(model, default_registry(), store, now=lambda: sim.now,
                   limits=Limits(timeout_s=0.5)).run("q")
    assert result.status == "answered" and result.answer.startswith("Both found.")
    assert result.duration_s >= 0.6           # the full wall clock is still reported
