"""JSON fallback parser and the OpenAI-compatible client (mock transport)."""

from __future__ import annotations

import json

import httpx
import pytest

from bops.agent import Agent, Limits, ModelError, ModelReply
from bops.agent.jsonsteps import extract_calls, to_text_protocol
from bops.agent.openai_compat import OpenAICompatModel, parse_completion
from bops.agent.steps import normalize_reply, parse_reply
from bops.tools import default_registry

# -- extract_calls -----------------------------------------------------------


@pytest.mark.parametrize("text, name, args", [
    ('{"tool": "get_events", "args": {"active_only": true}}', "get_events",
     {"active_only": True}),
    ('Sure.\n```json\n{"name": "get_readings", "arguments": {"sensor": "temp_2A"}}\n```',
     "get_readings", {"sensor": "temp_2A"}),
    ('<tool_call>{"name": "list_devices", "parameters": {}}</tool_call>', "list_devices", {}),
    ('{"name": "get_readings", "arguments": "{\\"sensor\\": \\"co2_1\\"}"}', "get_readings",
     {"sensor": "co2_1"}),
    ('{"final_answer": "It is 21 °C."}', "final_answer",
     {"answer": "It is 21 °C.", "status": "answered"}),
    ('{"answer": "No such sensor.", "status": "cannot_answer"}', "final_answer",
     {"answer": "No such sensor.", "status": "cannot_answer"}),
])
def test_extract_calls_shapes(text, name, args):
    calls = extract_calls(text)
    assert [(c.name, c.arguments) for c in calls] == [(name, args)]


def test_extract_calls_handles_braces_in_strings_and_multiple_objects():
    text = ('{"tool": "get_readings", "args": {"sensor": "temp_1A", "note": "a } b"}}\n'
            '{"tool": "get_events", "args": {}}')
    assert [c.name for c in extract_calls(text)] == ["get_readings", "get_events"]


def test_extract_calls_ignores_prose_and_broken_json():
    assert extract_calls("The zone was 24 °C {roughly}.") == []
    assert extract_calls('{"tool": "x", "args": {') == []
    assert extract_calls(None) == []


def test_normalize_only_accepts_known_tools():
    reply = ModelReply(content='Device: {"name": "temp_2A", "zone": "2A"}')
    same, used = normalize_reply(reply, known={"get_readings", "final_answer"})
    assert not used and parse_reply(same)[0].kind == "final_answer"
    reply = ModelReply(content='{"tool": "get_readings", "args": {"sensor": "temp_2A"}}')
    native, used = normalize_reply(reply, known={"get_readings"})
    assert used and native.content is None and native.tool_calls[0].name == "get_readings"


def test_to_text_protocol_rewrites_tool_turns():
    tools = default_registry().schemas()
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "get_events", "arguments": '{"active_only": true}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'},
    ]
    out = to_text_protocol(messages, tools)
    assert out[0]["content"].startswith("SYS") and "get_readings" in out[0]["content"]
    assert json.loads(out[2]["content"]) == {"tool": "get_events",
                                             "args": {"active_only": True}}
    assert out[3] == {"role": "user", "content": 'Tool result:\n{"ok": true}'}
    assert all("tool_calls" not in m and m["role"] != "tool" for m in out)


# -- client --------------------------------------------------------------------


def completion(message: dict, usage=(10, 5)) -> dict:
    return {"choices": [{"index": 0, "message": {"role": "assistant", **message}}],
            "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}}


def client(handler) -> OpenAICompatModel:
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAICompatModel("http://test/v1", "m", client=http)


def test_parse_completion_native_tool_call_and_reasoning():
    reply = parse_completion(completion({
        "content": "", "reasoning": "think",
        "tool_calls": [{"id": "x", "type": "function", "function": {
            "name": "get_readings", "arguments": '{"sensor": "temp_2A"}'}}]}))
    assert reply.content is None and reply.reasoning == "think"
    assert reply.tool_calls[0].arguments == {"sensor": "temp_2A"}
    assert reply.usage == {"prompt_tokens": 10, "completion_tokens": 5}
    bad = parse_completion(completion({"tool_calls": [{"id": "y", "function": {
        "name": "get_readings", "arguments": "{not json"}}]}))
    assert bad.tool_calls[0].arguments == "{not json"


def test_client_sends_tools_and_auth():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=completion({"content": "hi"}))

    reply = client(handler).complete([{"role": "user", "content": "q"}],
                                     default_registry().schemas())
    assert reply.content == "hi"
    assert seen["url"] == "http://test/v1/chat/completions"
    assert seen["auth"] == "Bearer ollama"
    assert seen["body"]["model"] == "m" and len(seen["body"]["tools"]) == len(default_registry().tools)


