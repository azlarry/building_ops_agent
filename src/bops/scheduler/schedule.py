"""Cron-like schedules: "every 15m", "every 2h", or five cron fields.

Cron fields are minute, hour, day of month, month and day of week, numbered
as cron does (0 or 7 = Sunday, 1 = Monday). Each field takes `*`, `*/n`, `a`,
`a-b`, `a-b/n` and comma lists.
"every Nm" means minutes divisible by N past midnight (every 15m: :00, :15,
:30, :45), so slots line up however the clock got there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

_EVERY = re.compile(r"every\s+(\d+)\s*(m|min|mins|minutes?|h|hours?)", re.I)
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
SEARCH_LIMIT = timedelta(days=370)


class ScheduleError(ValueError):
    pass


def _field(text: str, lo: int, hi: int) -> frozenset[int]:
    out: set[int] = set()
    for part in text.split(","):
        m = re.fullmatch(r"(\*|\d+(?:-\d+)?)(?:/(\d+))?", part.strip())
        if not m:
            raise ScheduleError(f"bad cron field {text!r}")
        rng, step = m.group(1), int(m.group(2) or 1)
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a, b = map(int, rng.split("-"))
        else:
            a = b = int(rng)
        if not (lo <= a <= hi and lo <= b <= hi and a <= b and step >= 1):
            raise ScheduleError(f"cron field {text!r} out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class Schedule:
    text: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]          # cron numbering: 0 = Sunday
    every: int | None = None          # minutes, for "every N"

    @classmethod
    def parse(cls, text: str) -> "Schedule":
        t = text.strip()
        m = _EVERY.fullmatch(t)
        if m:
            n = int(m.group(1)) * (60 if m.group(2).lower().startswith("h") else 1)
            if not 1 <= n <= 24 * 60 or (24 * 60) % n:
                raise ScheduleError("every N must divide a day evenly (e.g. 5m, 15m, 1h)")
            return cls(t, frozenset(), frozenset(), frozenset(), frozenset(), frozenset(), n)
        parts = t.split()
        if len(parts) != 5:
            raise ScheduleError(f"expected 'every Nm' or five cron fields, not {text!r}")
        f = [_field(p, lo, hi) for p, (lo, hi) in zip(parts, _RANGES)]
        weekdays = frozenset(d % 7 for d in f[4])
        return cls(t, f[0], f[1], f[2], f[3], weekdays)

    def matches(self, t: datetime) -> bool:
        if self.every:
            return (t.hour * 60 + t.minute) % self.every == 0
        return (t.minute in self.minutes and t.hour in self.hours and t.day in self.days
                and t.month in self.months and (t.weekday() + 1) % 7 in self.weekdays)

    def next_at_or_after(self, t: datetime) -> datetime:
        t = t.replace(second=0, microsecond=0)
        if self.every:
            since = t.hour * 60 + t.minute
            wait = (-since) % self.every
            return t + timedelta(minutes=wait)
        end = t + SEARCH_LIMIT
        while t <= end:
            if self.matches(t):
                return t
            t += timedelta(minutes=1)
        raise ScheduleError(f"{self.text!r} never runs")

    def next_after(self, t: datetime) -> datetime:
        return self.next_at_or_after(t.replace(second=0, microsecond=0) + timedelta(minutes=1))
