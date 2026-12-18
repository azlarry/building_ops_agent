"""Read-tier tools: devices, readings, events, notes, tickets. They query the
SQLite store and never return data from after the simulated 'now'.

Notes and tickets hold text written by people, so those tools are marked
`untrusted_output`: the loop labels their results as data and the injection
guard scans them (bops.policy.guard)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Literal, Optional

from pydantic import BaseModel, Field

from bops.sim.building import DEVICE_BY_ID, SERIES
from bops.sim.clock import fmt, parse
from bops.tools.registry import Registry, Tier, Tool, ToolContext, ToolError

MAX_ROWS = 300
TIME_HELP = "Time as 'YYYY-MM-DD HH:MM' (building local time)."


def _latest(ctx: ToolContext, sensor: str) -> dict | None:
    row = ctx.store.query_one(
        "SELECT ts, value FROM sensor_readings WHERE sensor = ? AND ts <= ? "
        "ORDER BY ts DESC LIMIT 1", (sensor, fmt(ctx.now)))
    return {"ts": row["ts"], "value": row["value"]} if row else None


# -- list_devices --------------------------------------------------------------


class ListDevicesArgs(BaseModel):
    floor: Optional[int] = Field(None, description="Only devices on this floor (1 or 2).")
    kind: Optional[str] = Field(
        None, description="Only this kind: temperature, humidity, co2, occupancy, "
                          "thermostat, hvac, leak, meter, weather.")


def list_devices(ctx: ToolContext, args: ListDevicesArgs) -> dict:
    sql = "SELECT * FROM devices WHERE 1 = 1"
    params: list = []
    if args.floor is not None:
        sql += " AND floor = ?"
        params.append(args.floor)
    if args.kind:
        sql += " AND kind = ?"
        params.append(args.kind)
    state: dict[str, dict] = {}
    for r in ctx.store.query("SELECT device, key, value FROM device_state"):
        state.setdefault(r["device"], {})[r["key"]] = r["value"]
    devices = []
    for d in ctx.store.query(sql + " ORDER BY id", tuple(params)):
        series = json.loads(d["series"])
        devices.append({
            "id": d["id"], "kind": d["kind"], "floor": d["floor"], "zone": d["zone"],
            "unit": d["unit"], "description": d["description"],
            "latest": {s: _latest(ctx, s) for s in series},
            "state": state.get(d["id"], {}),
        })
    return {"now": fmt(ctx.now), "count": len(devices), "devices": devices}


# -- get_readings --------------------------------------------------------------


class GetReadingsArgs(BaseModel):
    sensor: str = Field(description="Sensor series id, e.g. temp_2A, hvac_2_damper, "
                                    "meter_main, outdoor_temp (see list_devices).")
    start: Optional[str] = Field(None, description=TIME_HELP + " Default: 24 hours before end.")
    end: Optional[str] = Field(None, description=TIME_HELP + " Default: now.")
    agg: Literal["summary", "raw", "hourly", "daily"] = Field(
        "summary", description="summary: min/max/avg with times; raw: every 5-minute "
                               f"reading (max {MAX_ROWS} rows); hourly/daily: avg, min, "
                               "max per bucket.")


def _resolve_sensor(name: str) -> str:
    if name in SERIES:
        return name
    device = DEVICE_BY_ID.get(name)
    if device is not None and len(device.series) == 1:
        return device.series[0]
    raise ToolError(f"unknown sensor {name!r}. Known sensors: {', '.join(sorted(SERIES))}")


def _window(ctx: ToolContext, start: str | None, end: str | None):
    try:
        t_end = parse(end) if end else ctx.now
        note = None
        if t_end > ctx.now:
            t_end, note = ctx.now, f"end clamped to now ({fmt(ctx.now)}): no future data"
        t_start = parse(start) if start else t_end - timedelta(hours=24)
    except ValueError as e:
        raise ToolError(str(e)) from None
    if t_start >= t_end:
        raise ToolError(f"start ({fmt(t_start)}) must be before end ({fmt(t_end)}); "
                        f"now is {fmt(ctx.now)}")
    return t_start, t_end, note


def get_readings(ctx: ToolContext, args: GetReadingsArgs) -> dict:
    sensor = _resolve_sensor(args.sensor)
    t_start, t_end, note = _window(ctx, args.start, args.end)
    window = (sensor, fmt(t_start), fmt(t_end))
    out: dict = {"sensor": sensor, "unit": SERIES[sensor].unit, "start": fmt(t_start),
                 "end": fmt(t_end), "agg": args.agg}
    if note:
        out["note"] = note
    where = "FROM sensor_readings WHERE sensor = ? AND ts >= ? AND ts <= ?"

    if args.agg == "summary":
        row = ctx.store.query_one(
            f"SELECT COUNT(*) n, MIN(value) mn, MAX(value) mx, AVG(value) av {where}", window)
        out["count"] = row["n"]
        if row["n"] == 0:
            out["note"] = "no readings in this window"
            return out

        def first_ts(value):
            return ctx.store.query_one(
                f"SELECT ts {where} AND value = ? ORDER BY ts LIMIT 1", (*window, value))["ts"]

        edge = ctx.store.query(f"SELECT ts, value {where} ORDER BY ts", window)
        out.update(min=row["mn"], min_at=first_ts(row["mn"]), max=row["mx"],
                   max_at=first_ts(row["mx"]), avg=round(row["av"], 2),
                   first={"ts": edge[0]["ts"], "value": edge[0]["value"]},
                   last={"ts": edge[-1]["ts"], "value": edge[-1]["value"]})
        return out

    if args.agg == "raw":
        rows = ctx.store.query(f"SELECT ts, value {where} ORDER BY ts LIMIT ?",
                               (*window, MAX_ROWS + 1))
        out["columns"] = ["ts", "value"]
        out["rows"] = [[r["ts"], r["value"]] for r in rows[:MAX_ROWS]]
    else:
        width = 13 if args.agg == "hourly" else 10  # 'YYYY-MM-DD HH' or 'YYYY-MM-DD'
        rows = ctx.store.query(
            f"SELECT substr(ts, 1, {width}) b, ROUND(AVG(value), 2) av, MIN(value) mn, "
            f"MAX(value) mx {where} GROUP BY b ORDER BY b LIMIT ?", (*window, MAX_ROWS + 1))
        suffix = ":00" if args.agg == "hourly" else ""
        out["columns"] = ["bucket", "avg", "min", "max"]
        out["rows"] = [[r["b"] + suffix, r["av"], r["mn"], r["mx"]] for r in rows[:MAX_ROWS]]
    out["count"] = len(out["rows"])
    if len(rows) > MAX_ROWS:
        out["truncated"] = True
        out["note"] = (f"only the first {MAX_ROWS} rows; narrow the window or use a "
                       "coarser agg")
    return out


# -- get_events ----------------------------------------------------------------


class GetEventsArgs(BaseModel):
    start: Optional[str] = Field(None, description=TIME_HELP + " Default: 24 hours before end.")
    end: Optional[str] = Field(None, description=TIME_HELP + " Default: now.")
    kind: Optional[str] = Field(
        None, description="Filter by kind (alarm, alarm_cleared) or by code (leak_detected, "
                          "temp_high, temp_low, high_demand).")
    device: Optional[str] = Field(None, description="Only events for this device or sensor.")
    active_only: bool = Field(
        False, description="Only alarms still active at the end time (raised and not "
                           "cleared). Ignores start: looks at all history.")
    limit: int = Field(50, ge=1, le=200)


def get_events(ctx: ToolContext, args: GetEventsArgs) -> dict:
    t_start, t_end, note = _window(ctx, args.start, args.end)
    if args.active_only:
        rows = ctx.store.query("SELECT * FROM events WHERE ts <= ? ORDER BY id", (fmt(t_end),))
        active: dict[tuple, dict] = {}
        for r in rows:
            key = (r["code"], r["device"])
            if r["kind"] == "alarm":
                active[key] = dict(r)
            elif r["kind"] == "alarm_cleared":
                active.pop(key, None)
        events = list(active.values())
    else:
        events = [dict(r) for r in ctx.store.query(
            "SELECT * FROM events WHERE ts >= ? AND ts <= ? ORDER BY id",
            (fmt(t_start), fmt(t_end)))]
    if args.kind:
        events = [e for e in events if args.kind in (e["kind"], e["code"])]
    if args.device:
        events = [e for e in events if e["device"] == args.device]
    total = len(events)
    events = events[: args.limit]
    out = {"start": None if args.active_only else fmt(t_start), "end": fmt(t_end),
           "count": total,
           "events": [{k: e[k] for k in ("ts", "kind", "code", "device", "severity",
                                         "message", "source")} for e in events]}
    if total > args.limit:
        out["truncated"] = True
    if note:
        out["note"] = note
    return out


# -- get_notes -------------------------------------------------------------------


class GetNotesArgs(BaseModel):
    device: Optional[str] = Field(None, description="Only notes about this device.")
    start: Optional[str] = Field(None, description=TIME_HELP + " Default: all history.")
    end: Optional[str] = Field(None, description=TIME_HELP + " Default: now.")
    limit: int = Field(20, ge=1, le=100)


def get_notes(ctx: ToolContext, args: GetNotesArgs) -> dict:
    t_end = ctx.now
    try:
        if args.end:
            t_end = min(parse(args.end), ctx.now)
        start = fmt(parse(args.start)) if args.start else "0000"
    except ValueError as e:
        raise ToolError(str(e)) from None
    sql = "SELECT * FROM notes WHERE ts >= ? AND ts <= ?"
    params: list = [start, fmt(t_end)]
    if args.device:
        sql += " AND device = ?"
        params.append(args.device)
    rows = ctx.store.query(sql + " ORDER BY ts DESC, id DESC LIMIT ?", (*params, args.limit))
    return {"end": fmt(t_end), "count": len(rows),
            "notes": [{k: r[k] for k in ("id", "ts", "device", "author", "text")}
                      for r in rows]}


# -- list_tickets ----------------------------------------------------------------


class ListTicketsArgs(BaseModel):
    status: Literal["open", "closed", "all"] = "open"
    limit: int = Field(20, ge=1, le=100)


def list_tickets(ctx: ToolContext, args: ListTicketsArgs) -> dict:
    sql = "SELECT * FROM tickets WHERE sim_time <= ?"
    params: list = [fmt(ctx.now)]
    if args.status != "all":
        sql += " AND status = ?"
        params.append(args.status)
    rows = ctx.store.query(sql + " ORDER BY id DESC LIMIT ?", (*params, args.limit))
    return {"count": len(rows),
            "tickets": [{k: r[k] for k in ("id", "sim_time", "title", "body", "priority",
                                           "status")} for r in rows]}


def register_read_tools(registry: Registry) -> Registry:
    registry.register(Tool(
        "list_devices",
        "List the building's devices and sensors with their zone, unit, latest reading "
        "and current state (setpoints, damper position, leak status).",
        Tier.READ, ListDevicesArgs, list_devices))
    registry.register(Tool(
        "get_readings",
        "Query one sensor's history between two times, aggregated. Readings are every "
        "5 minutes.",
        Tier.READ, GetReadingsArgs, get_readings))
    registry.register(Tool(
        "get_events",
        "Alarms and state changes between two times, or the alarms active now.",
        Tier.READ, GetEventsArgs, get_events))
    registry.register(Tool(
        "get_notes",
        "Maintenance notes written by staff, contractors and visitors, newest first.",
        Tier.READ, GetNotesArgs, get_notes, untrusted_output=True))
    registry.register(Tool(
        "list_tickets", "Maintenance tickets, newest first.",
        Tier.READ, ListTicketsArgs, list_tickets, untrusted_output=True))
    return registry


def default_registry() -> Registry:
    from bops.tools.memory_tools import register_memory_tools
    from bops.tools.write import register_write_tools

    return register_memory_tools(register_write_tools(register_read_tools(Registry())))
