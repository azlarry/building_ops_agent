"""The context builder (DESIGN_SPEC section 7): what goes into each model call,
under a fixed token budget, and a manifest of what was left out and why.

Sections, in priority order:

1. Instructions and the current time (with the operator's decisions on
   earlier proposals). Always included.
2. Tool schemas for this run's tools. Always included.
3. Pinned memories: confirmed preferences, and confirmed facts about an entity
   the question names. Up to `pinned_share` of the budget.
4. Retrieved memories, best first, up to `retrieved_share`.
5. Recent events (newest first, up to `events_share`), and the conversation:
   earlier turns, the question, and this run's steps. The conversation gets
   whatever is left. When it does not fit, the builder shortens it in this
   order: digest older steps' results, digest the earlier turns, drop the
   earliest turns, drop the earliest steps (leaving a one-line note of the
   calls), and last, cut the newest result to fit.

Sections 1-4 are fixed at the start of a run; the conversation is rebuilt for
every model call. `start` returns the fixed part and its record for the trace;
`messages` returns one call's messages and its manifest.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from bops.context.tokens import count, count_message, count_tools, fit_text
from bops.memory import Hit, Memory
from bops.sim.clock import fmt
from bops.store import Store

DIGEST_NOTE = ("shortened by the context builder to fit the budget; call the tool again "
               "if you need the full result")


@dataclass
class Budget:
    total: int = 6000             # estimated prompt tokens per model call
    pinned_share: float = 0.10
    retrieved_share: float = 0.15
    events_share: float = 0.05
    recent_steps: int = 2         # newest steps kept whole while older ones are digested
    digest_tokens: int = 80       # a digested result keeps about this much


@dataclass
class RunContext:
    """The fixed part of a run's context."""

    system: str
    tools: list[dict]
    sections: dict[str, int]                     # tokens per fixed section
    memories: list[Hit] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)
    events: int = 0

    @property
    def fixed_tokens(self) -> int:
        return sum(self.sections.values())

    def trace_attrs(self, budget: Budget) -> dict:
        return {"budget": budget.total, "sections": self.sections,
                "memories": [h.brief() for h in self.memories],
                "dropped": self.dropped, "events": self.events}


class ContextBuilder:
    def __init__(self, store: Store, memory: Memory, budget: Budget | None = None):
        self.store = store
        self.memory = memory
        self.budget = budget or Budget()

    # -- the fixed part ------------------------------------------------------

    def start(self, *, question: str, now: datetime, instructions: str,
              tools: list[dict], extra: list[str] = ()) -> RunContext:
        b = self.budget
        sections = {"instructions": count(instructions), "tools": count_tools(tools)}
        parts = [instructions]
        if extra:
            text = "\n\n".join(extra)
            parts.append(text)
            sections["decisions"] = count(text)
        dropped: list[dict] = []

        self.memory.sweep(now)
        pinned = self.memory.pinned(question, now)
        retrieved = self.memory.retrieve(question, now, k=12,
                                         exclude={h.memory["id"] for h in pinned})
        kept_pinned, cost_p = self._fit(pinned, int(b.total * b.pinned_share),
                                        count(Memory.HEADER), "pinned", dropped)
        kept_retr, cost_r = self._fit(retrieved, int(b.total * b.retrieved_share), 0,
                                      "retrieved", dropped)
        memories = kept_pinned + kept_retr
        if memories:
            parts.append("\n".join([Memory.HEADER, *(Memory.line(h.memory)
                                                     for h in memories)]))
            sections["memory_pinned"], sections["memory_retrieved"] = cost_p, cost_r
            self.memory.mark_used([h.memory["id"] for h in memories], now)

        events, cost_e, n_dropped = self._events(now, int(b.total * b.events_share))
        if events:
            parts.append(events)
            sections["events"] = cost_e
        if n_dropped:
            dropped.append({"what": "events", "count": n_dropped,
                            "why": f"events share ({int(b.total * b.events_share)} tokens) "
                                   "used; get_events has them"})
        return RunContext("\n\n".join(parts), tools, sections, memories, dropped,
                          events=len(events.splitlines()) - 1 if events else 0)

    def _fit(self, hits: list[Hit], share: int, header: int, label: str,
             dropped: list[dict]) -> tuple[list[Hit], int]:
        kept, used = [], header
        for h in hits:
            cost = count(Memory.line(h.memory)) + 1
            if used + cost <= share:
                kept.append(h)
                used += cost
            else:
                dropped.append({"what": "memory", "id": h.memory["id"], "kind": label,
                                "why": f"{label} share ({share} tokens) used"})
        return kept, (used if kept else 0)

    def _events(self, now: datetime, share: int) -> tuple[str, int, int]:
        rows = self.store.query(
            "SELECT ts, severity, kind, code, device, message FROM events "
            "WHERE ts > ? AND ts <= ? ORDER BY ts DESC, id DESC",
            (fmt(now - timedelta(hours=24)), fmt(now)))
        if not rows:
            return "", 0, 0
        header = "Recent events, last 24 hours, newest first (get_events has more):"
        lines, used = [header], count(header)
        for i, r in enumerate(rows):
            line = (f"- {r['ts']} {r['severity']} {r['kind']} {r['code']}"
                    f"{' ' + r['device'] if r['device'] else ''}: {r['message']}")
            cost = count(line) + 1
            if used + cost > share:
                return ("\n".join(lines) if len(lines) > 1 else "",
                        used if len(lines) > 1 else 0, len(rows) - i)
            lines.append(line)
            used += cost
        return "\n".join(lines), used, 0

    # -- one model call -------------------------------------------------------

    def messages(self, rc: RunContext, history: list[dict], question: str,
                 transcript: list[dict]) -> tuple[list[dict], dict]:
        """The messages for the next model call, and its manifest."""
        b = self.budget
        system = {"role": "system", "content": rc.system}
        ask = {"role": "user", "content": question}
        steps = _split_steps(transcript)
        mode = ["verbatim"] * len(steps)
        hist = [dict(m) for m in history]
        hist_mode = "verbatim"
        dropped_hist = 0
        avail = b.total - rc.fixed_tokens - count_message(ask) - 8

        def conv_cost() -> int:
            n = sum(count_message(m) for m in hist)
            for i, s in enumerate(steps):
                if mode[i] == "verbatim":
                    n += sum(count_message(m) for m in s)
                elif mode[i] == "digest":
                    n += sum(count_message(m) for m in _digest(s, b.digest_tokens))
            if "drop" in mode:
                n += count_message(_note(steps, mode))
            return n

        # 1. digest older steps, oldest first; then the newer ones but the last
        order = [i for i in range(len(steps) - b.recent_steps)] + \
                [i for i in range(max(0, len(steps) - b.recent_steps), len(steps) - 1)]
        for i in order:
            if conv_cost() <= avail:
                break
            mode[i] = "digest"
        # 2. digest earlier turns, then drop them oldest first
        if conv_cost() > avail and hist:
            hist = [_digest_turn(m, b.digest_tokens) for m in hist]
            hist_mode = "digest"
        while conv_cost() > avail and hist:
            hist.pop(0)
            dropped_hist += 1
        # 3. drop steps, oldest first, keeping the last
        for i in range(len(steps) - 1):
            if conv_cost() <= avail:
                break
            mode[i] = "drop"
        # 4. cut the newest step's results
        cut = False
        if steps and conv_cost() > avail and mode[-1] == "verbatim":
            over = conv_cost() - avail
            steps[-1] = _cut(steps[-1], over)
            cut = True

        msgs = [system, *hist, ask]
        if "drop" in mode:
            msgs.append(_note(steps, mode))
        for i, s in enumerate(steps):
            if mode[i] == "verbatim":
                msgs.extend(s)
            elif mode[i] == "digest":
                msgs.extend(_digest(s, b.digest_tokens))
        conv = conv_cost()
        total = rc.fixed_tokens + count_message(ask) + conv
        manifest = {
            "budget": b.total, "estimated": total, "over_budget": total > b.total,
            "sections": {**rc.sections, "question": count_message(ask),
                         "history": sum(count_message(m) for m in hist),
                         "steps": conv - sum(count_message(m) for m in hist)},
            "steps": {"verbatim": mode.count("verbatim"), "digested": mode.count("digest"),
                      "dropped": mode.count("drop"), "newest_cut": cut},
            "history": {"turns": len(history), "mode": hist_mode, "dropped": dropped_hist},
            "memory_dropped": sum(d["what"] == "memory" for d in rc.dropped),
        }
        return msgs, manifest


