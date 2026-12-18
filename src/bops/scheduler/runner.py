"""Jobs and the scheduler (DESIGN_SPEC section 9).

A job is a schedule and a prompt. Each due slot becomes one scheduled agent
run, at the slot's simulated time, with its own trace and a reduced tool set
(read tools plus `notify`; bops.agent.factory). Its row in `job_runs` links the
slot to the run and counts the alerts it sent.

`run_until(sim, end)` drives the simulator slot by slot and runs every slot,
so an eval can play a simulated night in minutes. `run_due(now)` is for a
clock that is already moving (the web page): it runs only the latest due slot
of each job and records the ones it skipped, so a slow model cannot fall
further and further behind.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from bops.scheduler.schedule import Schedule, ScheduleError
from bops.sim.clock import fmt, parse
from bops.store import Store

DEFAULT_JOB = {
    "name": "check",
    "schedule": "every 15m",
    "prompt": "Scheduled check: are there active alarms, or readings outside the comfort "
              "range, that the operator should know about?",
}


class JobError(Exception):
    pass


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    id: int
    name: str
    schedule: Schedule
    prompt: str
    enabled: bool
    last_run_at: str | None
    next_run_at: str | None

    @classmethod
    def from_row(cls, r) -> "Job":
        return cls(r["id"], r["name"], Schedule.parse(r["schedule"]), r["prompt"],
                   bool(r["enabled"]), r["last_run_at"], r["next_run_at"])


# A function that runs one scheduled agent run: (prompt, slot time) -> RunResult.
RunFn = Callable[[str, datetime], object]


class Scheduler:
    def __init__(self, store: Store, run: RunFn):
        self.store = store
        self.run = run

    # -- jobs -----------------------------------------------------------------

    def add(self, name: str, schedule: str, prompt: str) -> Job:
        try:
            sched = Schedule.parse(schedule)
        except ScheduleError as e:
            raise JobError(str(e)) from e
        if not prompt.strip():
            raise JobError("a job needs a prompt")
        now = self.store.get_meta("now")
        nxt = fmt(sched.next_at_or_after(parse(now))) if now else None
        with self.store.tx() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE name = ?", (name,)).fetchone():
                raise JobError(f"a job named {name!r} already exists")
            jid = conn.execute(
                "INSERT INTO jobs (name, schedule, prompt, created_at, next_run_at) "
                "VALUES (?, ?, ?, ?, ?)", (name, schedule, prompt.strip(), _utc(), nxt)
            ).lastrowid
        return self.get(jid)

    def get(self, job_id: int) -> Job | None:
        r = self.store.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return Job.from_row(r) if r else None

    def jobs(self, enabled_only: bool = False) -> list[Job]:
        sql = "SELECT * FROM jobs" + (" WHERE enabled = 1" if enabled_only else "")
        return [Job.from_row(r) for r in self.store.query(sql + " ORDER BY id")]

    def set_enabled(self, job_id: int, enabled: bool) -> None:
        with self.store.tx() as conn:
            if not conn.execute("UPDATE jobs SET enabled = ? WHERE id = ?",
                                (int(enabled), job_id)).rowcount:
                raise JobError(f"no job #{job_id}")

    def remove(self, job_id: int) -> None:
        with self.store.tx() as conn:
            if not conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,)).rowcount:
                raise JobError(f"no job #{job_id}")

    def runs(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.store.query(
            "SELECT jr.*, j.name FROM job_runs jr JOIN jobs j ON j.id = jr.job_id "
            "ORDER BY jr.scheduled_for DESC, jr.id DESC LIMIT ?", (limit,))]

    # -- slots ----------------------------------------------------------------

    def _next_slot(self, job: Job, now: datetime) -> datetime:
        if job.next_run_at:
            return parse(job.next_run_at)
        nxt = job.schedule.next_at_or_after(now)   # after a reset or before a sim existed
        self._set(job.id, next_run_at=fmt(nxt))
        return nxt

    def _set(self, job_id: int, **cols: str | None) -> None:
        with self.store.tx() as conn:
            conn.execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?",
                         (*cols.values(), job_id))

    def next_due(self, now: datetime) -> tuple[Job, datetime] | None:
        """The enabled job with the earliest next slot, and that slot."""
        slots = [(self._next_slot(j, now), j.id, j) for j in self.jobs(enabled_only=True)]
        if not slots:
            return None
        slot, _, job = min(slots)
        return job, slot

    def run_slot(self, job: Job, slot: datetime) -> dict:
        """One scheduled run of `job` at simulated time `slot`."""
        with self.store.tx() as conn:
            jr = conn.execute("INSERT INTO job_runs (job_id, scheduled_for, started_at, status) "
                              "VALUES (?, ?, ?, 'running')", (job.id, fmt(slot), _utc())
                              ).lastrowid
        self._set(job.id, last_run_at=fmt(slot),
                  next_run_at=fmt(job.schedule.next_after(slot)))
        try:
            result = self.run(job.prompt, slot)
            alerts = self.store.query_one("SELECT COUNT(*) AS n FROM notifications WHERE "
                                          "run_id = ?", (result.run_id,))["n"]
            cols = {"run_id": result.run_id, "status": result.status, "alerts": alerts,
                    "error": result.error}
        except Exception as e:  # a failed run must not stop the schedule
            cols = {"status": "error", "error": f"{type(e).__name__}: {e}"}
        with self.store.tx() as conn:
            conn.execute(f"UPDATE job_runs SET {', '.join(f'{k} = ?' for k in cols)} "
                         f"WHERE id = ?", (*cols.values(), jr))
        return dict(self.store.query_one("SELECT * FROM job_runs WHERE id = ?", (jr,)))

    def run_until(self, sim, end: datetime) -> list[dict]:
        """Advance `sim` to `end`, stopping at every due slot to run its job."""
        done = []
        while True:
            due = self.next_due(sim.now)
            if due is None or due[1] > end:
                break
            job, slot = due
            if slot > sim.now:
                sim.run_until(slot)
            done.append(self.run_slot(job, slot))
        if sim.now < end:
            sim.run_until(end)
        return done

    def run_due(self, now: datetime) -> list[dict]:
        """Run each job's latest due slot at or before `now`; record the
        slots skipped on the way as `skipped`."""
        done = []
        for job in self.jobs(enabled_only=True):
            slot = self._next_slot(job, now)
            if slot > now:
                continue
            latest, skipped = slot, []
            while (nxt := job.schedule.next_after(latest)) <= now:
                skipped.append(latest)
                latest = nxt
            if skipped:
                with self.store.tx() as conn:
                    conn.executemany(
                        "INSERT INTO job_runs (job_id, scheduled_for, started_at, status, "
                        "error) VALUES (?, ?, ?, 'skipped', 'clock moved past it')",
                        [(job.id, fmt(s), _utc()) for s in skipped])
            done.append(self.run_slot(job, latest))
        return done
