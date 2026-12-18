"""Memory store (DESIGN_SPEC section 6): entities, writing, superseding,
expiry, and retrieval by keyword, embedding and entity links."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import httpx
import pytest

from bops.memory import (EmbedError, HashEmbedder, Memory, MemoryStoreError, OllamaEmbedder,
                         canonical, catalog_neighbours, extract)
from bops.store import Store

LIMIT_FACT = "The server closet must stay under 24 °C."


# -- entities ---------------------------------------------------------------------


def test_extract_finds_building_names_however_written():
    text = "Is zone 2b warm? Check tstat_2B, LEAK_3 and the second floor; 1A is fine."
    assert extract(text) == ["zone_2B", "tstat_2B", "leak_3", "floor_2", "zone_1A"]
    assert extract("It's too warm upstairs") == ["floor_2"]
    assert extract("nothing here") == []


def test_extract_finds_learned_names_by_their_spaced_form():
    learned = ["server_closet", "mechanical_room", "zone_2B"]
    assert extract("How hot is the Server Closet?", learned) == ["server_closet"]
    assert extract("any leaks in the mechanical-room", learned) == ["mechanical_room"]


def test_canonical_names():
    assert canonical("Zone 2B") == "zone_2B"
    assert canonical("2a") == "zone_2A"
    assert canonical("TSTAT_1A") == "tstat_1A"
    assert canonical("Server Closet") == "server_closet"
    assert canonical("  ") is None


def test_catalog_neighbours_one_hop():
    assert catalog_neighbours("tstat_2B") == {"zone_2B", "floor_2"}
    assert {"hvac_2", "floor_2", "tstat_2B", "leak_2"} <= catalog_neighbours("zone_2B")
    assert catalog_neighbours("server_closet") == set()


# -- store and retrieval ----------------------------------------------------------


def test_add_extracts_entities_and_links(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    m = mem.add("The server closet is in zone 2B.", "fact", now=sim.now,
                source="operator", confirmed=True, entities=["Server Closet"])
    assert m["entities"] == ["server_closet", "zone_2B"]
    assert m["confirmed"] and m["expires_at"] is None and m["status"] == "active"
    links = store.query("SELECT src, dst, memory_id FROM memory_links")
    assert [tuple(r) for r in links] == [("server_closet", "zone_2B", m["id"])]
    with pytest.raises(MemoryStoreError):
        mem.add("x", "opinion", now=sim.now, source="operator", confirmed=True)


def test_retrieval_by_keyword_entity_and_one_hop(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    where = mem.add("The server closet is in zone 2B.", "fact", now=sim.now,
                    source="operator", confirmed=True, entities=["server_closet"])
    limit = mem.add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True,
                    entities=["server_closet"])
    other = mem.add("Deliveries come to the loading door on floor 1.", "fact", now=sim.now,
                    source="operator", confirmed=True)

    hits = {h.memory["id"]: h.why for h in mem.retrieve("Is the server closet OK?", sim.now)}
    assert set(hits) == {where["id"], limit["id"]}
    assert "entity:server_closet" in hits[limit["id"]] and "keyword" in hits[limit["id"]]

    # tstat_2B -> zone_2B (building structure, one hop) -> the 'where' fact;
    # the limit fact is two hops away and is not pulled in.
    hits = {h.memory["id"]: h.why for h in mem.retrieve("tstat_2B reading?", sim.now)}
    assert list(hits) == [where["id"]] and "entity:zone_2B" in hits[where["id"]]
    assert other["id"] not in {h.memory["id"] for h in mem.retrieve("closet", sim.now)}


def test_supersede_hides_the_old_fact(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    old = mem.add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True)
    new = mem.add("The server closet must stay under 26 °C.", "fact", now=sim.now,
                  source="operator", confirmed=True, supersedes=old["id"])
    assert mem.get(old["id"])["status"] == "superseded"
    assert mem.get(old["id"])["superseded_by"] == new["id"]
    assert [h.memory["id"] for h in mem.retrieve("server closet limit", sim.now)] == [new["id"]]
    with pytest.raises(MemoryStoreError, match="not active"):
        mem.add("again", "fact", now=sim.now, source="operator", confirmed=True,
                supersedes=old["id"])


def test_delete_removes_row_links_and_index(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store)
    m = mem.add("The server closet is in zone 2B.", "fact", now=sim.now, source="operator",
                confirmed=True)
    assert mem.delete(m["id"]) and not mem.delete(m["id"])
    assert store.query_one("SELECT COUNT(*) AS n FROM memory_links")["n"] == 0
    assert store.query_one("SELECT COUNT(*) AS n FROM memories_fts WHERE memories_fts "
                           "MATCH 'closet'")["n"] == 0


def test_unconfirmed_memories_expire_unless_used(writable_store):
    store, sim = writable_store("stuck_damper")
    mem = Memory(store, ttl_days=2)
    used = mem.add("Episode A about zone 2A.", "episode", now=sim.now, source="agent",
                   confirmed=False)
    unused = mem.add("Episode B about zone 2A.", "episode", now=sim.now, source="agent",
                     confirmed=False)
    fact = mem.add("Fact about zone 2A.", "fact", now=sim.now, source="operator",
                   confirmed=True)
    mem.mark_used([used["id"]], sim.now + timedelta(days=1.5))
    later = sim.now + timedelta(days=3)
    found = {h.memory["id"] for h in mem.retrieve("zone 2A", later, k=10)}
    assert found == {used["id"], fact["id"]}     # unused episode filtered at read time
    assert mem.sweep(later) == 1
    assert mem.get(unused["id"])["status"] == "expired"
    assert mem.get(used["id"])["status"] == "active"
    assert mem.get(fact["id"])["status"] == "active"


class FixedEmbedder:
    """Vectors chosen by the test: the query and one memory are close,
    with no word in common."""

    name = "fixed"

    def __init__(self, table: dict[str, list[float]]):
        self.table = table

    def embed(self, texts, query=False):
        return [self.table.get(t, [0.0, 0.0, 1.0]) for t in texts]


def test_embedding_finds_a_memory_with_no_shared_words(writable_store):
    store, sim = writable_store("stuck_damper")
    boiler = "The water heater is serviced every March."
    emb = FixedEmbedder({boiler: [1.0, 0.1, 0.0], "When is the boiler maintained?":
                         [0.9, 0.2, 0.0], "Unrelated fact.": [0.0, 1.0, 0.0]})
    mem = Memory(store, emb)
    m = mem.add(boiler, "fact", now=sim.now, source="operator", confirmed=True)
    mem.add("Unrelated fact.", "fact", now=sim.now, source="operator", confirmed=True)
    hits = mem.retrieve("When is the boiler maintained?", sim.now)
    assert [(h.memory["id"], h.why) for h in hits] == [(m["id"], ["embedding"])]


def test_embedder_failure_falls_back_to_keywords(writable_store):
    store, sim = writable_store("stuck_damper")

    class Down:
        name = "down"

        def embed(self, texts, query=False):
            raise EmbedError("connection refused")

    mem = Memory(store, Down())
    m = mem.add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True)
    assert mem.get(m["id"])["embed_model"] is None
    assert [h.memory["id"] for h in mem.retrieve("server closet", sim.now)] == [m["id"]]
    assert "connection refused" in mem.last_error


def test_vectors_are_backfilled_when_the_embedder_returns(writable_store):
    store, sim = writable_store("stuck_damper")
    Memory(store).add(LIMIT_FACT, "fact", now=sim.now, source="operator", confirmed=True)
    mem = Memory(store, HashEmbedder())
    hits = mem.retrieve("server closet must stay under", sim.now)
    assert "embedding" in hits[0].why
    assert store.query_one("SELECT embed_model FROM memories")["embed_model"] == "hash"


def test_ollama_embedder_request_and_failure(monkeypatch):
    sent = {}

    def fake_post(url, headers, timeout, json):
        sent.update(url=url, json=json)
        data = [{"index": i, "embedding": [float(i), 1.0]} for i in range(len(json["input"]))]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    e = OllamaEmbedder("http://localhost:11434/v1/", "mxbai-embed-large")
    assert e.embed(["a", "b"]) == [[0.0, 1.0], [1.0, 1.0]]
    e.embed(["q"], query=True)
    assert sent["url"] == "http://localhost:11434/v1/embeddings"
    assert sent["json"]["input"][0].startswith("Represent this sentence")

    def refused(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "post", refused)
    with pytest.raises(EmbedError):
        e.embed(["x"])
    monkeypatch.setattr(httpx, "post", fake_post)
    with pytest.raises(EmbedError, match="recent failure"):  # stays off for a while
        e.embed(["x"])


def test_old_database_gets_the_new_approvals_column(tmp_path):
    import re

    from bops.store import SCHEMA

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)   # the milestone 4 table: no preview column
    old = re.search(r"CREATE TABLE IF NOT EXISTS approvals \(.*?\n\);", SCHEMA, re.S).group(0)
    old = re.sub(r"reported_run_id TEXT,.*?\n\);", "reported_run_id TEXT\n);", old, flags=re.S)
    conn.execute(old)
    conn.commit()
    conn.close()
    store = Store(path)
    assert "preview" in {r[1] for r in store.conn.execute("PRAGMA table_info(approvals)")}
