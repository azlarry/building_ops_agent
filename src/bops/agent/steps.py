"""Turn a model reply into steps: tool_call, ask_operator, delegate or
final_answer.

Control steps are offered to the model as tools (`final_answer`,
`ask_operator`), so a model with native tool calling ends a run the same way it
calls any tool. A reply that writes tool calls as JSON text is normalised into
native calls first (the JSON fallback). Other plain text is a final answer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from bops.agent.jsonsteps import extract_calls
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
DELEGATE_TOOL = {
    "type": "function",
    "function": {
        "name": "delegate",
        "description": "Hand one focused diagnosis task to the diagnostician sub-agent "
                       "(read-only tools, its own step limit). Returns its finding: "
                       "suspected cause, evidence and confidence.",
        "parameters": {
            "type": "object",
            "properties": {"task": {"type": "string",
                                    "description": "What to find out, with the zone, "
                                                   "devices and time window."}},
            "required": ["task"],
        },
    },
}

REPORT_FINDING_TOOL = {
    "type": "function",
    "function": {
        "name": "report_finding",
        "description": "Report your diagnosis to the assistant and end the task.",
        "parameters": {
            "type": "object",
            "properties": {
                "suspected_cause": {"type": "string"},
                "evidence": {"type": "array", "items": {"type": "string"},
                             "description": "Short items: sensor ids, times, values."},
                "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            },
            "required": ["suspected_cause", "evidence", "confidence"],
        },
    },
}

CONTROL_NAMES = {t["function"]["name"] for t in CONTROL_TOOLS} | {"delegate",
                                                                 "report_finding"}


def control_tools(kind: str) -> list[dict]:
    """The control steps a run of this kind is offered: the operator's runs
    can delegate; scheduled runs have nobody to ask; the sub-agent reports a
    finding instead of answering."""
    if kind == "subagent":
        return [REPORT_FINDING_TOOL]
    if kind == "scheduled":
        return [CONTROL_TOOLS[0]]
    return [*CONTROL_TOOLS, DELEGATE_TOOL]


@dataclass
class Step:
    kind: str                   # tool_call | ask_operator | delegate | final_answer
    name: str = ""              # tool name for tool_call
    args: dict | str = field(default_factory=dict)
    call_id: str = ""
    text: str = ""              # answer / question / task
    status: str = ""            # for final_answer
    source: str = "native"      # native | text


def normalize_reply(reply: ModelReply, known: set[str] | None = None
                    ) -> tuple[ModelReply, bool]:
    """If the reply has no native tool calls but its text holds JSON calls to
    `known` tools, return a copy with those as native calls. Second value:
    whether the fallback was used."""
    if reply.tool_calls:
        return reply, False
    calls = [c for c in extract_calls(reply.content)
             if known is None or c.name in known]
    if not calls:
        return reply, False
    return ModelReply(content=None, tool_calls=calls, reasoning=reply.reasoning,
                      usage=reply.usage, attempts=reply.attempts), True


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
        elif call.name == "report_finding":
            a = args if isinstance(args, dict) else {"suspected_cause": str(args)}
            steps.append(_final(json.dumps(a, ensure_ascii=False), "answered", call.id))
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
