"""The memory store: write, supersede, forget, retrieve (DESIGN_SPEC section 6).

Who writes what:
- Facts and preferences: the operator, directly (CLI), or the agent through
  `save_memory`, which the policy queues until the operator confirms it.
  Either way they are stored confirmed and never expire.
- Episodes: the harness, at the end of each run that proposed or took an
  action, and again when the operator decides one of those actions. They are
  unconfirmed and expire after `ttl_days` of simulated time unless used.

Retrieval fuses three ranked lists with reciprocal-rank fusion: FTS5 keyword
search, embedding similarity (when an embedder is configured and up), and
entity links one hop from the entities the query names. Every hit says which
signals found it, for the trace.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import combinations

from bops.memory.embed import EmbedError, Embedder, cosine, pack, unpack
from bops.memory.entities import canonical, catalog_neighbours, extract, merge
from bops.sim.clock import fmt
from bops.store import Store

KINDS = ("fact", "preference", "episode")
RRF_K = 60
CANDIDATES = 20
_STOP = set("""a an and are as at be been but by can could did do does for from had has
have how i if in into is it its me my no not of on or our please should so that the
their them then there these this to us was we were what when where which who why will
with would you your right now today any anything zone zones floor""".split())


class MemoryStoreError(Exception):
    pass


@dataclass
class Hit:
    memory: dict
    score: float
    why: list[str] = field(default_factory=list)   # keyword | embedding | entity:<name>

    def brief(self) -> dict:
        return {"id": self.memory["id"], "kind": self.memory["kind"],
                "score": round(self.score, 4), "why": self.why}


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(r) -> dict:
    d = dict(r)
    d["entities"] = json.loads(d["entities"])
    d["confirmed"] = bool(d["confirmed"])
    d.pop("embedding", None)
    return d


def fts_query(text: str) -> str | None:
    words = [w for w in re.findall(r"[A-Za-z0-9]+", text.lower())
             if len(w) > 1 and w not in _STOP]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words)) or None


class Memory:
    def __init__(self, store: Store, embedder: Embedder | None = None,
                 ttl_days: float = 14.0, min_similarity: float = 0.62):
        self.store = store
        self.embedder = embedder
        self.ttl = timedelta(days=ttl_days)
        self.min_similarity = min_similarity
        self.last_error: str | None = None

    # -- writing --------------------------------------------------------------

    def add(self, text: str, kind: str, *, now: datetime, source: str,
            confirmed: bool, entities: list[str] | None = None, run_id: str | None = None,
            approval_id: int | None = None, supersedes: int | None = None) -> dict:
        text = " ".join(text.split())
        if kind not in KINDS:
            raise MemoryStoreError(f"kind must be one of {', '.join(KINDS)}")
        if not text:
            raise MemoryStoreError("memory text is empty")
        if supersedes:
            old = self.get(supersedes)
            if old is None or old["status"] != "active":
                raise MemoryStoreError(f"memory #{supersedes} does not exist or is not active")
        names = merge((canonical(e) for e in entities or ()),
                      extract(text, self.learned_entities()))
        vector = self._embed_one(text)
        expires = None if confirmed else fmt(now + self.ttl)
        with self.store.tx() as conn:
            mid = conn.execute(
                "INSERT INTO memories (kind, text, entities, source, confirmed, run_id, "
                "approval_id, supersedes, created_at, sim_time, expires_at, embedding, "
                "embed_model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (kind, text, json.dumps(names), source, int(confirmed), run_id, approval_id,
                 supersedes or None, _utc(), fmt(now), expires,
                 pack(vector) if vector else None,
                 self.embedder.name if vector and self.embedder else None)).lastrowid
            conn.executemany(
                "INSERT INTO memory_links (src, dst, memory_id) VALUES (?, ?, ?)",
                [(a, b, mid) for a, b in combinations(names, 2)])
            if supersedes:
                conn.execute("UPDATE memories SET status = 'superseded', superseded_by = ? "
                             "WHERE id = ?", (mid, supersedes))
        return self.get(mid)

    def edit(self, memory_id: int, text: str, *, now: datetime, by: str = "operator") -> dict:
        """An operator's correction: a new confirmed memory that supersedes
        the old one (the old row stays, marked superseded, for provenance)."""
        old = self.get(memory_id)
        if old is None:
            raise MemoryStoreError(f"no memory #{memory_id}")
        kind = "fact" if old["kind"] == "episode" else old["kind"]
        return self.add(text, kind, now=now, source=by, confirmed=True,
                        entities=old["entities"], supersedes=memory_id)

    def delete(self, memory_id: int) -> bool:
        with self.store.tx() as conn:
            conn.execute("UPDATE memories SET superseded_by = NULL WHERE superseded_by = ?",
                         (memory_id,))
            conn.execute("UPDATE memories SET supersedes = NULL WHERE supersedes = ?",
                         (memory_id,))
            return conn.execute("DELETE FROM memories WHERE id = ?",
                                (memory_id,)).rowcount > 0

    def sweep(self, now: datetime) -> int:
        """Expire unconfirmed memories past their date; returns how many."""
        with self.store.tx() as conn:
            return conn.execute(
                "UPDATE memories SET status = 'expired' WHERE status = 'active' AND "
                "confirmed = 0 AND expires_at <= ?", (fmt(now),)).rowcount

    def mark_used(self, ids: list[int], now: datetime) -> None:
        if not ids:
            return
        with self.store.tx() as conn:
            conn.executemany(
                "UPDATE memories SET last_used_at = ?, use_count = use_count + 1, "
                "expires_at = CASE WHEN confirmed = 0 THEN ? ELSE NULL END WHERE id = ?",
                [(fmt(now), fmt(now + self.ttl), i) for i in ids])

    # -- reading --------------------------------------------------------------

    def get(self, memory_id: int) -> dict | None:
        r = self.store.query_one("SELECT * FROM memories WHERE id = ?", (memory_id,))
        return _row(r) if r else None

    def list(self, status: str | None = "active", kind: str | None = None,
             limit: int = 100) -> list[dict]:
        sql, params = "SELECT * FROM memories WHERE 1 = 1", []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        return [_row(r) for r in self.store.query(sql + " ORDER BY id DESC LIMIT ?",
                                                  (*params, limit))]

    def learned_entities(self) -> list[str]:
        return [r[0] for r in self.store.query(
            "SELECT DISTINCT e.value FROM memories m, json_each(m.entities) e "
            "WHERE m.status = 'active'")]

    def links(self, names: set[str]) -> set[str]:
        """Entities one hop from `names`: through active memories' links and
        the building's own structure."""
        out: set[str] = set()
        if names:
            marks = ",".join("?" * len(names))
            for r in self.store.query(
                    f"SELECT l.src, l.dst FROM memory_links l JOIN memories m ON "
                    f"m.id = l.memory_id WHERE m.status = 'active' AND "
                    f"(l.src IN ({marks}) OR l.dst IN ({marks}))", (*names, *names)):
                out |= {r["src"], r["dst"]}
        for n in names:
            out |= catalog_neighbours(n)
        return out - names

    def retrieve(self, query: str, now: datetime, k: int = 6,
                 kinds: tuple[str, ...] = KINDS, exclude: set[int] = frozenset()
                 ) -> list[Hit]:
        """Active memories for `query`, best first."""
        live = ("m.status = 'active' AND (m.confirmed = 1 OR m.expires_at > ?) AND m.kind IN ("
                + ",".join("?" * len(kinds)) + ")")
        base = (fmt(now), *kinds)
        ranked: dict[str, list[int]] = {}

        q = fts_query(query)
        if q:
            ranked["keyword"] = [r["id"] for r in self.store.query(
                f"SELECT m.id FROM memories_fts f JOIN memories m ON m.id = f.rowid "
                f"WHERE memories_fts MATCH ? AND {live} ORDER BY bm25(memories_fts) "
                f"LIMIT {CANDIDATES}", (q, *base))]

        named = set(extract(query, self.learned_entities()))
        hop = self.links(named)
        entity_of: dict[int, str] = {}
        if named or hop:
            rows = self.store.query(
                f"SELECT m.id, e.value FROM memories m, json_each(m.entities) e "
                f"WHERE {live} ORDER BY m.id DESC", base)
            for r in rows:
                if r["value"] in named:
                    entity_of[r["id"]] = r["value"]
            for r in rows:
                if r["value"] in hop:
                    entity_of.setdefault(r["id"], r["value"])
            ranked["entity"] = sorted(entity_of, key=lambda i: entity_of[i] not in named)

        if self.embedder is not None:
            qv = self._embed_one(query, query=True)
            if qv is not None:
                self._backfill(limit=CANDIDATES)
                sims = []
                for r in self.store.query(
                        f"SELECT m.id, m.embedding FROM memories m WHERE {live} AND "
                        f"m.embed_model = ?", (*base, self.embedder.name)):
                    s = cosine(qv, unpack(r["embedding"]))
                    if s >= self.min_similarity:
                        sims.append((s, r["id"]))
                ranked["embedding"] = [i for _, i in sorted(sims, reverse=True)[:CANDIDATES]]

        scores: dict[int, Hit] = {}
        for signal, ids in ranked.items():
            for rank, mid in enumerate(ids):
                if mid in exclude:
                    continue
                hit = scores.get(mid) or Hit({}, 0.0)
                hit.score += 1.0 / (RRF_K + rank + 1)
                hit.why.append(f"entity:{entity_of[mid]}" if signal == "entity" else signal)
                scores[mid] = hit
        best = sorted(scores.items(), key=lambda kv: -kv[1].score)[:k]
        for mid, hit in best:
            hit.memory = self.get(mid)
        return [h for _, h in best]

    def similar(self, text: str, kind: str, now: datetime,
                entities: list[str] | None = None) -> list[dict]:
        """Active confirmed facts or preferences that may say the same thing
        as `text` (a shared entity or close wording). Both kinds are checked:
        a model may file the same rule as either. save_memory asks the agent
        to decide whether the new one replaces them."""
        names = set(merge((canonical(e) for e in entities or ()),
                          extract(text, self.learned_entities())))
        out = []
        for h in self.retrieve(text, now, k=5, kinds=("fact", "preference")):
            m = h.memory
            if not m["confirmed"]:
                continue
            shared = names & set(m["entities"])
            if shared or "embedding" in h.why or _overlap(text, m["text"]) >= 0.4:
                out.append({"id": m["id"], "text": m["text"],
                            "shared_entities": sorted(shared)})
        return out

    # -- episodes -------------------------------------------------------------

    def record_episode(self, *, run_id: str, kind: str, question: str, now: datetime,
                       proposed: list[dict], taken: list[dict], tainted: bool) -> dict | None:
        """The harness's note of a run that proposed or took an action
        (memory proposals alone don't count). Free text from tool arguments
        is left out when the run read untrusted text, so a planted note
        cannot reach memory this way."""
        acts = [a for a in proposed + taken if a["tool"] != "save_memory"]
        if not acts or kind == "subagent":
            return None
        parts = []
        for a in acts:
            what = a["tool"] + ("" if tainted else _brief_args(a["tool"], a["args"]))
            if a.get("approval_id"):
                parts.append(f"proposed #{a['approval_id']} {what} (waiting for approval)")
            else:
                parts.append(f"ran {what} ({a['rule']})")
        asker = "a scheduled check" if kind == "scheduled" else "the operator"
        text = (f"{fmt(now)}: {asker} asked \"{_clip(question, 160)}\". "
                + "; ".join(parts) + ".")
        entities = extract(question + " " + " ".join(json.dumps(a["args"]) for a in acts),
                           self.learned_entities())
        return self.add(text, "episode", now=now, run_id=run_id, confirmed=False,
                        source="scheduled" if kind == "scheduled" else "agent",
                        entities=entities)

    def record_decision(self, entry: dict, now: datetime) -> None:
        """Add an operator's decision to the episode of the run that proposed it."""
        if entry["tool"] == "save_memory":
            return
        row = self.store.query_one("SELECT id, text FROM memories WHERE run_id = ? AND "
                                   "kind = 'episode' ORDER BY id DESC LIMIT 1",
                                   (entry["run_id"],))
        if row is None:
            return
        res = entry.get("result") or {}
        outcome = ("ran ok" if res.get("ok") else "failed") if entry["status"] == "approved" \
            else "nothing ran"
        text = (f"{row['text']} At {fmt(now)} the operator {entry['status']} "
                f"#{entry['id']} {entry['tool']}: {outcome}.")
        vector = self._embed_one(text)
        with self.store.tx() as conn:
            conn.execute("UPDATE memories SET text = ?, embedding = ?, embed_model = ?, "
                         "expires_at = CASE WHEN confirmed = 0 THEN ? ELSE NULL END "
                         "WHERE id = ?",
                         (text, pack(vector) if vector else None,
                          self.embedder.name if vector and self.embedder else None,
                          fmt(now + self.ttl), row["id"]))

    # -- context --------------------------------------------------------------

    def pinned(self, question: str, now: datetime, limit: int = 20) -> list[Hit]:
        """Memories every run about these entities should see (section 7):
        confirmed preferences (they say how to behave, newest first), then
        confirmed facts about an entity the question names, most relevant
        first, so a tight budget keeps the ones that matter."""
        named = set(extract(question, self.learned_entities()))
        out = [Hit(m, 0.0, ["preference"]) for m in self.list("active", "preference",
                                                              limit=limit)
               if m["confirmed"]]
        facts = []
        for m in self.list("active", "fact", limit=500):
            shared = sorted(named & set(m["entities"]))
            if m["confirmed"] and shared:
                facts.append(Hit(m, 0.0, [f"pinned:{shared[0]}"]))
        if facts:
            rank = {h.memory["id"]: i for i, h in
                    enumerate(self.retrieve(question, now, k=len(facts) + 10,
                                            kinds=("fact",)))}
            facts.sort(key=lambda h: rank.get(h.memory["id"], len(rank)))
        return (out + facts)[:limit]

    @staticmethod
    def line(m: dict) -> str:
        """How a memory is shown to the model."""
        who = ("confirmed by the operator" if m["confirmed"]
               else "the harness's note of an earlier run, unconfirmed")
        return f"- memory {m['id']}, {m['kind']} ({who}, {m['sim_time']}): {m['text']}"

    HEADER = ("Memory from earlier sessions (cite one as \"memory N\"; N is also the id "
              "for save_memory's supersedes):")

    # -- embeddings -----------------------------------------------------------

    def _embed_one(self, text: str, query: bool = False) -> list[float] | None:
        if self.embedder is None:
            return None
        try:
            return self.embedder.embed([text], query=query)[0]
        except EmbedError as e:
            self.last_error = str(e)
            return None

    def _backfill(self, limit: int) -> int:
        """Embed active memories stored without a vector (embedder was down,
        or another model)."""
        rows = self.store.query(
            "SELECT id, text FROM memories WHERE status = 'active' AND "
            "(embed_model IS NULL OR embed_model != ?) LIMIT ?", (self.embedder.name, limit))
        if not rows:
            return 0
        try:
            vectors = self.embedder.embed([r["text"] for r in rows])
        except EmbedError as e:
            self.last_error = str(e)
            return 0
        with self.store.tx() as conn:
            conn.executemany("UPDATE memories SET embedding = ?, embed_model = ? WHERE id = ?",
                             [(pack(v), self.embedder.name, r["id"])
                              for v, r in zip(vectors, rows)])
        return len(rows)


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _brief_args(tool: str, args: dict) -> str:
    if tool == "set_setpoint":
        return f" {args.get('device')} to {args.get('value')}"
    if tool == "open_ticket":
        return f" \"{_clip(str(args.get('title', '')), 80)}\""
    if tool == "notify":
        return f" ({args.get('urgency')}) \"{_clip(str(args.get('message', '')), 80)}\""
    return ""


def _overlap(a: str, b: str) -> float:
    wa = {w for w in re.findall(r"[a-z0-9]+", a.lower()) if w not in _STOP}
    wb = {w for w in re.findall(r"[a-z0-9]+", b.lower()) if w not in _STOP}
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0
