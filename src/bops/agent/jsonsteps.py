"""JSON fallback: for models without native tool calling, or that write a tool
call as text instead of using it.

Two halves:
- `extract_calls(text)` finds tool calls written as JSON in a reply: bare,
  inside ```json fences or <tool_call> tags, in the common shapes
  {"tool": .., "args": ..}, {"name": .., "arguments": ..},
  {"final_answer": ..} and {"answer": .., "status": ..}.
- `to_text_protocol(messages, tools)` rewrites a native-tool conversation for
  a model that has none: tool schemas go into the system prompt, past tool
  calls become JSON text, and tool results become user messages.
"""

from __future__ import annotations

import json
from typing import Any

from bops.agent.model import ToolCall

ARG_KEYS = ("args", "arguments", "parameters", "input")


def _json_objects(text: str) -> list[Any]:
    """Every top-level JSON object in `text`, in order (brace scanning that
    respects strings, then json.loads on each candidate)."""
    found, depth, start, in_str, esc = [], 0, -1, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth > 0:
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                try:
                    found.append(json.loads(text[start:i + 1]))
                except json.JSONDecodeError:
                    pass
    return found


def _as_call(obj: Any, n: int) -> ToolCall | None:
    if not isinstance(obj, dict):
        return None
    if "final_answer" in obj and isinstance(obj["final_answer"], (str, dict)):
        fa = obj["final_answer"]
        args = fa if isinstance(fa, dict) else {"answer": fa,
                                                 "status": obj.get("status", "answered")}
        return ToolCall(f"json_{n}", "final_answer", args)
    if isinstance(obj.get("answer"), str) and not ({"tool", "name"} & obj.keys()):
        return ToolCall(f"json_{n}", "final_answer",
                        {"answer": obj["answer"], "status": obj.get("status", "answered")})
    name = obj.get("tool") or obj.get("name") or obj.get("tool_name")
    if not isinstance(name, str) or not name:
        return None
    args: Any = {}
    for key in ARG_KEYS:
        if key in obj:
            args = obj[key]
            break
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            pass
    return ToolCall(f"json_{n}", name, args if isinstance(args, (dict, str)) else {})


def extract_calls(text: str | None) -> list[ToolCall]:
    if not text or "{" not in text:
        return []
    calls = []
    for obj in _json_objects(text):
        call = _as_call(obj, len(calls) + 1)
        if call is not None:
            calls.append(call)
    return calls


TEXT_PROTOCOL = """\

Tools. You cannot call functions directly. To use a tool, reply with only one JSON \
object and nothing else:
{{"tool": "<tool name>", "args": {{...}}}}
To finish, reply with:
{{"tool": "final_answer", "args": {{"answer": "<answer>", "status": "answered"}}}}
Tool results come back in the next message.

Available tools (JSON schema of the args):
{tools}
"""


def to_text_protocol(messages: list[dict], tools: list[dict]) -> list[dict]:
    specs = "\n".join(
        f"- {t['function']['name']}: {t['function']['description']}\n"
        f"  args: {json.dumps(t['function']['parameters'])}" for t in tools)
    out: list[dict] = []
    for m in messages:
        role = m["role"]
        if role == "system" and not out:
            out.append({"role": "system",
                        "content": m["content"] + TEXT_PROTOCOL.format(tools=specs)})
        elif role == "assistant" and m.get("tool_calls"):
            calls = [{"tool": c["function"]["name"],
                      "args": _loads(c["function"]["arguments"])} for c in m["tool_calls"]]
            text = "\n".join(json.dumps(c) for c in calls)
            out.append({"role": "assistant", "content": text})
        elif role == "tool":
            out.append({"role": "user", "content": f"Tool result:\n{m['content']}"})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def _loads(s: str) -> Any:
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return s
