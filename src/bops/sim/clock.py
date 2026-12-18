"""Simulated time.

The building runs on its own clock, in whole minutes. Tests and evals advance it
explicitly; the web page advances it from wall-clock time at `speed` times real
time (speed 60 = one simulated minute per real second).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

TS_FORMAT = "%Y-%m-%d %H:%M"


def fmt(t: datetime) -> str:
    return t.strftime(TS_FORMAT)


def parse(ts: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' (also accepts 'T' and seconds, ISO style)."""
    ts = ts.strip().replace("T", " ")
    for pattern in (TS_FORMAT, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(ts, pattern)
        except ValueError:
            continue
    raise ValueError(f"not a timestamp: {ts!r} (expected 'YYYY-MM-DD HH:MM')")


@dataclass
class SimClock:
    start: datetime
    now: datetime | None = None
    speed: float = 60.0
    _carry: float = field(default=0.0, repr=False)  # fractional sim minutes

    def __post_init__(self) -> None:
        if self.now is None:
            self.now = self.start

    def tick(self) -> datetime:
        """Advance one simulated minute."""
        self.now = self.now + timedelta(minutes=1)
        return self.now

    def minutes_for(self, real_seconds: float) -> int:
        """Whole simulated minutes owed for `real_seconds` of wall time at
        the current speed. Fractions carry over to the next call."""
        self._carry += real_seconds * self.speed / 60.0
        whole = int(self._carry)
        self._carry -= whole
        return whole

    @property
    def day(self) -> int:
        """1-based day number since the start of the simulation."""
        return (self.now.date() - self.start.date()).days + 1
