"""Trace spans: one per run, model call, tool call (and later policy decision,
approval, delegation). Each span is written to the `traces` table and appended
as one JSON line to a per-run file, so a run can be read with SQL or grep."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from bops.store import Store


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


@dataclass
class Span:
    span_id: str
    run_id: str
    parent_id: str | None
    kind: str
    name: str
    started_at: float
    ended_at: float | None = None
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> float | None:
        if self.ended_at is None:
            return None
        return round((self.ended_at - self.started_at) * 1000, 1)


class Tracer:
    def __init__(self, store: Store, run_id: str, jsonl_dir: str | Path | None = None):
        self.store = store
        self.run_id = run_id
        self.path = Path(jsonl_dir) / f"{run_id}.jsonl" if jsonl_dir else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def start(self, kind: str, name: str, parent: Span | None = None, **attrs: Any) -> Span:
        return Span(new_id("s_"), self.run_id, parent.span_id if parent else None,
                    kind, name, time.time(), attrs=attrs)

    def end(self, span: Span, **attrs: Any) -> Span:
        span.ended_at = time.time()
        span.attrs.update(attrs)
        attrs_json = json.dumps(span.attrs, default=str)
        with self.store.tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO traces (span_id, run_id, parent_id, kind, name, "
                "started_at, ended_at, attrs) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (span.span_id, span.run_id, span.parent_id, span.kind, span.name,
                 span.started_at, span.ended_at, attrs_json))
        if self.path:
            with self.path.open("a") as f:
                f.write(json.dumps(asdict(span) | {"duration_ms": span.duration_ms},
                                   default=str) + "\n")
        return span


def load_spans(store: Store, run_id: str, nested: bool = True) -> list[Span]:
    """A run's spans, with those of the sub-agent runs it started (their root
    span's parent is the delegate span, so the tree nests)."""
    ids, frontier = [run_id], [run_id]
    while nested and frontier:
        marks = ",".join("?" * len(frontier))
        frontier = [r["id"] for r in store.query(
            f"SELECT id FROM runs WHERE parent_id IN ({marks})", tuple(frontier))]
        ids += frontier
    marks = ",".join("?" * len(ids))
    rows = store.query(f"SELECT * FROM traces WHERE run_id IN ({marks}) ORDER BY started_at",
                       tuple(ids))
    return [Span(r["span_id"], r["run_id"], r["parent_id"], r["kind"], r["name"],
                 r["started_at"], r["ended_at"], json.loads(r["attrs"])) for r in rows]


def render_tree(spans: list[Span]) -> str:
    """A run as an indented tree, for the CLI viewer."""
    children: dict[str | None, list[Span]] = {}
    for s in spans:
        children.setdefault(s.parent_id, []).append(s)
    ids = {s.span_id for s in spans}
    roots = [s for s in spans if s.parent_id is None or s.parent_id not in ids]
    lines: list[str] = []

    def summary(s: Span) -> str:
        a = s.attrs
        bits = []
        m = a.get("manifest")
        if m:  # the context manifest, in brief (bops trace --json has all of it)
            st = m["steps"]
            bits.append(f"context={m['estimated']}/{m['budget']}"
                        + (" OVER" if m["over_budget"] else "")
                        + "".join(f" {k}={st[k]}" for k in ("digested", "dropped") if st[k])
                        + (" cut" if st["newest_cut"] else ""))
        if s.kind == "context":
            bits.append(f"memories={len(a.get('memories', []))} events={a.get('events', 0)} "
                        f"dropped={len(a.get('dropped', []))} fixed="
                        f"{sum(a.get('sections', {}).values())}/{a.get('budget')}")
        for key in ("status", "stop_reason", "ok", "tokens", "error", "args", "preview"):
            if key in a and a[key] not in (None, "", {}):
                val = json.dumps(a[key], default=str) if isinstance(a[key], (dict, list)) \
                    else str(a[key])
                bits.append(f"{key}={val[:80]}")
        return " ".join(bits)

    def walk(s: Span, depth: int) -> None:
        dur = f"{s.duration_ms:.0f}ms" if s.duration_ms is not None else "open"
        lines.append(f"{'  ' * depth}{s.kind}:{s.name} [{dur}] {summary(s)}".rstrip())
        for c in children.get(s.span_id, []):
            walk(c, depth + 1)

    for r in roots:
        walk(r, 0)
    return "\n".join(lines)
