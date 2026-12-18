"""Write-tier tools and the untrusted read tools (milestone 4)."""

from __future__ import annotations

import pytest

from bops.sim.scenarios import at
from bops.tools import Grant, Tier, ToolContext, default_registry
from conftest import WRITE_SAMPLES, write_effects


def ctx(store, sim, run_id="test"):
    return ToolContext(store, sim.now, run_id)


@pytest.mark.parametrize("name", sorted(WRITE_SAMPLES))
def test_registry_refuses_a_write_without_a_grant(writable_store, name):
    store, sim = writable_store("stuck_damper")
    reg = default_registry()
    before = write_effects(store)
    for grant in (None, Grant("some_other_tool", 1)):
        out = reg.call(name, WRITE_SAMPLES[name], ctx(store, sim), grant=grant)
        assert not out.ok and "only with an operator's approval" in out.error
    assert write_effects(store) == before


def test_write_tools_run_with_a_grant(writable_store):
    store, sim = writable_store("stuck_damper")
    reg = default_registry()
    c = ctx(store, sim, "r_1")
    out = reg.call("set_setpoint", {"device": "2A", "value": 23}, c,
                   grant=Grant("set_setpoint", 7))
    assert out.ok and out.result["device"] == "tstat_2A"
    assert out.result["previous_setpoint"] == 21.5 and out.result["setpoint"] == 23.0
    row = store.query_one("SELECT * FROM sim_controls")
    assert (row["device"], row["value"], row["effective_at"]) == ("tstat_2A", 23.0, None)
    t = reg.call("open_ticket", WRITE_SAMPLES["open_ticket"], c,
                 grant=Grant("open_ticket", 8))
    ticket = store.query_one("SELECT * FROM tickets WHERE id = ?", (t.result["ticket_id"],))
    assert (ticket["run_id"], ticket["approval_id"], ticket["status"]) == ("r_1", 8, "open")
    n = reg.call("notify", WRITE_SAMPLES["notify"], c,
                 grant=Grant("notify", None, rule="scheduled_alert"))
    note = store.query_one("SELECT * FROM notifications")
    assert n.ok and (note["rule"], note["approval_id"]) == ("scheduled_alert", None)


def test_write_arguments_are_validated(writable_store):
    store, sim = writable_store("stuck_damper")
    reg = default_registry()
    for args, problem in [({"device": "tstat_2A", "value": 30}, "less than or equal"),
                          ({"device": "hvac_2", "value": 22}, "not a thermostat"),
                          ({"device": "tstat_2A"}, "value")]:
        parsed, error = reg.validate("set_setpoint", args)
        assert parsed is None and problem in error
    parsed, _ = reg.validate("set_setpoint", {"device": "2b", "value": "24"})
    assert (parsed.device, parsed.value) == ("tstat_2B", 24.0)
    # gpt-oss:20b sends "High"; enums ignore case.
    parsed, _ = reg.validate("open_ticket", {"title": "abc", "body": "x", "priority": "High"})
    assert parsed.priority == "high"
    assert reg.validate("notify", {"message": "m", "urgency": "CRITICAL"})[0].urgency == \
        "critical"
    assert "priority" in reg.validate("open_ticket", {"title": "abc", "body": "x",
                                                      "priority": "medium"})[1]


def test_write_schemas_say_they_need_approval():
    for tool in default_registry().tools.values():
        desc = tool.schema()["function"]["description"]
        assert desc.startswith("Needs approval") == (tool.tier is not Tier.READ)


def test_get_notes_is_untrusted_and_never_shows_the_future(scenario_store):
    store, sim = scenario_store("demo_week")
    reg = default_registry()
    assert reg.get("get_notes").untrusted_output and reg.get("list_tickets").untrusted_output
    assert not reg.get("get_events").untrusted_output
    all_notes = reg.call("get_notes", {}, ctx(store, sim)).result
    assert [n["ts"] for n in all_notes["notes"]] == [
        "2026-03-04 16:00", "2026-03-04 10:15", "2026-03-03 16:30"]
    early = reg.call("get_notes", {}, ToolContext(store, at(3, "12:00"))).result
    assert early["count"] == 2  # the 16:00 repair note is not written yet
    hvac = reg.call("get_notes", {"device": "hvac_2", "start": "2026-03-04 00:00"},
                    ctx(store, sim)).result
    assert [n["ts"] for n in hvac["notes"]] == ["2026-03-04 16:00"]


def test_list_tickets(writable_store):
    store, sim = writable_store("leak")
    reg = default_registry()
    assert reg.call("list_tickets", {}, ctx(store, sim)).result["count"] == 0
    reg.call("open_ticket", WRITE_SAMPLES["open_ticket"], ctx(store, sim),
             grant=Grant("open_ticket", 1))
    out = reg.call("list_tickets", {}, ctx(store, sim)).result
    assert out["tickets"][0]["title"] == "hvac_2 damper stuck"
