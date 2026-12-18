"""Turn a model reply into steps: tool_call, ask_operator, delegate or
final_answer.

Control steps are offered to the model as tools (`final_answer`,
`ask_operator`), so a model with native tool calling ends a run the same way it
calls any tool. Plain text with no tool call is taken as a final answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from bops.agent.model import ModelReply

STATUSES = ("answered", "needs_approval", "cannot_answer", "refused", "incomplete")
MODEL_STATUSES = ("answered", "cannot_answer", "refused")  # the model may choose these

CONTROL_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "final_answer",
            "description": "Give the final answer to the operator and end the run.",
            "parameters": {
                "type": "object",
                "properties": {
                    "answer": {"type": "string",
                               "description": "The answer, with the evidence it rests on."},
                    "status": {"type": "string", "enum": list(MODEL_STATUSES),
                               "description": "answered; cannot_answer if the data "
                                              "cannot answer it (e.g. no such sensor); "
                                              "refused if it should not be done."},
                },
                "required": ["answer", "status"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_operator",
            "description": "Ask the operator a clarifying question and pause the run.",
            "parameters": {
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
        },
    },
]
CONTROL_NAMES = {t["function"]["name"] for t in CONTROL_TOOLS} | {"delegate"}


@dataclass
class Step:
    kind: str                   # tool_call | ask_operator | delegate | final_answer
    name: str = ""              # tool name for tool_call
    args: dict | str = field(default_factory=dict)
    call_id: str = ""
    text: str = ""              # answer / question / task
    status: str = ""            # for final_answer
    source: str = "native"      # native | text | json_fallback


def parse_reply(reply: ModelReply) -> list[Step]:
    """All steps in one reply, in order. Empty if the reply has nothing usable."""
    steps: list[Step] = []
    for call in reply.tool_calls:
        args = call.arguments
        if call.name == "final_answer":
            a = args if isinstance(args, dict) else {"answer": str(args)}
            steps.append(_final(str(a.get("answer", "")), a.get("status"), call.id))
        elif call.name == "ask_operator":
            a = args if isinstance(args, dict) else {"question": str(args)}
            steps.append(Step("ask_operator", call_id=call.id,
                              text=str(a.get("question", ""))))
        elif call.name == "delegate":
            a = args if isinstance(args, dict) else {"task": str(args)}
            steps.append(Step("delegate", call_id=call.id, text=str(a.get("task", ""))))
        else:
            steps.append(Step("tool_call", name=call.name, args=args, call_id=call.id))
    if steps:
        return steps
    text = (reply.content or "").strip()
    if text:
        return [_final(text, "answered", "", source="text")]
    return []


def _final(answer: str, status: Any, call_id: str, source: str = "native") -> Step:
    status = status if status in MODEL_STATUSES else "answered"
    return Step("final_answer", call_id=call_id, text=answer, status=status, source=source)
