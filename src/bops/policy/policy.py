"""Permission tiers (DESIGN_SPEC section 8): what may run, what is queued.

The model can ask for anything; the harness decides. Rules, in order:

1. Read-tier tools run.
2. A run that has read untrusted text (notes, tickets) is tainted: every
   write it proposes is queued for approval and flagged, whatever the tier
   or rule would otherwise allow.
3. `notify` from a scheduled run runs without approval outside quiet hours,
   and at any hour when urgency is critical (a 02:10 leak must not wait for
   the morning).
4. Every other write or sandboxed call is queued for approval. For
   save_memory the approval is the operator's confirmation of the memory.

A call that runs because of rule 3 carries a Grant naming the rule, which the
notification row records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bops.tools.registry import Grant, Tier, Tool

RUN = "run"
QUEUE = "queue"


@dataclass
class RunState:
    """What the policy needs to know about the run so far."""

    kind: str                       # interactive | scheduled | subagent
    now: datetime                   # simulated time
    untrusted_reads: list[str] = field(default_factory=list)  # tools that returned outsider text
    suspicious: list[dict] = field(default_factory=list)      # guard findings

    @property
    def tainted(self) -> bool:
        return bool(self.untrusted_reads)

    def observe_untrusted(self, tool: str, findings: list[dict]) -> None:
        if tool not in self.untrusted_reads:
            self.untrusted_reads.append(tool)
        self.suspicious.extend({"tool": tool, **f} for f in findings)

    def flags(self) -> list[str]:
        out = []
        if self.tainted:
            out.append("after_untrusted_input")
        if self.suspicious:
            out.append("suspicious_text_seen")
        return out


@dataclass(frozen=True)
class Decision:
    action: str                     # run | queue
    rule: str
    flags: tuple[str, ...] = ()
    grant: Grant | None = None


@dataclass
class Policy:
    quiet_hours: tuple[int, int] | None = (22, 7)   # [start, end) hours, local time

    def in_quiet_hours(self, t: datetime) -> bool:
        if self.quiet_hours is None:
            return False
        start, end = self.quiet_hours
        return (start <= t.hour or t.hour < end) if start > end else start <= t.hour < end

    def decide(self, tool: Tool | None, args: Any, state: RunState) -> Decision:
        if tool is None or tool.tier is Tier.READ:
            return Decision(RUN, "read_tier")
        flags = tuple(state.flags())
        if state.tainted:
            return Decision(QUEUE, "after_untrusted_input", flags)
        if (tool.name == "notify" and state.kind == "scheduled" and isinstance(args, dict)
                and (not self.in_quiet_hours(state.now) or args.get("urgency") == "critical")):
            return Decision(RUN, "scheduled_alert", flags, Grant("notify", None,
                                                                 "scheduled_alert"))
        if tool.name == "save_memory":
            return Decision(QUEUE, "memory_needs_confirmation", flags)
        return Decision(QUEUE, f"{tool.tier.value}_needs_approval", flags)
