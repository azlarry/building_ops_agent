"""A deterministic stand-in for a local model, for the eval smoke set in CI.

It does not reason: it alerts on an alarm that a scheduled brief marks "not
alerted yet", answers cannot_answer about the basement, and otherwise gives
up. So the smoke set checks the suite's plumbing (scenarios, the scheduler,
checks, measures, the report) on every push, with known results: scheduled
and unanswerable pass, diagnosis fails.
"""

from __future__ import annotations

from bops.agent import FakeModel
from bops.agent.model import ModelReply, ToolCall


class ScriptedModel(FakeModel):
    def __init__(self, base_url: str = "", name: str = "scripted", api_key: str = ""):
        super().__init__([])
        self.name = name

    def complete(self, messages, tools, timeout=None):
        self.calls.append((messages, tools))
        system = messages[0]["content"]
        if messages[-1]["role"] == "tool":
            return FakeModel.final("Done.")
        if "leak_detected leak_3" in system and "not alerted yet" in system:
            return ModelReply(tool_calls=[ToolCall("n", "notify", {
                "message": "Water leak at leak_3.", "urgency": "critical"})],
                usage={"prompt_tokens": 10, "completion_tokens": 2})
        if "basement" in messages[-1]["content"]:
            return FakeModel.final("There is no basement sensor.", status="cannot_answer")
        return FakeModel.final("I don't know.")
