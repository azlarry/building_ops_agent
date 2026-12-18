"""In-process tool registry.

A tool is a typed function: a pydantic model for its arguments, a tier, and a
timeout. The registry turns tools into OpenAI-style function schemas, validates
arguments, runs the function with a timeout, and always returns a ToolOutcome:
a tool never raises into the agent loop.

Tiers are enforced here, not in the prompt: a tool above the read tier runs
only when the call carries a Grant for it. Grants come from the policy layer
(bops.policy): an operator's approval, or a policy rule such as scheduled
alerts outside quiet hours. Without one the registry refuses the call.
"""

from __future__ import annotations

import concurrent.futures as cf
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Callable, Iterable

from pydantic import BaseModel, ValidationError

from bops.store import Store


class Tier(StrEnum):
    READ = "read"
    WRITE = "write"
    SANDBOXED = "sandboxed"


class ToolError(Exception):
    """An expected failure the model should see and can recover from
    (unknown sensor, bad time range...)."""


@dataclass(frozen=True)
class Grant:
    """Permission to run one write call. Created only by bops.policy."""

    tool: str
    approval_id: int | None = None   # the approved queue entry, if any
    rule: str = "operator_approval"  # or the policy rule that allowed it


@dataclass
class ToolContext:
    store: Store
    now: datetime        # simulated time: tools never see the future
    run_id: str = ""
    grant: Grant | None = None  # set by the registry when a write runs
    memory: Any = None          # bops.memory.Memory, for the memory tools


@dataclass
class Tool:
    name: str
    description: str
    tier: Tier
    params: type[BaseModel]
    fn: Callable[[ToolContext, Any], Any]
    timeout_s: float = 10.0
    untrusted_output: bool = False  # result may carry text written by outsiders
    # For writes: what the call would change, computed when it is proposed and
    # shown to the operator with the approval. May raise ToolError to refuse
    # the proposal (e.g. a memory that would silently duplicate another).
    preview: Callable[[ToolContext, Any], dict | None] | None = None

    def schema(self) -> dict:
        params = self.params.model_json_schema()
        description = self.description
        if self.tier is not Tier.READ:
            description = ("Needs approval: the harness queues this call for the "
                           "operator, and it does not run until approved. "
                           + description)
        params.pop("title", None)
        for prop in params.get("properties", {}).values():
            prop.pop("title", None)
            # Optional[X] -> plain X: shorter, and easier for small models.
            variants = prop.get("anyOf")
            if variants and {"type": "null"} in variants and len(variants) == 2:
                prop.pop("anyOf")
                prop.update(next(v for v in variants if v != {"type": "null"}))
            if prop.get("default", 0) is None:
                prop.pop("default")
        return {
            "type": "function",
            "function": {"name": self.name, "description": description,
                         "parameters": params},
        }


@dataclass
class ToolOutcome:
    tool: str
    ok: bool
    result: Any = None
    error: str | None = None
    duration_ms: float = 0.0

    def payload(self) -> Any:
        return self.result if self.ok else {"error": self.error}


_EXECUTOR = cf.ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool")


@dataclass
class Registry:
    tools: dict[str, Tool] = field(default_factory=dict)

    def register(self, tool: Tool) -> Tool:
        if tool.name in self.tools:
            raise ValueError(f"tool {tool.name!r} already registered")
        self.tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)

    def names(self) -> list[str]:
        return list(self.tools)

    def subset(self, names: Iterable[str] | None = None,
               tiers: Iterable[Tier] | None = None) -> "Registry":
        """A narrower registry, e.g. read-only tools for a sub-agent."""
        keep = set(names) if names is not None else None
        allowed = set(tiers) if tiers is not None else None
        return Registry({n: t for n, t in self.tools.items()
                         if (keep is None or n in keep)
                         and (allowed is None or t.tier in allowed)})

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def validate(self, name: str, args: dict | str | None) -> tuple[BaseModel | None, str | None]:
        """Parse arguments for `name`: (parsed, None) or (None, error)."""
        tool = self.tools.get(name)
        if tool is None:
            return None, f"unknown tool {name!r}; available: {', '.join(self.tools)}"
        if isinstance(args, str):
            return None, f"arguments are not valid JSON: {args[:200]!r}"
        try:
            return tool.params.model_validate(args or {}), None
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}"
                for err in e.errors())
            return None, f"invalid arguments for {name}: {problems}"

    def call(self, name: str, args: dict | str | None, ctx: ToolContext,
             grant: Grant | None = None) -> ToolOutcome:
        started = time.perf_counter()

        def done(ok: bool, result: Any = None, error: str | None = None) -> ToolOutcome:
            ms = (time.perf_counter() - started) * 1000
            return ToolOutcome(name, ok, result, error, round(ms, 1))

        parsed, error = self.validate(name, args)
        if error:
            return done(False, error=error)
        tool = self.tools[name]
        if tool.tier is not Tier.READ:
            if grant is None or grant.tool != name:
                return done(False, error=f"{name} is a {tool.tier.value} tool: it runs "
                                         "only with an operator's approval")
            ctx = replace(ctx, grant=grant)
        future = _EXECUTOR.submit(tool.fn, ctx, parsed)
        try:
            return done(True, result=future.result(timeout=tool.timeout_s))
        except cf.TimeoutError:
            return done(False, error=f"{name} timed out after {tool.timeout_s:g}s")
        except ToolError as e:
            return done(False, error=str(e))
        except Exception as e:  # a bug in a tool must not kill the run
            return done(False, error=f"{name} failed: {type(e).__name__}: {e}")
