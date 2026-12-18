"""Deterministic building simulator.

Steps in one-minute increments and records every sensor series every
`record_every` minutes. The physics are deliberately simple (decision D3):

- Zone temperature is first order: it drifts toward outdoor temperature plus
  internal gains (people, equipment, sun) and is pushed toward the setpoint by
  the zone's proportional thermostat. Heating comes from a perimeter heater in
  each zone; cooling comes from the floor's HVAC unit through its damper, so a
  stuck damper limits cooling only.
- CO2 follows occupancy, diluted by the outside air the damper lets in.
- The meter sums base load, people, heating and cooling.

Determinism: all noise comes from RNGs seeded from `seed`, drawn in the same
order every step whether or not anything is written, so a run can be resumed
from the store by replaying from the start (`Simulator.from_store`).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from bops.sim.building import (
    COMFORT_HIGH,
    COMFORT_LOW,
    DEFAULT_SETPOINT,
    DEMAND_ALARM_KW,
    DEVICE_BY_ID,
    DEVICES,
    FLOOR_CAPACITY,
    FLOOR_ZONES,
    ZONES,
)
from bops.sim.clock import SimClock, fmt, parse
from bops.sim.scenarios import Fault, Scenario
from bops.store import Store

# Model constants (per minute).
A_ENV = 0.02        # coupling of zone temperature to its drift temperature
B_HVAC = 0.4        # full heating / cooling effect, °C per minute
KP = 2.0            # thermostat proportional gain, per °C of error
MIN_OUTSIDE_AIR = 20.0  # damper minimum while occupied, %
ALARM_PERSIST_MIN = 15  # a comfort reading must persist this long to alarm


@dataclass
class Event:
    ts: str
    kind: str
    code: str
    device: str | None
    severity: str
    message: str


@dataclass
class _Alarm:
    """Debounced alarm state for one (code, device)."""

    active: bool = False
    pending: int = 0  # consecutive minutes the condition has (not) held


@dataclass(frozen=True)
class Control:
    """A setpoint command the simulator obeys from the minute after `at`."""

    device: str      # tstat_<zone>
    value: float
    at: datetime


@dataclass
class Simulator:
    seed: int
    start: datetime
    faults: list[Fault] = field(default_factory=list)
    store: Store | None = None
    record_every: int = 5
    scenario: str = "custom"
    notes: tuple = ()  # scenario maintenance notes, written to the store once
    controls: list[Control] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.clock = SimClock(self.start)
        self._noise = random.Random(self.seed)
        self.temp = {z: DEFAULT_SETPOINT for z in ZONES}
        self.setpoint = {z: DEFAULT_SETPOINT for z in ZONES}
        self.co2 = {1: 420.0, 2: 420.0}
        self.frozen: dict[str, float] = {}   # failed thermostats -> frozen reading
        self.leak = {d: 0 for d in ("leak_1", "leak_2", "leak_3")}
        self.alarms: dict[tuple[str, str], _Alarm] = {}
        self.readings: dict[str, float] = {}
        self._rows: list[tuple[str, str, float]] = []
        self._events: list[Event] = []
        self.events: list[Event] = []  # every event, also when not recording
        self._day_offset: dict[int, float] = {}
        self.controls.sort(key=lambda c: c.at)
        self._next_control = 0

    # -- construction -----------------------------------------------------

    @classmethod
    def from_scenario(cls, scenario: Scenario, seed: int = 7,
                      store: Store | None = None) -> "Simulator":
        return cls(seed=seed, start=scenario.start, faults=list(scenario.faults),
                   store=store, scenario=scenario.name, notes=scenario.notes)

    @classmethod
    def from_store(cls, store: Store) -> "Simulator":
        """Rebuild the simulator saved in `store` by replaying from the start
        (without writing) up to the stored `now`."""
        seed = int(store.get_meta("seed"))
        start = parse(store.get_meta("start"))
        now = parse(store.get_meta("now"))
        faults = [Fault.from_json(r["spec"])
                  for r in store.query("SELECT spec FROM sim_faults ORDER BY id")]
        controls = [Control(r["device"], r["value"], parse(r["effective_at"]))
                    for r in store.query("SELECT * FROM sim_controls WHERE effective_at "
                                         "IS NOT NULL ORDER BY effective_at, id")]
        sim = cls(seed=seed, start=start, faults=faults, store=store,
                  scenario=store.get_meta("scenario", "custom"), controls=controls)
        sim._advance(now, record=False)
        return sim

    def initialise_store(self) -> None:
        """Write the catalog, scenario faults and metadata to a fresh store."""
        assert self.store is not None
        self.store.reset()
        with self.store.tx() as conn:
            conn.executemany(
                "INSERT INTO devices (id, kind, floor, zone, unit, description, series) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(d.id, d.kind, d.floor, d.zone, d.unit, d.description,
                  '["' + '","'.join(d.series) + '"]') for d in DEVICES],
            )
            conn.executemany("INSERT INTO sim_faults (spec, origin) VALUES (?, 'scenario')",
                             [(f.to_json(),) for f in self.faults])
            conn.executemany("INSERT INTO notes (ts, device, author, text) VALUES (?, ?, ?, ?)",
                             [(fmt(n.ts), n.device, n.author, n.text) for n in self.notes])
        self.store.set_meta(seed=str(self.seed), start=fmt(self.start),
                            now=fmt(self.clock.now), scenario=self.scenario)

    # -- running ----------------------------------------------------------

    @property
    def now(self) -> datetime:
        return self.clock.now

    def run_until(self, t: datetime) -> None:
        """Simulate up to `t`, recording readings and events to the store."""
        self._advance(t, record=self.store is not None)

    def advance(self, minutes: int) -> None:
        self.run_until(self.now + timedelta(minutes=minutes))

    def _advance(self, t: datetime, record: bool) -> None:
        if self.clock.now == self.start and not self.readings:
            self._step(record)  # the first sample, at the start time itself
        while self.clock.now < t:
            self.clock.tick()
            self._step(record)
            if record and len(self._rows) >= 20_000:
                self.flush()
        if record:
            self.flush()

    def inject(self, fault: Fault) -> None:
        """Add a fault while running (the web page's scenario buttons)."""
        self.faults.append(fault)
        if self.store is not None:
            with self.store.tx() as conn:
                conn.execute("INSERT INTO sim_faults (spec, origin) VALUES (?, 'injected')",
                             (fault.to_json(),))

    def sync_controls(self) -> list[Control]:
        """Start obeying setpoint commands written to the store since the last
        sync (by an approved set_setpoint), from the next minute. The time is
        stamped in the store so a replay applies them at the same minute."""
        if self.store is None:
            return []
        new: list[Control] = []
        with self.store.tx() as conn:
            rows = conn.execute("SELECT id, device, value FROM sim_controls "
                                "WHERE effective_at IS NULL ORDER BY id").fetchall()
            for r in rows:
                conn.execute("UPDATE sim_controls SET effective_at = ? WHERE id = ?",
                             (fmt(self.now), r["id"]))
                new.append(Control(r["device"], r["value"], self.now))
        self.controls.extend(new)
        return new

    def _apply_controls(self, t: datetime) -> None:
        while (self._next_control < len(self.controls)
               and self.controls[self._next_control].at < t):
            c = self.controls[self._next_control]
            self.setpoint[c.device.removeprefix("tstat_")] = c.value
            self._next_control += 1

    def active_faults(self, kind: str | None = None) -> list[Fault]:
        return [f for f in self.faults
                if f.active(self.now) and (kind is None or f.kind == kind)]

    # -- one minute -------------------------------------------------------

    def _outdoor(self, t: datetime) -> float:
        day = (t.date() - self.start.date()).days
        if day not in self._day_offset:
            self._day_offset[day] = random.Random(f"{self.seed}:weather:{day}").uniform(-2, 2)
        h = t.hour + t.minute / 60
        return 13.0 + 5.0 * math.cos(2 * math.pi * (h - 15) / 24) + self._day_offset[day]

    @staticmethod
    def _occupancy_fraction(t: datetime) -> float:
        if t.weekday() >= 5:
            return 0.0
        h = t.hour + t.minute / 60

        def ramp(x: float, a: float, b: float) -> float:
            return min(1.0, max(0.0, (x - a) / (b - a)))

        frac = ramp(h, 7.75, 9.25) * (1 - ramp(h, 16.75, 18.25))
        if 12.0 <= h < 13.0:
            frac *= 0.7  # lunch
        return frac

    def _step(self, record: bool) -> None:
        t = self.clock.now
        self._apply_controls(t)
        n = self._noise
        noise = [n.gauss(0, 1) for _ in range(16)]  # fixed draws per step
        h = t.hour + t.minute / 60
        outdoor = self._outdoor(t) + 0.1 * noise[0]
        sun = max(0.0, math.sin(math.pi * (h - 7) / 12)) if 7 <= h <= 19 else 0.0
        occ_frac = self._occupancy_fraction(t)
        occ = {f: max(0, round(FLOOR_CAPACITY[f] * occ_frac + (0.8 * noise[1 + f]
                                                                if occ_frac > 0 else 0)))
               for f in (1, 2)}

        stuck = {f.target: f.value for f in self.active_faults("stuck_damper")}
        failed = {f.target for f in self.active_faults("failed_thermostat")}
        for tstat in list(self.frozen):
            if tstat not in failed:
                del self.frozen[tstat]

        # Thermostats: reported reading and control signal u in [-1, 1]
        # (positive = cooling).
        reported: dict[str, float] = {}
        u: dict[str, float] = {}
        for i, z in enumerate(ZONES):
            tid = f"tstat_{z}"
            if tid in failed:
                # A failed thermostat stops controlling (no heat, no cooling
                # call) and its reported reading freezes at its last value.
                self.frozen.setdefault(tid, round(self.temp[z], 1))
                reported[z] = self.frozen[tid]
                u[z] = 0.0
            else:
                reported[z] = round(self.temp[z] + 0.05 * noise[4 + i], 1)
                u[z] = max(-1.0, min(1.0, KP * (reported[z] - self.setpoint[z])))

        # HVAC units: damper follows the largest cooling call on the floor.
        damper: dict[int, float] = {}
        cool_ratio: dict[int, float] = {}
        for f, zones in FLOOR_ZONES.items():
            commanded = 100.0 * max(0.0, *(u[z] for z in zones))
            if occ_frac > 0:
                commanded = max(commanded, MIN_OUTSIDE_AIR)
            actual = stuck.get(f"hvac_{f}", commanded)
            damper[f] = actual
            cool_ratio[f] = 1.0 if commanded <= actual or commanded == 0 else actual / commanded

        # Zone temperatures.
        heat_load = cool_load = 0.0
        for i, z in enumerate(ZONES):
            f = int(z[0])
            gain = 2.0 + 5.0 * occ[f] / FLOOR_CAPACITY[f] + (3.0 if f == 2 else 1.5) * sun
            if z == "2B":
                gain += 1.5  # server closet
            drift = outdoor + gain
            u_eff = u[z] if u[z] < 0 else u[z] * cool_ratio[f]
            self.temp[z] += A_ENV * (drift - self.temp[z]) - B_HVAC * u_eff + 0.02 * noise[8 + i]
            heat_load += max(0.0, -u_eff)
            cool_load += max(0.0, u_eff)

        # Leaks, CO2, humidity, meter.
        wet = {f.target for f in self.active_faults("leak")}
        for d in self.leak:
            self.leak[d] = 1 if d in wet else 0
        for f in (1, 2):
            vent = damper[f] / 100.0
            target = 420.0 + 900.0 * occ[f] / FLOOR_CAPACITY[f] * (1 - 0.7 * vent)
            self.co2[f] += 0.05 * (target - self.co2[f])
        spike = sum(f.value or 0.0 for f in self.active_faults("meter_spike"))
        kw = 6.0 + 0.15 * (occ[1] + occ[2]) + 8.0 * cool_load + 5.0 * heat_load + spike
        kw += 0.3 * noise[12]

        readings: dict[str, float] = {"outdoor_temp": round(outdoor, 1)}
        for i, z in enumerate(ZONES):
            f = int(z[0])
            leak_here = any(self.leak[d] and DEVICE_BY_ID[d].zone == z for d in self.leak)
            hum = 35.0 + 8.0 * occ[f] / FLOOR_CAPACITY[f] + 0.4 * (outdoor - 13.0)
            hum += 15.0 if leak_here else 0.0
            readings[f"temp_{z}"] = round(self.temp[z], 2)
            readings[f"hum_{z}"] = round(hum + 0.3 * noise[13], 1)
            readings[f"tstat_{z}"] = reported[z]
        for f in (1, 2):
            readings[f"co2_{f}"] = round(self.co2[f])
            readings[f"occ_{f}"] = occ[f]
            readings[f"hvac_{f}_damper"] = round(damper[f], 1)
        readings.update({d: float(v) for d, v in self.leak.items()})
        readings["meter_main"] = round(kw, 2)
        self.readings = readings

        self._check_alarms(t, readings, occ_frac > 0)

        if record:
            minute_index = int((t - self.start).total_seconds() // 60)
            if minute_index % self.record_every == 0:
                ts = fmt(t)
                self._rows.extend((s, ts, v) for s, v in readings.items())

    # -- alarms -----------------------------------------------------------

    def _emit(self, t: datetime, kind: str, code: str, device: str | None,
              severity: str, message: str) -> None:
        ev = Event(fmt(t), kind, code, device, severity, message)
        self.events.append(ev)
        self._events.append(ev)

    def _debounced(self, t: datetime, code: str, device: str, condition: bool,
                   persist: int, raise_msg: str, clear_msg: str, severity: str) -> None:
        state = self.alarms.setdefault((code, device), _Alarm())
        if condition != state.active:
            state.pending += 1
            if state.pending >= persist:
                state.active = condition
                state.pending = 0
                if condition:
                    self._emit(t, "alarm", code, device, severity, raise_msg)
                else:
                    self._emit(t, "alarm_cleared", code, device, "info", clear_msg)
        else:
            state.pending = 0

    def _check_alarms(self, t: datetime, r: dict[str, float], occupied: bool) -> None:
        for d in self.leak:
            desc = DEVICE_BY_ID[d].description.split(" (")[0]
            self._debounced(t, "leak_detected", d, r[d] >= 1, 1,
                            f"{d} detected water ({desc})", f"{d} is dry again", "critical")
        for z in ZONES:
            temp = r[f"temp_{z}"]
            sensor = f"temp_{z}"
            # Comfort alarms only count during occupied hours; they clear at
            # any time once the zone is back in range.
            high = occupied and temp > COMFORT_HIGH or (
                self.alarms.get(("temp_high", sensor), _Alarm()).active and temp > COMFORT_HIGH - 0.5)
            low = occupied and temp < COMFORT_LOW or (
                self.alarms.get(("temp_low", sensor), _Alarm()).active and temp < COMFORT_LOW + 0.5)
            self._debounced(t, "temp_high", sensor, high, ALARM_PERSIST_MIN,
                            f"Zone {z} too warm: {temp:.1f} °C (comfort limit {COMFORT_HIGH} °C)",
                            f"Zone {z} back in comfort range ({temp:.1f} °C)", "warning")
            self._debounced(t, "temp_low", sensor, low, ALARM_PERSIST_MIN,
                            f"Zone {z} too cold: {temp:.1f} °C (comfort limit {COMFORT_LOW} °C)",
                            f"Zone {z} back in comfort range ({temp:.1f} °C)", "warning")
        kw = r["meter_main"]
        active = self.alarms.get(("high_demand", "meter_main"), _Alarm()).active
        self._debounced(t, "high_demand", "meter_main",
                        kw > DEMAND_ALARM_KW or (active and kw > DEMAND_ALARM_KW - 5), 2,
                        f"Electricity demand high: {kw:.1f} kW (limit {DEMAND_ALARM_KW} kW)",
                        f"Electricity demand back to normal ({kw:.1f} kW)", "warning")

    # -- persistence ------------------------------------------------------

    def device_state(self) -> list[tuple[str, str, str]]:
        """Current state rows: (device, key, value)."""
        rows: list[tuple[str, str, str]] = []
        for z in ZONES:
            rows.append((f"tstat_{z}", "setpoint", f"{self.setpoint[z]:.1f}"))
        for f in (1, 2):
            rows.append((f"hvac_{f}", "damper_pct", f"{self.readings.get(f'hvac_{f}_damper', 0):.1f}"))
        for d, v in self.leak.items():
            rows.append((d, "status", "wet" if v else "dry"))
        return rows

    def flush(self) -> None:
        if self.store is None:
            return
        ts = fmt(self.now)
        with self.store.tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO sensor_readings (sensor, ts, value) VALUES (?, ?, ?)",
                self._rows)
            conn.executemany(
                "INSERT INTO events (ts, kind, code, device, severity, message) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(e.ts, e.kind, e.code, e.device, e.severity, e.message) for e in self._events])
            conn.executemany(
                "INSERT INTO device_state (device, key, value, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(device, key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                [(d, k, v, ts) for d, k, v in self.device_state()])
            conn.execute("INSERT INTO meta (key, value) VALUES ('now', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (ts,))
        self._rows.clear()
        self._events.clear()


def build(scenario: Scenario, store: Store, seed: int = 7) -> Simulator:
    """Create a fresh store for `scenario` and simulate up to `scenario.now`."""
    sim = Simulator.from_scenario(scenario, seed=seed, store=store)
    sim.initialise_store()
    sim.run_until(scenario.now)
    return sim