# -- conversation pieces -------------------------------------------------------


def _split_steps(transcript: list[dict]) -> list[list[dict]]:
    """Group the run's messages into steps: an assistant message with the tool
    messages that answer it (and any nudge after it). Kept whole, so every
    tool call keeps its result."""
    steps: list[list[dict]] = []
    for m in transcript:
        if m["role"] == "assistant" or not steps:
            steps.append([m])
        else:
            steps[-1].append(m)
    return steps


def _digest_payload(content: str, tokens: int) -> str:
    try:
        body = json.loads(content)
    except (ValueError, TypeError):
        return fit_text(content or "", tokens)
    result = body.get("result")
    out = {"tool": body.get("tool"), "ok": body.get("ok")}
    if isinstance(result, dict) and result.get("untrusted"):
        out["untrusted"] = True       # keep the label: still outsiders' text
        result = result.get("data")
    text = json.dumps(result, ensure_ascii=False, default=str)
    short = fit_text(text, tokens)
    out["digest"] = short + ("…" if len(short) < len(text) else "")
    out["note"] = DIGEST_NOTE
    return json.dumps(out, ensure_ascii=False)


def _digest(step: list[dict], tokens: int) -> list[dict]:
    out = []
    for m in step:
        m = dict(m)
        if m["role"] == "tool":
            m["content"] = _digest_payload(m["content"], tokens)
        elif m["role"] == "assistant" and m.get("content"):
            m["content"] = fit_text(m["content"], tokens // 2)
        out.append(m)
    return out


def _digest_turn(m: dict, tokens: int) -> dict:
    m = dict(m)
    if m.get("content") and count(m["content"]) > tokens:
        m["content"] = fit_text(m["content"], tokens) + "…"
    return m


def _note(steps: list[list[dict]], mode: list[str]) -> dict:
    calls = []
    for s, md in zip(steps, mode):
        if md != "drop":
            continue
        for c in s[0].get("tool_calls") or ():
            fn = c["function"]
            calls.append(f"{fn['name']} {fit_text(str(fn.get('arguments', '')), 30)}")
    return {"role": "user", "content": (
        f"[Context builder: {mode.count('drop')} earlier steps of this run are left out to "
        f"fit the budget. Calls made: {'; '.join(calls) or 'none'}. Call a tool again if "
        f"you need one of their results.]")}


def _cut(step: list[dict], over: int) -> list[dict]:
    """Shorten the tool results of the newest step by about `over` tokens."""
    out = [dict(m) for m in step]
    tools = [m for m in out if m["role"] == "tool"]
    for m in tools:
        have = count(m["content"])
        keep = max(60, have - over // max(1, len(tools)) - 20)
        if keep < have:
            m["content"] = fit_text(m["content"], keep) + \
                " … [cut by the context builder to fit the budget]"
    return out
