"""The approval queue: proposed writes wait here for the operator.

Each entry holds the full proposed call (validated arguments), the reason,
the evidence (the tool calls the run made before proposing it), the policy
flags and the tool's preview of what it would change. The operator approves or rejects it; an approved call runs once,
with a Grant for that entry, and its result is stored with the decision. The
next interactive run is told every decision it has not heard about yet, and
the episode memory of the proposing run records the decision.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from bops.memory import Memory
from bops.sim.clock import fmt, parse
from bops.store import Store
from bops.tools.registry import Grant, Registry, ToolContext, ToolError, ToolOutcome
from bops.trace.tracer import Tracer


class ApprovalError(Exception):
    pass


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(r) -> dict:
    d = dict(r)
    for k in ("args", "evidence", "flags", "result", "preview"):
        if d.get(k) is not None:
            d[k] = json.loads(d[k])
    return d


class ApprovalQueue:
    def __init__(self, store: Store, memory: Memory | None = None):
        self.store = store
        self.memory = memory or Memory(store)  # episodes record the decisions

    # -- proposing ------------------------------------------------------------

    def propose(self, registry: Registry, name: str, args: Any, ctx: ToolContext, *,
                reason: str = "", evidence: list[dict] | None = None,
                flags: tuple[str, ...] | list[str] = ()) -> ToolOutcome:
        """Queue a write call. Invalid arguments are returned as an error now,
        so the queue only holds calls that can run, and so is a refusal from
        the tool's preview. An identical call already pending is not queued
        twice."""
        parsed, error = registry.validate(name, args)
        if error:
            return ToolOutcome(name, False, error=error)
        preview = None
        tool = registry.get(name)
        if tool is not None and tool.preview is not None:
            try:
                preview = tool.preview(ctx, parsed) or None
            except ToolError as e:
                return ToolOutcome(name, False, error=str(e))
        clean = parsed.model_dump()
        reason = (clean.pop("reason", "") or reason or "(no reason given)").strip()
        args_json = json.dumps(clean, sort_keys=True, default=str)
        with self.store.tx() as conn:
            row = conn.execute("SELECT id FROM approvals WHERE status = 'pending' AND "
                               "tool = ? AND args = ?", (name, args_json)).fetchone()
            duplicate = row is not None
            if duplicate:
                approval_id = row["id"]
            else:
                approval_id = conn.execute(
                    "INSERT INTO approvals (run_id, created_at, sim_time, tool, args, reason, "
                    "evidence, flags, preview) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ctx.run_id, _utc(), fmt(ctx.now), name, args_json, reason,
                     json.dumps(evidence or [], default=str), json.dumps(list(flags)),
                     json.dumps(preview, default=str) if preview else None)
                ).lastrowid
        return ToolOutcome(name, True, {
            "status": "pending_approval", "approval_id": approval_id, "executed": False,
            "already_pending": duplicate, "tool": name, "args": clean,
            **({"preview": preview} if preview else {}),
            "message": f"Queued as approval #{approval_id}; it has NOT run. It runs only "
                       f"if the operator approves it. Tell the operator it is waiting."})

    # -- reading --------------------------------------------------------------

    def get(self, approval_id: int) -> dict | None:
        r = self.store.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        return _row(r) if r else None

    def list(self, status: str | None = "pending", limit: int = 50) -> list[dict]:
        sql, params = "SELECT * FROM approvals", ()
        if status:
            sql, params = sql + " WHERE status = ?", (status,)
        return [_row(r) for r in self.store.query(sql + " ORDER BY id DESC LIMIT ?",
                                                  (*params, limit))]

    # -- deciding -------------------------------------------------------------

    def decide(self, approval_id: int, approve: bool, registry: Registry, *,
               by: str = "operator", note: str = "") -> dict:
        """Approve (and run) or reject a pending entry. Each entry is decided
        once: a second decision raises ApprovalError and runs nothing."""
        status = "approved" if approve else "rejected"
        with self.store.tx() as conn:
            row = conn.execute("SELECT status FROM approvals WHERE id = ?",
                               (approval_id,)).fetchone()
            if row is None:
                raise ApprovalError(f"no approval #{approval_id}")
            if row["status"] != "pending":
                raise ApprovalError(f"approval #{approval_id} is already {row['status']}")
            conn.execute("UPDATE approvals SET status = ?, decided_at = ?, decided_by = ?, "
                         "note = ? WHERE id = ?", (status, _utc(), by, note, approval_id))
        entry = self.get(approval_id)
        now = parse(self.store.get_meta("now"))
        if approve:
            ctx = ToolContext(self.store, now, entry["run_id"], memory=self.memory)
            outcome = registry.call(entry["tool"], entry["args"], ctx,
                                    grant=Grant(entry["tool"], approval_id))
            result = {"ok": outcome.ok, "result": outcome.payload(), "sim_time": fmt(now)}
            with self.store.tx() as conn:
                conn.execute("UPDATE approvals SET result = ? WHERE id = ?",
                             (json.dumps(result, default=str), approval_id))
            entry["result"] = result
        self._trace(entry)
        self.memory.record_decision(entry, now)
        return entry

    def _trace(self, entry: dict) -> None:
        """Add the decision to the trace of the run that proposed it."""
        root = self.store.query_one("SELECT span_id FROM traces WHERE run_id = ? AND "
                                    "kind = 'run'", (entry["run_id"],))
        tracer = Tracer(self.store, entry["run_id"])
        span = tracer.start("approval", f"#{entry['id']} {entry['tool']}", None,
                            decision=entry["status"], by=entry["decided_by"],
                            note=entry["note"], result=entry.get("result"))
        span.parent_id = root["span_id"] if root else None
        tracer.end(span)

    # -- feeding decisions back ----------------------------------------------

    def report_decisions(self, run_id: str) -> list[dict]:
        """Decided entries no run has been told about yet; marks them told."""
        with self.store.tx() as conn:
            rows = conn.execute("SELECT * FROM approvals WHERE status != 'pending' AND "
                                "reported_run_id IS NULL ORDER BY id").fetchall()
            conn.executemany("UPDATE approvals SET reported_run_id = ? WHERE id = ?",
                             [(run_id, r["id"]) for r in rows])
        return [_row(r) for r in rows]


def describe_decisions(entries: list[dict]) -> str:
    """The decisions as text for the model."""
    lines = ["Operator decisions on actions proposed in earlier runs:"]
    for e in entries:
        call = f"#{e['id']} {e['tool']} {json.dumps(e['args'], ensure_ascii=False)}"
        if e["status"] == "approved":
            res = e.get("result") or {}
            outcome = "ran ok" if res.get("ok") else f"failed: {res.get('result')}"
            lines.append(f"- {call}: approved by {e['decided_by']}; {outcome}.")
        else:
            lines.append(f"- {call}: rejected by {e['decided_by']}"
                         + (f" (note: {e['note']})" if e.get("note") else "") + ".")
    return "\n".join(lines)


# "approval 3", "approval #3", or a bare "#3" (but not "memory #3": memories
# are cited by id too, and are not approvals).
_REF = re.compile(r"approval\s*(?:no\.?|number|id)?\s*#?\s*(\d+)"
                  r"|(?<!memory\s)(?<!memory)#(\d+)", re.I)


def annotate_answer(answer: str, proposed: list[dict]) -> tuple[str, list[int]]:
    """The harness's own account of actions, added under the model's answer:
    what is queued (and has not run), and a correction when the answer cites
    an approval number this run did not create. Returns (answer, unbacked)."""
    ids = {a["approval_id"] for a in proposed}
    cited = {int(a or b) for a, b in _REF.findall(answer)}
    unbacked = sorted(cited - ids)
    lines = []
    if proposed:
        lines.append("Not run yet, waiting for the operator's approval: " + "; ".join(
            f"#{a['approval_id']} {a['tool']} "
            f"{json.dumps({k: v for k, v in a['args'].items() if k != 'reason'}, ensure_ascii=False)}"
            for a in proposed) + ".")
    if unbacked:
        lines.append("Correction from the harness: this run did not propose "
                     + ", ".join(f"approval #{i}" for i in unbacked) + ".")
    if not lines:
        return answer, unbacked
    return answer.rstrip() + "\n\n" + "\n".join(lines), unbacked
