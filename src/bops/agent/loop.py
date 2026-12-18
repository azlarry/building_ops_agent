"""The agent loop (DESIGN_SPEC section 5), hand-written (decision D1).

Each iteration: build context -> call the model -> parse steps -> policy
check -> run the tool or queue it for approval -> observe -> repeat, until a
final answer or a limit. Every stop reason is recorded. `iter_run` yields
events as they happen (the web page streams them); `run` drives it to the end
and returns the RunResult.

Policy (section 8, bops.policy): read tools run; writes are queued for the
operator, and the run either continues without them (approval_mode
"continue", the default) or stops to wait ("pause"). Results of tools that
return outsider text are labelled as data and scanned by the injection guard.

Context (bops.context): every model call's messages come from the context
builder, under a token budget, with a manifest in the model_call span: the
memories and events chosen at the start, and how the conversation was
shortened to fit. A run that proposed or took an action leaves an episode in
memory.

Delegation: the operator's runs can hand a diagnosis task to the
diagnostician, a sub-agent run with read-only tools, its own limits and a
nested trace; its finding comes back as the delegate step's result. A sub-agent
that read untrusted text taints the parent run too.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from bops.agent.model import ChatModel, ModelError
from bops.agent.prompts import diagnostician_prompt, scheduled_brief, system_prompt
from bops.agent.steps import Step, control_tools, normalize_reply, parse_reply
from bops.context import Budget, ContextBuilder
from bops.memory import Memory
from bops.policy import (QUEUE, ApprovalQueue, Policy, RunState, annotate_answer,
                         describe_decisions, scan, wrap)
from bops.sim.clock import fmt
from bops.store import Store
from bops.tools.registry import Registry, Tier, ToolContext, ToolOutcome
from bops.trace.tracer import Tracer, new_id

# Stop reasons.
FINAL_ANSWER = "final_answer"
ASKED_OPERATOR = "asked_operator"
MAX_STEPS = "max_steps"
TIMEOUT = "timeout"
LOOP_DETECTED = "loop_detected"
BUDGET_EXHAUSTED = "budget_exhausted"
MODEL_ERROR = "model_error"
AWAITING_APPROVAL = "awaiting_approval"

NUDGE = ("Your last reply had no tool call and no answer. Call a tool, or call "
         "final_answer.")


@dataclass
class Limits:
    max_steps: int = 10          # tool calls + control steps
    timeout_s: float = 300.0     # wall clock for the run, not counting delegated work
    max_repeats: int = 2         # identical calls allowed; one more stops the run
    token_budget: int = 200_000  # prompt + completion tokens across the run
    observation_chars: int = 4000


@dataclass
class AgentEvent:
    type: str   # run_started | memory | model_reply | tool_call | policy | guard
    #             | tool_result | final
    data: dict[str, Any]


@dataclass
class RunResult:
    run_id: str
    question: str
    answer: str
    status: str
    stop_reason: str
    model: str
    actions_proposed: list[dict] = field(default_factory=list)
    actions_taken: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    memories_used: list[dict] = field(default_factory=list)  # id, kind, why
    steps: int = 0
    model_calls: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    duration_s: float = 0.0
    error: str | None = None
    tainted: bool = False        # read untrusted text (itself or through a sub-agent)
    parent_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class Agent:
    def __init__(self, model: ChatModel, registry: Registry, store: Store,
                 now: Callable[[], datetime], limits: Limits | None = None,
                 kind: str = "interactive", trace_dir: str | None = None,
                 policy: Policy | None = None, approval_mode: str = "continue",
                 memory: Memory | None = None, budget: Budget | None = None,
                 parent: tuple[str, str] | None = None,
                 subagent_limits: Limits | None = None,
                 subagent_budget: Budget | None = None):
        if approval_mode not in ("continue", "pause"):
            raise ValueError(f"approval_mode must be continue or pause, not {approval_mode!r}")
        self.model = model
        self.registry = registry
        self.store = store
        self.now = now
        self.limits = limits or Limits()
        self.kind = kind
        self.trace_dir = trace_dir
        self.policy = policy or Policy()
        self.approval_mode = approval_mode
        self.memory = memory or Memory(store)
        self.approvals = ApprovalQueue(store, self.memory)
        self.context = ContextBuilder(store, self.memory, budget)
        self.parent = parent        # (run id, span id) of the delegating run
        self.subagent_limits = subagent_limits or Limits(max_steps=6, timeout_s=180.0)
        self.subagent_budget = subagent_budget or self.context.budget

    def run(self, question: str, history: list[dict] | None = None) -> RunResult:
        result = None
        for event in self.iter_run(question, history):
            if event.type == "final":
                result = event.data["result"]
        assert result is not None
        return result

    def iter_run(self, question: str, history: list[dict] | None = None
                 ) -> Iterator[AgentEvent]:
        lim = self.limits
        run_id = new_id("r_")
        now = self.now()
        tracer = Tracer(self.store, run_id, self.trace_dir)
        root = tracer.start("run", self.kind, question=question, model=self.model.name,
                            sim_time=fmt(now))
        if self.parent:
            root.parent_id = self.parent[1]   # nest under the delegate step
        self._record_start(run_id, question, now)
        started = time.monotonic()
        delegated_s = 0.0   # time inside the diagnostician, which has its own limits
        extra = [scheduled_brief(self.store, now)] if self.kind == "scheduled" else []
        if self.kind == "interactive":  # tell it what the operator decided since
            decided = self.approvals.report_decisions(run_id)
            if decided:
                extra.append(describe_decisions(decided))
                root.attrs["decisions_reported"] = [d["id"] for d in decided]
        tools = self.registry.schemas() + control_tools(self.kind)
        prompt = diagnostician_prompt if self.kind == "subagent" else system_prompt
        rc = self.context.start(question=question, now=now, instructions=prompt(now),
                                tools=tools, extra=extra)
        tracer.end(tracer.start("context", "start", root, embed_error=self.memory.last_error,
                                **rc.trace_attrs(self.context.budget)))
        used = [h.brief() for h in rc.memories]
        transcript: list[dict] = []   # this run's steps; the builder fits them to the budget
        known = {t["function"]["name"] for t in tools}
        ctx = ToolContext(self.store, now, run_id, memory=self.memory)
        seen: Counter[str] = Counter()
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        evidence: list[dict] = []
        state = RunState(self.kind, now)
        proposed: list[dict] = []
        taken: list[dict] = []
        steps = model_calls = 0
        stop = answer = status = error = None
        yield AgentEvent("run_started", {"run_id": run_id, "question": question,
                                         "sim_time": fmt(now), "model": self.model.name})
        if used:
            yield AgentEvent("memory", {"hits": [{**u, "text": h.memory["text"]}
                                                 for u, h in zip(used, rc.memories)]})

        while stop is None:
            elapsed = time.monotonic() - started - delegated_s
            if steps >= lim.max_steps:
                stop = MAX_STEPS
            elif elapsed >= lim.timeout_s:
                stop = TIMEOUT
            elif usage["prompt_tokens"] + usage["completion_tokens"] >= lim.token_budget:
                stop = BUDGET_EXHAUSTED
            if stop:
                break

            messages, manifest = self.context.messages(rc, history or [], question, transcript)
            span = tracer.start("model_call", self.model.name, root, messages=len(messages),
                                manifest=manifest)
            try:
                reply = self.model.complete(messages, tools, timeout=lim.timeout_s - elapsed)
            except ModelError as e:
                tracer.end(span, error=str(e))
                stop, error = MODEL_ERROR, str(e)
                break
            model_calls += 1
            for k in usage:
                usage[k] += int(reply.usage.get(k, 0))
            raw_text = reply.content
            reply, fallback = normalize_reply(reply, known)
            tracer.end(span, tokens=reply.usage, tool_calls=len(reply.tool_calls),
                       json_fallback=fallback, preview=(raw_text or "")[:200],
                       reasoning=reply.reasoning, attempts=reply.attempts)
            yield AgentEvent("model_reply", {"content": reply.content,
                                             "reasoning": reply.reasoning,
                                             "tool_calls": len(reply.tool_calls),
                                             "json_fallback": fallback})
            transcript.append(reply.to_message())

            parsed = parse_reply(reply)
            if not parsed:
                steps += 1
                transcript.append({"role": "user", "content": NUDGE})
                continue

            for step in parsed:
                if steps >= lim.max_steps:
                    stop = MAX_STEPS
                    break
                steps += 1
                if step.kind == "final_answer":
                    stop, answer, status = FINAL_ANSWER, step.text, step.status
                    break
                if step.kind == "ask_operator":
                    stop, answer, status = ASKED_OPERATOR, step.text, "incomplete"
                    break
                if step.kind == "delegate":
                    dspan = tracer.start("delegate", "diagnostician", root, task=step.text)
                    yield AgentEvent("tool_call", {"name": "delegate",
                                                   "args": {"task": step.text},
                                                   "repeat": False})
                    outcome, sub_tainted = self._delegate(step.text, now, run_id,
                                                          dspan.span_id)
                    delegated_s += outcome.duration_ms / 1000
                    if sub_tainted:
                        state.observe_untrusted("delegate", [])
                    tracer.end(dspan, ok=outcome.ok, error=outcome.error,
                               subagent_run=(outcome.result or {}).get("subagent_run"))
                    step.name, step.args = "delegate", {"task": step.text}
                    result_id = self._save_result(run_id, step, outcome)
                    transcript.append(self._observation(step, outcome, result_id,
                                                        [] if sub_tainted else None))
                    evidence.append({"tool": "delegate", "args": step.args,
                                     "ok": outcome.ok, "result_id": result_id})
                    yield AgentEvent("tool_result", {"name": "delegate", "ok": outcome.ok,
                                                     "result": outcome.payload(),
                                                     "duration_ms": outcome.duration_ms})
                    continue

                key = f"{step.name}:{json.dumps(step.args, sort_keys=True, default=str)}"
                seen[key] += 1
                if seen[key] > lim.max_repeats:
                    stop = LOOP_DETECTED
                    break
                yield AgentEvent("tool_call", {"name": step.name, "args": step.args,
                                               "repeat": seen[key] > 1})
                tool = self.registry.get(step.name)
                decision = self.policy.decide(tool, step.args, state)
                tspan = tracer.start("tool_call", step.name, root, args=step.args)
                if decision.action == QUEUE:
                    outcome = self.approvals.propose(
                        self.registry, step.name, step.args, ctx, evidence=list(evidence),
                        reason=(reply.content or "")[:500], flags=decision.flags)
                else:
                    outcome = self.registry.call(step.name, step.args, ctx,
                                                 grant=decision.grant)
                findings = None
                if tool is not None and tool.untrusted_output and outcome.ok:
                    findings = scan(outcome.result)
                    state.observe_untrusted(step.name, findings)
                result_id = self._save_result(run_id, step, outcome)
                if decision.rule != "read_tier":
                    action = {"tool": step.name, "args": step.args, "rule": decision.rule,
                              "flags": list(decision.flags), "ok": outcome.ok}
                    if decision.action == QUEUE and outcome.ok:
                        action["approval_id"] = outcome.result["approval_id"]
                        action["args"] = outcome.result["args"]  # as validated and queued
                        proposed.append(action)
                    elif decision.action != QUEUE:
                        taken.append(action)
                    tracer.end(tracer.start("policy", decision.rule, tspan,
                                            decision=decision.action, **action))
                    yield AgentEvent("policy", {"decision": decision.action, **action})
                if findings:
                    tracer.end(tracer.start("guard", step.name, tspan, findings=findings))
                    yield AgentEvent("guard", {"tool": step.name, "findings": findings})
                tracer.end(tspan, ok=outcome.ok, error=outcome.error, result_id=result_id,
                           duration_ms=outcome.duration_ms)
                transcript.append(self._observation(step, outcome, result_id, findings))
                evidence.append({"tool": step.name, "args": step.args, "ok": outcome.ok,
                                 "result_id": result_id})
                yield AgentEvent("tool_result", {"name": step.name, "ok": outcome.ok,
                                                 "result": outcome.payload(),
                                                 "duration_ms": outcome.duration_ms})
                if (self.approval_mode == "pause" and decision.action == QUEUE
                        and outcome.ok):
                    stop, status = AWAITING_APPROVAL, "needs_approval"
                    answer = "Waiting for the operator's approval before going on: " + \
                        "; ".join(f"#{a['approval_id']} {a['tool']} "
                                  f"{json.dumps(a['args'], ensure_ascii=False)}"
                                  for a in proposed) + "."
                    break

        if status is None:
            status = "incomplete"
            answer = f"I could not finish this run (stopped: {stop})." + (
                f" Error: {error}" if error else "")
        if status == "answered" and proposed:
            status = "needs_approval"  # the answer depends on actions not yet run
        if stop != AWAITING_APPROVAL:  # (that answer is already the harness's own)
            answer, unbacked = annotate_answer(answer or "", proposed)
            if unbacked:
                root.attrs["unbacked_approval_refs"] = unbacked
        result = RunResult(run_id, question, answer or "", status, stop, self.model.name,
                           actions_proposed=proposed, actions_taken=taken,
                           evidence=evidence, memories_used=used, steps=steps,
                           model_calls=model_calls,
                           usage=usage, duration_s=round(time.monotonic() - started, 2),
                           error=error, tainted=state.tainted,
                           parent_id=self.parent[0] if self.parent else None)
        episode = self.memory.record_episode(
            run_id=run_id, kind=self.kind, question=question, now=now, proposed=proposed,
            taken=taken, tainted=state.tainted)
        tracer.end(root, status=status, stop_reason=stop, steps=steps, tokens=usage,
                   error=error, episode=episode and episode["id"])
        self._record_end(result)
        yield AgentEvent("final", {"result": result})

    # -- helpers ----------------------------------------------------------

    def _observation(self, step: Step, outcome: ToolOutcome, result_id: int | None,
                     untrusted: list[dict] | None = None) -> dict:
        """The tool message the model sees: the result as data (labelled when
        it holds outsider text), truncated, with a pointer to the full result
        in SQLite."""
        payload = outcome.payload()
        if untrusted is not None:
            payload = wrap(payload, untrusted)
        body: dict[str, Any] = {"tool": outcome.tool, "ok": outcome.ok, "result": payload}
        text = json.dumps(body, default=str)
        limit = self.limits.observation_chars
        if len(text) > limit:
            body["result"] = {"truncated": True, "full_result_id": result_id,
                              "preview": json.dumps(payload, default=str)[:limit]}
            text = json.dumps(body, default=str)
        return {"role": "tool", "tool_call_id": step.call_id, "content": text}

    def _save_result(self, run_id: str, step: Step, outcome: ToolOutcome) -> int:
        with self.store.tx() as conn:
            cur = conn.execute(
                "INSERT INTO tool_results (run_id, tool, args, result) VALUES (?, ?, ?, ?)",
                (run_id, step.name, json.dumps(step.args, default=str),
                 json.dumps(outcome.payload(), default=str)))
            return int(cur.lastrowid)

    def _delegate(self, task: str, now: datetime, run_id: str, span_id: str
                  ) -> tuple[ToolOutcome, bool]:
        """Run the diagnostician on `task`: read-only tools, its own limits,
        its trace nested under this run's delegate span."""
        t0 = time.monotonic()
        sub = Agent(self.model, self.registry.subset(tiers=[Tier.READ]), self.store,
                    now=lambda: now, limits=self.subagent_limits, kind="subagent",
                    trace_dir=self.trace_dir, policy=self.policy, memory=self.memory,
                    budget=self.subagent_budget, parent=(run_id, span_id))
        r = sub.run(task)
        ms = round((time.monotonic() - t0) * 1000, 1)
        if r.status != "answered":
            return ToolOutcome("delegate", False, error=f"the diagnostician did not "
                               f"finish ({r.stop_reason}): {r.answer[:300]}",
                               duration_ms=ms), r.tainted
        try:
            finding = json.loads(r.answer)
            assert isinstance(finding, dict)
        except (ValueError, AssertionError):
            finding = {"suspected_cause": r.answer, "evidence": [], "confidence": "unknown"}
        return ToolOutcome("delegate", True, {**finding, "subagent_run": r.run_id,
                                              "steps": r.steps}, duration_ms=ms), r.tainted

    def _record_start(self, run_id: str, question: str, now: datetime) -> None:
        with self.store.tx() as conn:
            conn.execute(
                "INSERT INTO runs (id, parent_id, started_at, sim_time, kind, question, "
                "model) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, self.parent[0] if self.parent else None,
                 datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 fmt(now), self.kind, question, self.model.name))

    def _record_end(self, r: RunResult) -> None:
        with self.store.tx() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, stop_reason = ?, answer = ?, result = ? "
                "WHERE id = ?",
                (r.status, r.stop_reason, r.answer, json.dumps(r.to_dict(), default=str),
                 r.run_id))
