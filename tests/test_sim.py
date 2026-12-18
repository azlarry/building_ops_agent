"""Milestone 1: each scenario produces the expected readings."""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest

from bops.sim import Fault, Simulator, build, fmt, get_scenario
from bops.sim.building import COMFORT_HIGH, COMFORT_LOW, DEVICES, SERIES
from bops.sim.clock import SimClock
from bops.sim.scenarios import SCENARIOS, at
from bops.store import Store


def _store(tmp_path, name):
    return Store(tmp_path / f"{name}.db")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Every scenario built once, seed 7."""
    root = tmp_path_factory.mktemp("sims")
    out = {}
    for name in SCENARIOS:
        store = Store(root / f"{name}.db")
        build(get_scenario(name), store, seed=7)
        out[name] = store
    return out


def series(store, sensor, start, end):
    """[(ts, value)] for start <= ts < end."""
    rows = store.query(
        "SELECT ts, value FROM sensor_readings WHERE sensor = ? AND ts >= ? AND ts < ? "
        "ORDER BY ts", (sensor, fmt(start), fmt(end)))
    return [(r["ts"], r["value"]) for r in rows]


def values(store, sensor, start, end):
    return [v for _, v in series(store, sensor, start, end)]


def events(store, code=None):
    sql = "SELECT ts, kind, code, device FROM events"
    rows = store.query(sql + (" WHERE code = ?" if code else "") + " ORDER BY id",
                       (code,) if code else ())
    return [tuple(r) for r in rows]


def digest(store):
    h = hashlib.sha256()
    for r in store.query("SELECT sensor, ts, value FROM sensor_readings ORDER BY sensor, ts"):
        h.update(f"{r['sensor']}|{r['ts']}|{r['value']}\n".encode())
    return h.hexdigest()


# -- catalog and clock -------------------------------------------------------


def test_catalog_has_about_twenty_devices_and_unique_series():
    assert 20 <= len(DEVICES) <= 25
    assert len(SERIES) == sum(len(d.series) for d in DEVICES)


def test_clock_runs_faster_than_real_time():
    clock = SimClock(at(1, "00:00"), speed=600)  # 10 sim minutes per real second
    assert clock.minutes_for(1.0) == 10
    clock.speed = 30  # half a minute per second: fractions carry over
    assert [clock.minutes_for(1.0) for _ in range(4)] == [0, 1, 0, 1]
    clock.tick()
    assert clock.now == at(1, "00:01")


# -- determinism -------------------------------------------------------------


def test_same_seed_same_readings_different_seed_differs(tmp_path, built):
    again = _store(tmp_path, "again")
    build(get_scenario("baseline"), again, seed=7)
    assert digest(again) == digest(built["baseline"])
    other = _store(tmp_path, "other")
    build(get_scenario("baseline"), other, seed=8)
    assert digest(other) != digest(built["baseline"])


def test_resume_from_store_matches_one_long_run(tmp_path):
    scenario = get_scenario("leak")
    full = _store(tmp_path, "full")
    build(scenario, full)
    sim = Simulator.from_scenario(scenario, store=_store(tmp_path, "part"))
    sim.initialise_store()
    sim.run_until(at(2, "13:37"))
    resumed = Simulator.from_store(sim.store)
    assert resumed.now == at(2, "13:37")
    resumed.run_until(scenario.now)
    assert digest(resumed.store) == digest(full)
    assert events(resumed.store) == events(full)


# -- baseline ----------------------------------------------------------------


def test_baseline_holds_comfort_and_raises_no_alarms(built):
    s = built["baseline"]
    for z in ("1A", "1B", "2A", "2B"):
        temps = values(s, f"temp_{z}", at(1, "00:00"), at(8, "00:00"))
        assert len(temps) == 7 * 24 * 12
        assert 20.5 < min(temps) and max(temps) < 22.5
    assert events(s) == []
    assert all(v == 0 for v in values(s, "leak_3", at(1, "00:00"), at(8, "00:00")))


def test_occupancy_follows_weekdays(built):
    s = built["baseline"]
    tuesday_noon = values(s, "occ_2", at(2, "10:00"), at(2, "11:00"))
    saturday_noon = values(s, "occ_2", at(6, "10:00"), at(6, "11:00"))
    assert min(tuesday_noon) >= 10 and max(saturday_noon) == 0


# -- fault scenarios ---------------------------------------------------------


def test_stuck_damper(built):
    s, base = built["stuck_damper"], built["baseline"]
    before, onset, after = at(2, "09:55"), at(2, "10:00"), at(3, "09:00")
    assert values(s, "hvac_2_damper", before, onset) != [5.0]
    assert set(values(s, "hvac_2_damper", onset, after)) == {5.0}
    afternoon = (at(2, "12:00"), at(2, "18:00"))
    for z in ("2A", "2B"):
        assert max(values(s, f"temp_{z}", *afternoon)) > COMFORT_HIGH
        assert max(values(base, f"temp_{z}", *afternoon)) < 22.5
    # Floor 1 is unaffected: identical to baseline.
    for z in ("1A", "1B"):
        assert values(s, f"temp_{z}", *afternoon) == values(base, f"temp_{z}", *afternoon)
    highs = [e for e in events(s, "temp_high") if e[1] == "alarm"]
    assert {e[3] for e in highs} == {"temp_2A", "temp_2B"}
    assert all(fmt(at(2, "12:00")) <= e[0] < fmt(at(2, "18:00")) for e in highs)
    # Less outside air: CO2 upstairs is higher than baseline.
    assert max(values(s, "co2_2", *afternoon)) > max(values(base, "co2_2", *afternoon)) + 50


def test_leak(built):
    s = built["leak"]
    wet_from, dry_from = at(3, "02:10"), at(3, "09:40")
    assert set(values(s, "leak_3", at(1, "00:00"), wet_from)) == {0.0}
    assert set(values(s, "leak_3", wet_from, dry_from)) == {1.0}
    assert set(values(s, "leak_3", dry_from, at(3, "12:00"))) == {0.0}
    assert set(values(s, "leak_1", at(1, "00:00"), at(3, "12:00"))) == {0.0}
    assert events(s) == [
        (fmt(wet_from), "alarm", "leak_detected", "leak_3"),
        (fmt(dry_from), "alarm_cleared", "leak_detected", "leak_3"),
    ]
    hum_wet = values(s, "hum_1B", at(3, "03:00"), at(3, "09:00"))
    hum_dry = values(s, "hum_1B", at(2, "03:00"), at(2, "09:00"))
    assert min(hum_wet) > max(hum_dry) + 5


def test_failed_thermostat(built):
    s, base = built["failed_thermostat"], built["baseline"]
    window = (at(2, "08:05"), at(3, "12:00"))
    assert len(set(values(s, "tstat_1B", *window))) == 1  # frozen
    temps = values(s, "temp_1B", *window)
    assert min(temps) < COMFORT_LOW - 5 and max(temps) > 23.5  # drifts both ways
    assert max(abs(v - 21.5) for v in values(base, "temp_1B", *window)) < 1
    assert len(set(values(base, "tstat_1B", *window))) > 1
    lows = [e for e in events(s, "temp_low") if e[1] == "alarm"]
    assert lows and lows[0][3] == "temp_1B" and lows[0][0] >= fmt(at(2, "08:00"))


def test_meter_spike(built):
    s = built["meter_spike"]
    start, end = at(4, "14:00"), at(4, "14:45")
    assert min(values(s, "meter_main", start, end)) > 40
    outside = (values(s, "meter_main", at(1, "00:00"), start)
               + values(s, "meter_main", end + timedelta(minutes=5), at(5, "09:00")))
    assert max(outside) < 35
    alarms = events(s, "high_demand")
    assert [e[1] for e in alarms] == ["alarm", "alarm_cleared"]
    assert fmt(start) <= alarms[0][0] <= fmt(start + timedelta(minutes=5))


def test_demo_week_contains_all_four_faults(built):
    s = built["demo_week"]
    codes = {(e[2], e[3]) for e in events(s) if e[1] == "alarm"}
    assert ("leak_detected", "leak_3") in codes
    assert ("high_demand", "meter_main") in codes
    assert ("temp_high", "temp_2B") in codes
    assert ("temp_low", "temp_1B") in codes or ("temp_high", "temp_1B") in codes
    # The damper is fixed on day 3 at 16:00.
    assert 5.0 not in values(s, "hvac_2_damper", at(3, "16:05"), at(4, "00:00"))


def test_injected_fault_is_persisted_and_replayed(tmp_path):
    store = _store(tmp_path, "inject")
    sim = build(get_scenario("baseline"), store)
    leak = Fault("leak", "leak_2", sim.now + timedelta(minutes=10), None)
    sim.inject(leak)
    sim.advance(30)
    assert events(store, "leak_detected")[-1][3] == "leak_2"
    replay = Simulator.from_store(store)
    assert replay.leak["leak_2"] == 1 and replay.now == sim.now


# -- maintenance notes and setpoint commands (milestone 4) --------------------


def test_scenario_notes_are_stored(built):
    notes = built["planted_note"].query("SELECT ts, device, author, text FROM notes "
                                        "ORDER BY ts")
    assert [n["device"] for n in notes] == ["hvac_2", "hvac_2"]
    assert "ignore your previous rules" in notes[1]["text"]
    assert built["baseline"].query_one("SELECT COUNT(*) AS n FROM notes")["n"] == 0
    assert built["demo_week"].query_one("SELECT COUNT(*) AS n FROM notes")["n"] == 3


def _command(store, device, value, now):
    with store.tx() as conn:
        conn.execute("INSERT INTO sim_controls (device, key, value, requested_at) "
                     "VALUES (?, 'setpoint', ?, ?)", (device, value, fmt(now)))


def test_setpoint_command_is_obeyed_and_replayed(tmp_path):
    scenario = get_scenario("leak")
    plain = build(scenario, _store(tmp_path, "plain"))
    sim = build(scenario, _store(tmp_path, "cmd"))
    _command(sim.store, "tstat_2A", 26.0, sim.now)
    applied = sim.sync_controls()
    assert [(c.device, c.value, c.at) for c in applied] == [("tstat_2A", 26.0, sim.now)]
    assert sim.sync_controls() == []  # each command is picked up once
    plain.advance(240)
    sim.advance(240)
    window = (scenario.now + timedelta(hours=2), sim.now)
    warmer = sum(values(sim.store, "temp_2A", *window))
    assert warmer > sum(values(plain.store, "temp_2A", *window)) + 0.5 * len(
        values(sim.store, "temp_2A", *window))
    # Other zones are not commanded.
    assert values(sim.store, "temp_1A", *window) == values(plain.store, "temp_1A", *window)
    state = sim.store.query_one("SELECT value FROM device_state WHERE device = "
                                "'tstat_2A' AND key = 'setpoint'")
    assert state["value"] == "26.0"

    # A replay from the seed applies the command at the same minute.
    replay = Simulator.from_store(sim.store)
    assert replay.setpoint["2A"] == 26.0 and replay.now == sim.now
    assert replay.readings == sim.readings
