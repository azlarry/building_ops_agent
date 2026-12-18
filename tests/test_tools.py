"""Tool registry and read tools."""

from __future__ import annotations

import time
from datetime import timedelta

from pydantic import BaseModel

from bops.sim.scenarios import at
from bops.tools import Registry, Tier, Tool, ToolContext, ToolError, default_registry
from bops.tools.read import MAX_ROWS


def ctx_for(scenario_store, name):
    store, sim = scenario_store(name)
    return ToolContext(store, sim.now, "test")


class NoArgs(BaseModel):
    pass


def test_schemas_are_openai_function_shaped():
    schemas = default_registry().schemas()
    names = [s["function"]["name"] for s in schemas]
    assert names == ["list_devices", "get_readings", "get_events", "get_notes",
                     "list_tickets", "set_setpoint", "open_ticket", "notify",
                     "search_memory", "save_memory"]
    readings = schemas[1]["function"]["parameters"]
    assert readings["required"] == ["sensor"]
    assert readings["properties"]["start"] == {
        "description": readings["properties"]["start"]["description"], "type": "string"}
    assert readings["properties"]["agg"]["enum"] == ["summary", "raw", "hourly", "daily"]


def test_registry_reports_errors_instead_of_raising(scenario_store):
    ctx = ctx_for(scenario_store, "baseline")
    reg = default_registry()
    assert "unknown tool" in reg.call("nope", {}, ctx).error
    assert "not valid JSON" in reg.call("get_readings", "{bad", ctx).error
    bad = reg.call("get_readings", {"agg": "weekly"}, ctx)
    assert not bad.ok and "sensor" in bad.error and "agg" in bad.error


def test_registry_timeout_and_crash():
    reg = Registry()
    reg.register(Tool("slow", "", Tier.READ, NoArgs,
                      lambda c, a: time.sleep(0.5), timeout_s=0.05))
    reg.register(Tool("boom", "", Tier.READ, NoArgs, lambda c, a: 1 / 0))
    reg.register(Tool("expected", "", Tier.READ, NoArgs,
                      lambda c, a: (_ for _ in ()).throw(ToolError("no such thing"))))
    ctx = ToolContext(None, at(1, "00:00"))
    assert "timed out" in reg.call("slow", {}, ctx).error
    assert "ZeroDivisionError" in reg.call("boom", {}, ctx).error
    assert reg.call("expected", {}, ctx).error == "no such thing"


def test_subset_by_tier_and_name():
    reg = default_registry()
    reg.register(Tool("w", "", Tier.WRITE, NoArgs, lambda c, a: None))
    assert reg.subset(tiers=[Tier.READ]).names() == [
        "list_devices", "get_readings", "get_events", "get_notes", "list_tickets",
        "search_memory"]
    assert reg.subset(names=["w"]).names() == ["w"]


def test_list_devices(scenario_store):
    ctx = ctx_for(scenario_store, "stuck_damper")
    out = default_registry().call("list_devices", {}, ctx).result
    assert out["count"] == 23
    hvac2 = next(d for d in out["devices"] if d["id"] == "hvac_2")
    assert hvac2["latest"]["hvac_2_damper"]["value"] == 5.0
    assert hvac2["state"]["damper_pct"] == "5.0"
    floor2 = default_registry().call("list_devices", {"floor": 2, "kind": "temperature"},
                                     ctx).result
    assert [d["id"] for d in floor2["devices"]] == ["temp_2A", "temp_2B"]


def test_get_readings_summary_matches_sql(scenario_store):
    ctx = ctx_for(scenario_store, "stuck_damper")
    out = default_registry().call("get_readings", {
        "sensor": "temp_2B", "start": "2026-03-03 00:00", "end": "2026-03-04 00:00"},
        ctx).result
    row = ctx.store.query_one(
        "SELECT MAX(value) mx FROM sensor_readings WHERE sensor = 'temp_2B' "
        "AND ts BETWEEN '2026-03-03 00:00' AND '2026-03-04 00:00'")
    assert out["max"] == row["mx"] and out["max"] > 25
    assert "2026-03-03 12:00" < out["max_at"] < "2026-03-03 18:00"
    assert out["count"] == 289


def test_get_readings_device_alias_hourly_and_caps(scenario_store):
    ctx = ctx_for(scenario_store, "stuck_damper")
    reg = default_registry()
    hourly = reg.call("get_readings", {"sensor": "hvac_2", "agg": "hourly",
                                       "start": "2026-03-03 08:00",
                                       "end": "2026-03-03 11:59"}, ctx).result
    assert hourly["sensor"] == "hvac_2_damper"
    assert [r[1] for r in hourly["rows"]] == [20.0, 20.0, 5.0, 5.0]
    raw = reg.call("get_readings", {"sensor": "temp_1A", "agg": "raw",
                                    "start": "2026-03-02 00:00"}, ctx).result
    assert raw["count"] == MAX_ROWS and raw["truncated"]


def test_get_readings_never_returns_future_data(scenario_store):
    ctx = ctx_for(scenario_store, "stuck_damper")
    out = default_registry().call("get_readings", {"sensor": "temp_2B",
                                                   "end": "2027-01-01 00:00"}, ctx).result
    assert out["end"] == "2026-03-04 09:00" and "clamped" in out["note"]
    early = ToolContext(ctx.store, at(2, "12:00"))
    out = default_registry().call("get_readings", {"sensor": "temp_2B"}, early).result
    assert out["last"]["ts"] == "2026-03-03 12:00"


def test_get_readings_unknown_sensor(scenario_store):
    ctx = ctx_for(scenario_store, "baseline")
    out = default_registry().call("get_readings", {"sensor": "temp_basement"}, ctx)
    assert not out.ok and "unknown sensor 'temp_basement'" in out.error


def test_get_events(scenario_store):
    store, sim = scenario_store("leak")
    reg = default_registry()
    during = ToolContext(store, at(3, "05:00"))
    active = reg.call("get_events", {"active_only": True}, during).result
    assert [e["code"] for e in active["events"]] == ["leak_detected"]
    after = ToolContext(store, sim.now)
    assert reg.call("get_events", {"active_only": True}, after).result["count"] == 0
    day = reg.call("get_events", {"start": "2026-03-04 00:00", "kind": "leak_detected"},
                   after).result
    assert [e["kind"] for e in day["events"]] == ["alarm", "alarm_cleared"]
    assert reg.call("get_events", {"start": fmt_minus(sim.now, 1)}, after).result["count"] == 0


def fmt_minus(t, hours):
    from bops.sim.clock import fmt
    return fmt(t - timedelta(hours=hours))
