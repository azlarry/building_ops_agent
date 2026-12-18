"""The simulated building: two floors, four zones, 23 devices.

Floor 1: zone 1A (east: reception, open office), zone 1B (west: kitchen and
mechanical room). Floor 2: zone 2A (east: open office), zone 2B (west: meeting
rooms and the server closet). One rooftop HVAC unit per floor supplies cooling
air through its damper; each zone has a thermostat and a perimeter heater.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Device:
    id: str
    kind: str
    floor: int
    zone: str | None
    unit: str | None
    description: str
    series: tuple[str, ...]  # sensor series this device produces


ZONES: dict[str, str] = {
    "1A": "Floor 1 east: reception and open office",
    "1B": "Floor 1 west: kitchen and mechanical room",
    "2A": "Floor 2 east: open office",
    "2B": "Floor 2 west: meeting rooms and server closet",
}
FLOOR_ZONES: dict[int, tuple[str, ...]] = {1: ("1A", "1B"), 2: ("2A", "2B")}
FLOOR_CAPACITY: dict[int, int] = {1: 12, 2: 15}  # people on a busy day


def _devices() -> list[Device]:
    out: list[Device] = []
    for z, desc in ZONES.items():
        floor = int(z[0])
        out.append(Device(f"temp_{z}", "temperature", floor, z, "°C",
                          f"Temperature sensor, zone {z} ({desc})", (f"temp_{z}",)))
    for z, desc in ZONES.items():
        floor = int(z[0])
        out.append(Device(f"hum_{z}", "humidity", floor, z, "%RH",
                          f"Humidity sensor, zone {z} ({desc})", (f"hum_{z}",)))
    for f in (1, 2):
        out.append(Device(f"co2_{f}", "co2", f, None, "ppm",
                          f"CO2 sensor, floor {f} return air", (f"co2_{f}",)))
        out.append(Device(f"occ_{f}", "occupancy", f, None, "people",
                          f"Occupancy counter, floor {f}", (f"occ_{f}",)))
    for z, desc in ZONES.items():
        floor = int(z[0])
        out.append(Device(f"tstat_{z}", "thermostat", floor, z, "°C",
                          f"Smart thermostat, zone {z}: reports the temperature it "
                          f"measures and holds the zone setpoint", (f"tstat_{z}",)))
    for f in (1, 2):
        zones = " and ".join(FLOOR_ZONES[f])
        out.append(Device(f"hvac_{f}", "hvac", f, None, "%",
                          f"Rooftop HVAC unit, floor {f}: cooling air to zones {zones} "
                          f"through its supply damper (series hvac_{f}_damper = damper "
                          f"position, %)", (f"hvac_{f}_damper",)))
    out.append(Device("leak_1", "leak", 1, "1A", "wet",
                      "Water leak sensor, floor 1 restrooms (1 = wet, 0 = dry)", ("leak_1",)))
    out.append(Device("leak_2", "leak", 2, "2B", "wet",
                      "Water leak sensor, floor 2 server closet (1 = wet, 0 = dry)", ("leak_2",)))
    out.append(Device("leak_3", "leak", 1, "1B", "wet",
                      "Water leak sensor, floor 1 mechanical room, under the water heater "
                      "(1 = wet, 0 = dry)", ("leak_3",)))
    out.append(Device("meter_main", "meter", 1, None, "kW",
                      "Main electricity meter, whole building demand", ("meter_main",)))
    out.append(Device("weather", "weather", 0, None, "°C",
                      "Outdoor temperature from the roof weather station", ("outdoor_temp",)))
    return out


DEVICES: list[Device] = _devices()
DEVICE_BY_ID: dict[str, Device] = {d.id: d for d in DEVICES}
SERIES: dict[str, Device] = {s: d for d in DEVICES for s in d.series}

# Comfort band and alarm thresholds used by the simulator's alarm rules.
COMFORT_LOW = 19.0
COMFORT_HIGH = 25.0
DEMAND_ALARM_KW = 45.0
DEFAULT_SETPOINT = 21.5
SETPOINT_RANGE = (16.0, 28.0)  # valid setpoint range for every thermostat
