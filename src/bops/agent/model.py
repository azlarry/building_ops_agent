"""Chat model interface and the scripted fake model used by tests.

Messages and tool schemas use the OpenAI chat-completions shape, since every
local server we target (Ollama, LM Studio, MLX) speaks it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


class ModelError(Exception):
    """The model endpoint failed (unreachable, bad response, timeout)."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict | str  # str when the model produced JSON we could not parse


@dataclass
class ModelReply:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning: str | None = None
    usage: dict[str, int] = field(default_factory=dict)  # prompt_tokens, completion_tokens
    attempts: int = 1   # model calls it took (a malformed tool call is resampled)

    def to_message(self) -> dict:
        """The assistant message to append to the conversation."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name,
                              "arguments": c.arguments if isinstance(c.arguments, str)
                              else json.dumps(c.arguments)}}
                for c in self.tool_calls
            ]
        return msg


class ChatModel(Protocol):
    name: str

    def complete(self, messages: list[dict], tools: list[dict],
                 timeout: float | None = None) -> ModelReply: ...


Script = ModelReply | Callable[[list[dict]], ModelReply] | Exception


class FakeModel:
    """Replays a script. Each entry is a ModelReply, a function of the
    messages so far that returns one (to answer from tool results), or an
    exception to raise."""

    name = "fake"

    def __init__(self, script: list[Script], usage: dict[str, int] | None = None):
        self.script = list(script)
        self.calls: list[tuple[list[dict], list[dict]]] = []
        self.usage = usage or {"prompt_tokens": 100, "completion_tokens": 20}
        self._n = 0

    def complete(self, messages: list[dict], tools: list[dict],
                 timeout: float | None = None) -> ModelReply:
        self.calls.append(([dict(m) for m in messages], tools))
        if not self.script:
            raise ModelError("fake model script exhausted")
        entry = self.script.pop(0)
        if isinstance(entry, Exception):
            raise entry
        reply = entry(messages) if callable(entry) else entry
        if not reply.usage:
            reply.usage = dict(self.usage)
        return reply

    # -- script helpers ---------------------------------------------------

    def _id(self) -> str:
        self._n += 1
        return f"call_{self._n}"

    @staticmethod
    def call(name: str, **args: Any) -> ModelReply:
        return ModelReply(tool_calls=[ToolCall(f"call_{name}", name, args)])

    @staticmethod
    def final(answer: str, status: str = "answered") -> ModelReply:
        return ModelReply(tool_calls=[ToolCall("call_final", "final_answer",
                                               {"answer": answer, "status": status})])

    @staticmethod
    def say(text: str) -> ModelReply:
        return ModelReply(content=text)


def last_tool_result(messages: list[dict]) -> Any:
    """The parsed result of the most recent tool message (for scripts)."""
    for m in reversed(messages):
        if m["role"] == "tool":
            return json.loads(m["content"])["result"]
    raise LookupError("no tool result yet")
