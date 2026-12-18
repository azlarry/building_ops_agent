"""The simulator running live inside the web process.

A background thread advances the simulation from wall-clock time at `speed`
times real time (speed 60: one simulated minute per real second; 0 pauses).
The page can inject a fault that starts a minute from now; injected faults are
stored, so the run still replays deterministically from the seed.

`JobRunner` runs scheduled jobs against the live clock in a second thread:
each job's latest due slot, one run at a time (bops.scheduler.run_due).
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta

from bops.sim import Fault, Simulator, build, fmt, get_scenario
from bops.sim.building import DEVICE_BY_ID, FLOOR_ZONES, ZONES
from bops.store import Store

# What each "start a fault" button does: (kind, target, duration, value).
FAULT_BUTTONS: dict[str, tuple[str, str, timedelta, float | None]] = {
    "stuck_damper": ("stuck_damper", "hvac_2", timedelta(hours=4), 5.0),
    "leak": ("leak", "leak_2", timedelta(minutes=45), None),
    "failed_thermostat": ("failed_thermostat", "tstat_2A", timedelta(hours=6), None),
    "meter_spike": ("meter_spike", "meter_main", timedelta(minutes=45), 30.0),
}
SPEEDS = (0.0, 1.0, 60.0, 600.0)


class JobRunner:
    def __init__(self, live: "LiveSim", scheduler, every_s: float = 2.0):
        self.live = live
        self.scheduler = scheduler
        self.every_s = every_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="jobs", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.every_s):
            self.tick()

    def tick(self) -> list[dict]:
        with self.live.lock:
            now = self.live.sim.now
        return self.scheduler.run_due(now)


class LiveSim:
    def __init__(self, store: Store, scenario: str = "demo_week", seed: int = 7,
                 speed: float = 60.0):
        if store.get_meta("now") is None:
            self.sim = build(get_scenario(scenario), store, seed=seed)
        else:
            self.sim = Simulator.from_store(store)
            self.sim.sync_controls()
        self.sim.clock.speed = speed
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- clock --------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="live-sim", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(1.0):
            now = time.monotonic()
            self.tick(now - last)
            last = now

    def tick(self, real_seconds: float) -> int:
        """Advance by the simulated minutes owed for `real_seconds`."""
        with self.lock:
            self.sim.sync_controls()  # setpoints approved since the last tick
            minutes = self.sim.clock.minutes_for(real_seconds)
            if minutes:
                self.sim.advance(minutes)
            return minutes

    def set_speed(self, speed: float) -> None:
        with self.lock:
            self.sim.clock.speed = max(0.0, speed)

    # -- faults -------------------------------------------------------------

    def inject(self, button: str) -> Fault:
        kind, target, duration, value = FAULT_BUTTONS[button]
        with self.lock:
            start = self.sim.now + timedelta(minutes=1)
            fault = Fault(kind, target, start, start + duration, value)
            self.sim.inject(fault)
            return fault

    # -- status for the Building page -----------------------------------------

    def snapshot(self) -> dict:
        with self.lock:
            sim = self.sim
            r = dict(sim.readings)
            zones = [{"zone": z, "description": d, "temp": r.get(f"temp_{z}"),
                      "humidity": r.get(f"hum_{z}"), "tstat": r.get(f"tstat_{z}"),
                      "setpoint": sim.setpoint[z]} for z, d in ZONES.items()]
            floors = [{"floor": f, "co2": r.get(f"co2_{f}"), "occupancy": r.get(f"occ_{f}"),
                       "damper": r.get(f"hvac_{f}_damper"), "zones": "/".join(zs)}
                      for f, zs in FLOOR_ZONES.items()]
            leaks = [{"id": d, "wet": bool(v), "where": DEVICE_BY_ID[d].description}
                     for d, v in sim.leak.items()]
            faults = [{"kind": f.kind, "target": f.target, "start": fmt(f.start),
                       "end": fmt(f.end) if f.end else "until fixed",
                       "active": f.active(sim.now)}
                      for f in sim.faults if f.end is None or f.end > sim.now]
            return {"now": fmt(sim.now), "weekday": sim.now.strftime("%A"),
                    "speed": sim.clock.speed, "scenario": sim.scenario,
                    "meter": r.get("meter_main"), "outdoor": r.get("outdoor_temp"),
                    "zones": zones, "floors": floors, "leaks": leaks, "faults": faults}
