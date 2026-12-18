"""Agent loop with the scripted fake model."""

from __future__ import annotations

import json
import time

from bops.agent import Agent, FakeModel, Limits, ModelError, ModelReply, ToolCall
from bops.agent.model import last_tool_result
from bops.trace import load_spans, render_tree
from bops.tools import default_registry


def make_agent(scenario_store, script, name="stuck_damper", **limits):
    store, sim = scenario_store(name)
    model = FakeModel(script)
    agent = Agent(model, default_registry(), store, now=lambda: sim.now,
                  limits=Limits(**limits))
    return agent, model, store


def test_fake_model_answers_a_lookup_end_to_end(scenario_store):
    """Milestone 2 'done when': a lookup answered from tool results."""

    def answer(messages):
        r = last_tool_result(messages)
        return FakeModel.final(f"The highest temperature in zone 2B yesterday was "
                               f"{r['max']} °C at {r['max_at']} (temp_2B).")

    agent, model, store = make_agent(scenario_store, [
        FakeModel.call("get_readings", sensor="temp_2B", start="2026-03-03 00:00",
                       end="2026-03-04 00:00", agg="summary"),
        answer,
    ])
    result = agent.run("What was the highest temperature in zone 2B yesterday?")

    truth = store.query_one(
        "SELECT value, ts FROM sensor_readings WHERE sensor = 'temp_2B' AND ts >= "
        "'2026-03-03 00:00' AND ts <= '2026-03-04 00:00' ORDER BY value DESC, ts LIMIT 1")
    assert result.status == "answered" and result.stop_reason == "final_answer"
    assert f"{truth['value']} °C at {truth['ts']}" in result.answer
    assert result.steps == 2 and result.model_calls == 2
    assert result.evidence[0]["tool"] == "get_readings" and result.evidence[0]["ok"]
    assert result.usage == {"prompt_tokens": 200, "completion_tokens": 40}

    # The model saw the system prompt with the simulated time, then the tool result.
    first_messages, tools = model.calls[0]
    system = first_messages[0]["content"]
    assert "2026-03-04 09:00 (Wednesday)" in system
    assert "yesterday was Tuesday 2026-03-03" in system
    assert "this week began on Monday 2026-03-02" in system
    assert {t["function"]["name"] for t in tools} >= {"get_readings", "final_answer"}
    tool_msg = model.calls[1][0][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_get_readings"

    # Run row, full tool result and trace spans are stored.
    run = store.query_one("SELECT * FROM runs WHERE id = ?", (result.run_id,))
    assert run["status"] == "answered" and run["answer"] == result.answer
    full = store.query_one("SELECT result FROM tool_results WHERE id = ?",
                           (result.evidence[0]["result_id"],))
    assert json.loads(full["result"])["max"] == truth["value"]
    spans = load_spans(store, result.run_id)
    assert [s.kind for s in spans] == ["run", "context", "model_call", "tool_call",
                                      "model_call"]
    assert all(s.parent_id == spans[0].span_id for s in spans[1:])
    assert "tool_call:get_readings" in render_tree(spans)


def test_events_stream_in_order(scenario_store):
    agent, _, _ = make_agent(scenario_store, [
        FakeModel.call("get_events", active_only=True), FakeModel.final("No alarms.")])
    types = [e.type for e in agent.iter_run("Any alarms?")]
    assert types == ["run_started", "model_reply", "tool_call", "tool_result",
                     "model_reply", "final"]


def test_plain_text_reply_is_a_final_answer(scenario_store):
    agent, _, _ = make_agent(scenario_store, [FakeModel.say("Hello, operator.")])
    result = agent.run("hi")
    assert (result.status, result.answer) == ("answered", "Hello, operator.")


def test_cannot_answer_status_passes_through(scenario_store):
    agent, _, _ = make_agent(scenario_store, [
        FakeModel.call("get_readings", sensor="temp_basement"),
        FakeModel.final("There is no basement sensor.", status="cannot_answer"),
    ])
    result = agent.run("How warm is the basement?")
    assert result.status == "cannot_answer"
    assert result.evidence[0]["ok"] is False


def test_unknown_status_falls_back_to_answered(scenario_store):
    agent, _, _ = make_agent(scenario_store, [FakeModel.final("ok", status="great")])
    assert agent.run("q").status == "answered"


def test_tool_errors_are_observations_not_stops(scenario_store):
    agent, model, _ = make_agent(scenario_store, [
        FakeModel.call("get_readings", sensor="temp_2B", agg="weekly"),
        FakeModel.call("no_such_tool"),
        FakeModel.final("done"),
    ])
    result = agent.run("q")
    assert result.status == "answered" and result.steps == 3
    observations = [json.loads(m["content"]) for m in model.calls[2][0] if m["role"] == "tool"]
    assert "invalid arguments" in observations[0]["result"]["error"]
    assert "unknown tool" in observations[1]["result"]["error"]


def test_stop_max_steps(scenario_store):
    script = [FakeModel.call("get_readings", sensor="temp_1A", start=f"2026-03-03 0{i}:00")
              for i in range(9)]
    agent, _, _ = make_agent(scenario_store, script, max_steps=3)
    result = agent.run("q")
    assert (result.status, result.stop_reason, result.steps) == ("incomplete", "max_steps", 3)
    assert "stopped: max_steps" in result.answer


def test_stop_loop_detected(scenario_store):
    same = FakeModel.call("get_events", active_only=True)
    agent, _, _ = make_agent(scenario_store, [same, same, same, same], max_repeats=2)
    result = agent.run("q")
    assert result.stop_reason == "loop_detected"
    assert len(result.evidence) == 2  # the third identical call never ran


def test_stop_budget_exhausted(scenario_store):
    big = ModelReply(tool_calls=[ToolCall("c1", "list_devices", {})],
                     usage={"prompt_tokens": 900, "completion_tokens": 200})
    agent, _, _ = make_agent(scenario_store, [big, FakeModel.final("x")], token_budget=1000)
    result = agent.run("q")
    assert result.stop_reason == "budget_exhausted" and result.model_calls == 1


def test_stop_timeout(scenario_store):
    def slow(messages):
        time.sleep(0.2)
        return FakeModel.call("list_devices")

    agent, _, _ = make_agent(scenario_store, [slow, FakeModel.final("x")], timeout_s=0.1)
    result = agent.run("q")
    assert result.stop_reason == "timeout" and result.status == "incomplete"


def test_stop_model_error(scenario_store):
    agent, _, store = make_agent(scenario_store, [ModelError("connection refused")])
    result = agent.run("q")
    assert (result.stop_reason, result.error) == ("model_error", "connection refused")
    run = store.query_one("SELECT stop_reason FROM runs WHERE id = ?", (result.run_id,))
    assert run["stop_reason"] == "model_error"


def test_ask_operator_pauses(scenario_store):
    agent, _, _ = make_agent(scenario_store, [
        ModelReply(tool_calls=[ToolCall("c", "ask_operator", {"question": "Which floor?"})])])
    result = agent.run("Is it warm?")
    assert (result.status, result.stop_reason, result.answer) == (
        "incomplete", "asked_operator", "Which floor?")


def test_empty_reply_gets_a_nudge(scenario_store):
    agent, model, _ = make_agent(scenario_store, [ModelReply(), FakeModel.final("ok")])
    assert agent.run("q").status == "answered"
    assert "no tool call" in model.calls[1][0][-1]["content"]


def test_long_observation_is_truncated_with_pointer(scenario_store):
    agent, model, store = make_agent(scenario_store, [
        FakeModel.call("list_devices"), FakeModel.final("ok")], observation_chars=500)
    result = agent.run("q")
    obs = json.loads(model.calls[1][0][-1]["content"])
    assert obs["result"]["truncated"] and obs["result"]["full_result_id"] == \
        result.evidence[0]["result_id"]
    assert len(model.calls[1][0][-1]["content"]) < 900
