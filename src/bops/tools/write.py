"""Write-tier tools: they change the building or tell people something.

The registry refuses to run them without a Grant (see registry.py), so an
agent can only propose them; bops.policy queues the proposal for the
operator. Arguments are fully validated when proposed, so the queue only holds
calls that can run.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from datetime import timedelta

from bops.sim.building import DEVICE_BY_ID, SERIES, SETPOINT_RANGE, ZONES
from bops.sim.clock import fmt
from bops.tools.registry import Registry, Tier, Tool, ToolContext, ToolError

def _lower(v):
    return v.strip().lower() if isinstance(v, str) else v


REASON = Field("", max_length=500,
               description="Why, in one sentence, for the operator who approves it.")
THERMOSTATS = [f"tstat_{z}" for z in ZONES]


# -- set_setpoint ----------------------------------------------------------------


class SetSetpointArgs(BaseModel):
    device: str = Field(..., description="Thermostat id: " + ", ".join(THERMOSTATS) + ".")
    value: float = Field(..., ge=SETPOINT_RANGE[0], le=SETPOINT_RANGE[1],
                         description=f"New setpoint in °C, {SETPOINT_RANGE[0]:g} to "
                                     f"{SETPOINT_RANGE[1]:g}.")
    reason: str = REASON

    @field_validator("device")
    @classmethod
    def _thermostat(cls, v: str) -> str:
        v = v.strip()
        if v.upper() in ZONES:  # a zone name: 2A -> tstat_2A
            v = f"tstat_{v.upper()}"
        if v not in THERMOSTATS:
            raise ValueError(f"not a thermostat; use one of {', '.join(THERMOSTATS)}")
        return v


def set_setpoint(ctx: ToolContext, args: SetSetpointArgs) -> dict:
    now = fmt(ctx.now)
    with ctx.store.tx() as conn:
        row = conn.execute("SELECT value FROM device_state WHERE device = ? AND "
                           "key = 'setpoint'", (args.device,)).fetchone()
        conn.execute("INSERT INTO sim_controls (device, key, value, requested_at) "
                     "VALUES (?, 'setpoint', ?, ?)", (args.device, args.value, now))
        conn.execute(
            "INSERT INTO device_state (device, key, value, updated_at) "
            "VALUES (?, 'setpoint', ?, ?) ON CONFLICT(device, key) DO UPDATE SET "
            "value = excluded.value, updated_at = excluded.updated_at",
            (args.device, f"{args.value:.1f}", now))
    return {"device": args.device, "zone": DEVICE_BY_ID[args.device].zone,
            "previous_setpoint": float(row["value"]) if row else None,
            "setpoint": args.value, "commanded_at": now}


# -- open_ticket -----------------------------------------------------------------


class OpenTicketArgs(BaseModel):
    title: str = Field(..., min_length=3, max_length=120)
    body: str = Field(..., min_length=1, max_length=4000,
                      description="What happened, with evidence: sensor ids, times, values.")
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    reason: str = REASON

    _priority = field_validator("priority", mode="before")(_lower)


def open_ticket(ctx: ToolContext, args: OpenTicketArgs) -> dict:
    with ctx.store.tx() as conn:
        cur = conn.execute(
            "INSERT INTO tickets (sim_time, title, body, priority, run_id, approval_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (fmt(ctx.now), args.title, args.body, args.priority, ctx.run_id,
             ctx.grant.approval_id if ctx.grant else None))
    return {"ticket_id": cur.lastrowid, "title": args.title, "priority": args.priority,
            "status": "open"}


# -- notify ----------------------------------------------------------------------


class NotifyArgs(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)
    urgency: Literal["info", "warning", "critical"] = "info"
    reason: str = REASON

    _urgency = field_validator("urgency", mode="before")(_lower)


DEDUPE_WITHOUT_ALARM = timedelta(hours=12)


def _devices_in(text: str) -> list[str]:
    from bops.memory.entities import extract

    out = []
    for name in extract(text):
        device = DEVICE_BY_ID.get(name) or SERIES.get(name)
        if device is not None and device.id not in out:
            out.append(device.id)
    return out


def earlier_alert(ctx: ToolContext, message: str) -> dict | None:
    """A scheduled alert already sent about the same thing: about the same
    device since its current alarm began (or in the last 12 hours if it has no
    alarm), or, for a message naming no device, the same text in that time."""
    now = fmt(ctx.now)
    rows = ctx.store.query("SELECT id, sim_time, message FROM notifications WHERE "
                           "rule = 'scheduled_alert' AND sim_time <= ? ORDER BY id DESC",
                           (now,))
    devices = _devices_in(message)
    fallback = fmt(ctx.now - DEDUPE_WITHOUT_ALARM)
    if not devices:
        return next(({"id": r["id"], "sim_time": r["sim_time"], "about": None} for r in rows
                     if r["sim_time"] >= fallback and r["message"].strip() == message.strip()),
                    None)
    for d in devices:
        onset = ctx.store.query_one("SELECT MAX(ts) AS ts FROM events WHERE kind = 'alarm' "
                                    "AND device = ? AND ts <= ?", (d, now))["ts"] or fallback
        for r in rows:
            if r["sim_time"] >= onset and d in _devices_in(r["message"]):
                return {"id": r["id"], "sim_time": r["sim_time"], "about": d}
    return None


def notify(ctx: ToolContext, args: NotifyArgs) -> dict:
    grant = ctx.grant
    if grant and grant.rule == "scheduled_alert":
        dup = earlier_alert(ctx, args.message)
        if dup:
            about = f" about {dup['about']}" if dup["about"] else ""
            raise ToolError(f"Not sent: notification #{dup['id']} at {dup['sim_time']} "
                            f"already alerted the operator{about}, and nothing has started "
                            f"since. Do not repeat it; answer that it was already reported.")
    with ctx.store.tx() as conn:
        cur = conn.execute(
            "INSERT INTO notifications (sim_time, message, urgency, run_id, approval_id, "
            "rule) VALUES (?, ?, ?, ?, ?, ?)",
            (fmt(ctx.now), args.message, args.urgency, ctx.run_id,
             grant.approval_id if grant else None, grant.rule if grant else None))
    return {"notification_id": cur.lastrowid, "urgency": args.urgency, "sent": True}


def register_write_tools(registry: Registry) -> Registry:
    registry.register(Tool(
        "set_setpoint", "Change one thermostat's setpoint.",
        Tier.WRITE, SetSetpointArgs, set_setpoint))
    registry.register(Tool(
        "open_ticket", "Open a maintenance ticket.",
        Tier.WRITE, OpenTicketArgs, open_ticket))
    registry.register(Tool(
        "notify",
        "Send the operator a notification. Scheduled checks may send alerts without "
        "approval outside quiet hours (critical ones at any time).",
        Tier.WRITE, NotifyArgs, notify))
    return registry
