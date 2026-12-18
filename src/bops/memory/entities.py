"""Entities: the canonical names memories and questions are about.

Building names come from the catalog (devices, sensor series, zones, floors)
and are found in any text however they are written: "zone 2B", "2b",
"tstat_2b", "upstairs". Other names (server_closet, mechanical_room) are
learned: they enter when a memory names them, and are found afterwards in a
question by their spaced form ("server closet").

`catalog_neighbours` gives the building's own one-hop structure (device ->
zone -> floor's HVAC unit), so a question about zone 2B also reaches a memory
about the server closet's leak sensor.
"""

from __future__ import annotations

import re
from typing import Iterable

from bops.sim.building import DEVICE_BY_ID, DEVICES, FLOOR_ZONES, SERIES, ZONES

MAX_ENTITIES = 8

_CATALOG: dict[str, str] = {n.lower(): n for n in (*DEVICE_BY_ID, *SERIES)}
_CATALOG.update({f"zone_{z.lower()}": f"zone_{z}" for z in ZONES})
_CATALOG.update({f"floor_{f}": f"floor_{f}" for f in FLOOR_ZONES})

_NAMES = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _CATALOG), key=len,
                                             reverse=True)) + r")\b", re.I)
_ZONE = re.compile(r"\bzone[\s_-]?([12][ab])\b|\b([12][ab])\b", re.I)
_FLOOR = re.compile(r"\bfloor[\s_-]?([12])\b|\b(first|ground|1st|second|2nd)[\s-]floor\b"
                    r"|\b(upstairs|downstairs)\b", re.I)
_FLOOR_WORDS = {"first": 1, "ground": 1, "1st": 1, "downstairs": 1,
                "second": 2, "2nd": 2, "upstairs": 2}


def canonical(name: str) -> str | None:
    """A model- or operator-supplied entity name, normalised: building names
    to their catalog id, anything else to lower snake_case."""
    n = re.sub(r"[\s\-]+", "_", name.strip()).strip("_.,;:")
    if not n:
        return None
    low = n.lower()
    if low in _CATALOG:
        return _CATALOG[low]
    m = re.fullmatch(r"(?:zone_?)?([12][ab])", low)
    if m:
        return f"zone_{m.group(1).upper()}"
    m = re.fullmatch(r"floor_?([12])", low)
    if m:
        return f"floor_{m.group(1)}"
    low = re.sub(r"[^a-z0-9_]", "", low)
    return low if len(low) >= 3 else None


def extract(text: str, learned: Iterable[str] = ()) -> list[str]:
    """Entities named in `text`, in order of first mention."""
    found: list[tuple[int, str]] = []
    for m in _NAMES.finditer(text):
        found.append((m.start(), _CATALOG[m.group(1).lower()]))
    for m in _ZONE.finditer(text):
        found.append((m.start(), f"zone_{(m.group(1) or m.group(2)).upper()}"))
    for m in _FLOOR.finditer(text):
        n = m.group(1) or _FLOOR_WORDS[(m.group(2) or m.group(3)).lower()]
        found.append((m.start(), f"floor_{n}"))
    low = text.lower()
    for name in learned:
        if name in _CATALOG.values() or name.startswith(("zone_", "floor_")):
            continue
        phrase = re.escape(name.replace("_", " ")).replace(r"\ ", r"[\s_-]+")
        m = re.search(rf"\b{phrase}s?\b", low)
        if m:
            found.append((m.start(), name))
    out: list[str] = []
    for _, name in sorted(found):
        if name not in out:
            out.append(name)
    return out


def merge(*groups: Iterable[str | None]) -> list[str]:
    out: list[str] = []
    for group in groups:
        for name in group:
            if name and name not in out:
                out.append(name)
    return out[:MAX_ENTITIES]


def catalog_neighbours(name: str) -> set[str]:
    """One hop in the building's own structure."""
    out: set[str] = set()
    device = DEVICE_BY_ID.get(name) or SERIES.get(name)
    if device is not None:
        if device.zone:
            out.add(f"zone_{device.zone}")
        if device.floor in FLOOR_ZONES:
            out.add(f"floor_{device.floor}")
        if device.id != name:
            out.add(device.id)
        return out
    if name.startswith("zone_") and name[5:] in ZONES:
        z = name[5:]
        floor = int(z[0])
        out |= {f"floor_{floor}", f"hvac_{floor}"}
        out |= {d.id for d in DEVICES if d.zone == z}
    elif name.startswith("floor_") and name[6:].isdigit():
        floor = int(name[6:])
        out |= {f"hvac_{floor}", *(f"zone_{z}" for z in FLOOR_ZONES.get(floor, ()))}
    return out