def test_client_falls_back_to_json_protocol_when_tools_unsupported():
    bodies = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        bodies.append(body)
        if "tools" in body:
            return httpx.Response(400, json={"error": {
                "message": "registry.ollama.ai/library/x does not support tools"}})
        return httpx.Response(200, json=completion(
            {"content": '{"tool": "get_events", "args": {}}'}))

    model = client(handler)
    reply = model.complete([{"role": "system", "content": "S"},
                            {"role": "user", "content": "q"}], default_registry().schemas())
    assert model.native_tools is False and len(bodies) == 2
    assert "reply with only one JSON" in bodies[1]["messages"][0]["content"]
    assert normalize_reply(reply)[0].tool_calls[0].name == "get_events"


@pytest.mark.parametrize("handler, message", [
    (lambda r: httpx.Response(500, json={"error": "model crashed"}), "HTTP 500"),
    (lambda r: httpx.Response(200, json={"nope": 1}), "unexpected response"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused")), "cannot reach"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "timed out"),
])
def test_client_errors_become_model_errors(handler, message):
    with pytest.raises(ModelError, match=message):
        client(handler).complete([{"role": "user", "content": "q"}], [])


BAD_CALL = {"error": {"message": "error parsing tool call: raw='{\"title\":\"x\",\"}', "
                                 "err=unexpected end of JSON input"}}


def test_client_resamples_a_malformed_tool_call_once():
    """Ollama returns 500 when the model's tool-call JSON is malformed: a bad
    sample, so the client asks again (once by default)."""
    calls = []

    def flaky(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500, json=BAD_CALL)
        return httpx.Response(200, json=completion({"content": "ok"}))

    reply = client(flaky).complete([{"role": "user", "content": "q"}], [])
    assert (reply.content, reply.attempts, len(calls)) == ("ok", 2, 2)

    calls.clear()
    with pytest.raises(ModelError, match="after 2 attempts"):
        client(lambda r: (calls.append(1), httpx.Response(500, json=BAD_CALL))[1]).complete(
            [{"role": "user", "content": "q"}], [])
    assert len(calls) == 2
    calls.clear()
    with pytest.raises(ModelError, match="model crashed"):   # other 500s: no retry
        client(lambda r: (calls.append(1), httpx.Response(500, json={"error": "model crashed"}))[1]
               ).complete([{"role": "user", "content": "q"}], [])
    assert len(calls) == 1


def test_agent_runs_a_text_only_model_end_to_end(scenario_store):
    """A model with no native tools: calls a tool as JSON text, then answers."""
    store, sim = scenario_store("leak")
    turns = iter([
        '```json\n{"tool": "get_events", "args": {"kind": "leak_detected", '
        '"start": "2026-03-04 00:00"}}\n```',
        '{"tool": "final_answer", "args": {"answer": "leak_3 at 02:10", '
        '"status": "answered"}}',
    ])

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        if "tools" in body:
            return httpx.Response(400, json={"error": "model does not support tools"})
        return httpx.Response(200, json=completion({"content": next(turns)}))

    agent = Agent(client(handler), default_registry(), store, now=lambda: sim.now,
                  limits=Limits())
    result = agent.run("Was there a leak today?")
    assert (result.status, result.answer) == ("answered", "leak_3 at 02:10")
    assert result.evidence[0]["tool"] == "get_events" and result.evidence[0]["ok"]
