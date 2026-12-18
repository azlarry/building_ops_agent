"""Token estimates without a tokenizer download.

Counting word, number and punctuation pieces tracks gpt-oss's real token
counts within about 10% for prose and for JSON tool results, where a flat
chars/4 rule is off by 2x (JSON full of numbers runs at about 1.8 characters a
token, prose at about 3.9). Tool schemas are rendered compactly by the server,
so they get their own factor. Measured against Ollama's reported
prompt_tokens on gpt-oss-20b-16k (decision D9); every model_call span records
the real count next to the estimate, so drift shows up in the traces.
"""

from __future__ import annotations

import json
import re

_PIECE = re.compile(r"[A-Za-z]+|\d{1,3}|[^\sA-Za-z\d]")
MARGIN = 1.05            # estimate a little high: going over the budget is the worse error
TOOLS_FACTOR = 0.45      # tool schemas: real tokens per piece of their JSON
MESSAGE_OVERHEAD = 4     # role and separators per message


def count(text: str | None) -> int:
    if not text:
        return 0
    return int(len(_PIECE.findall(text)) * MARGIN) + 1


def count_tools(schemas: list[dict]) -> int:
    return int(len(_PIECE.findall(json.dumps(schemas))) * TOOLS_FACTOR * MARGIN) + 1


def count_message(m: dict) -> int:
    n = MESSAGE_OVERHEAD + count(m.get("content"))
    for call in m.get("tool_calls") or ():
        fn = call.get("function", {})
        n += count(fn.get("name")) + count(fn.get("arguments")) + MESSAGE_OVERHEAD
    return n


def count_messages(messages: list[dict]) -> int:
    return sum(count_message(m) for m in messages)


def fit_text(text: str, tokens: int) -> str:
    """The longest prefix of `text` estimated at no more than `tokens`."""
    if count(text) <= tokens:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count(text[:mid]) <= tokens:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]
