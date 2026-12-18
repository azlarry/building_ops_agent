"""Client for any OpenAI-compatible chat-completions endpoint (Ollama, LM
Studio, MLX server). Plain httpx, no SDK.

Uses native tool calling. If the server says the model does not support tools,
the client switches to the JSON text protocol (bops.agent.jsonsteps) for the
rest of its life, and the step parser picks calls out of the text.

Ollama answers HTTP 500 "error parsing tool call" when the model's sampled
tool-call JSON is malformed (seen on gpt-oss:20b, docs/m5-memory-check.md).
That is a bad sample, not a server fault, so the client samples again, up to
`parse_retries` times; the reply records how many attempts it took.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from bops.agent.jsonsteps import to_text_protocol
from bops.agent.model import ModelError, ModelReply, ToolCall


class OpenAICompatModel:
    def __init__(self, base_url: str, model: str, api_key: str = "ollama",
                 temperature: float | None = None, native_tools: bool = True,
                 client: httpx.Client | None = None, default_timeout: float = 300.0,
                 parse_retries: int = 1):
        self.base_url = base_url.rstrip("/")
        self.name = model
        self.api_key = api_key
        self.temperature = temperature
        self.native_tools = native_tools
        self.default_timeout = default_timeout
        self.parse_retries = parse_retries
        self._client = client or httpx.Client()

    def complete(self, messages: list[dict], tools: list[dict],
                 timeout: float | None = None) -> ModelReply:
        attempt = 0
        while True:
            attempt += 1
            try:
                reply = self._complete(messages, tools, timeout)
            except _ToolsUnsupported:
                self.native_tools = False
                reply = self._complete(messages, tools, timeout)
            except _BadToolCall as e:
                if attempt > self.parse_retries:
                    raise ModelError(f"{e} (after {attempt} attempts)") from None
                continue
            reply.attempts = attempt
            return reply

    def _complete(self, messages: list[dict], tools: list[dict],
                  timeout: float | None) -> ModelReply:
        body: dict[str, Any] = {"model": self.name, "stream": False}
        if self.native_tools:
            body["messages"] = messages
            if tools:
                body["tools"] = tools
        else:
            body["messages"] = to_text_protocol(messages, tools)
        if self.temperature is not None:
            body["temperature"] = self.temperature
        t = max(1.0, min(timeout or self.default_timeout, self.default_timeout))
        try:
            resp = self._client.post(
                f"{self.base_url}/chat/completions", json=body, timeout=t,
                headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.TimeoutException:
            raise ModelError(f"model call timed out after {t:.0f}s") from None
        except httpx.HTTPError as e:
            raise ModelError(f"cannot reach {self.base_url}: {e}") from None
        if resp.status_code != 200:
            detail = _error_text(resp)
            if self.native_tools and tools and "tool" in detail.lower() \
                    and "support" in detail.lower():
                raise _ToolsUnsupported(detail)
            message = f"HTTP {resp.status_code} from {self.base_url}: {detail}"
            if "error parsing tool call" in detail.lower():
                raise _BadToolCall(message)
            raise ModelError(message)
        try:
            return parse_completion(resp.json())
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ModelError(f"unexpected response shape: {e}") from None


class _ToolsUnsupported(Exception):
    pass


class _BadToolCall(Exception):
    pass


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        err = data.get("error", data)
        return err.get("message", str(err)) if isinstance(err, dict) else str(err)
    except ValueError:
        return resp.text[:300]


def parse_completion(data: dict) -> ModelReply:
    msg = data["choices"][0]["message"]
    calls = []
    for i, c in enumerate(msg.get("tool_calls") or []):
        fn = c["function"]
        args: dict | str = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                pass  # keep the raw string; the registry reports it to the model
        calls.append(ToolCall(c.get("id") or f"call_{i}", fn["name"], args))
    usage = data.get("usage") or {}
    return ModelReply(
        content=msg.get("content") or None,
        tool_calls=calls,
        reasoning=msg.get("reasoning") or msg.get("reasoning_content") or None,
        usage={"prompt_tokens": int(usage.get("prompt_tokens", 0)),
               "completion_tokens": int(usage.get("completion_tokens", 0))},
    )
