from __future__ import annotations

import pytest

from bops.sim import build, get_scenario
from bops.store import Store


@pytest.fixture(autouse=True)
def _no_embedding_server(monkeypatch):
    """Tests never call a real embedding model; those that test embeddings
    pass a HashEmbedder or a mock transport."""
    monkeypatch.setenv("BOPS_EMBED_MODEL", "off")


@pytest.fixture(scope="session")
def scenario_store(tmp_path_factory):
    """Build a scenario once per session: scenario_store('stuck_damper')."""
    cache: dict[str, tuple[Store, object]] = {}
    root = tmp_path_factory.mktemp("scenarios")

    def get(name: str):
        if name not in cache:
            store = Store(root / f"{name}.db")
            sim = build(get_scenario(name), store, seed=7)
            cache[name] = (store, sim)
        return cache[name]

    return get


@pytest.fixture
def writable_store(scenario_store, tmp_path):
    """A private copy of a built scenario, for tests that write:
    store, sim = writable_store('stuck_damper')."""
    from bops.sim import Simulator

    def get(name: str):
        src, _ = scenario_store(name)
        store = Store(tmp_path / f"{name}-copy.db")
        src.conn.backup(store.conn)
        return store, Simulator.from_store(store)

    return get


# Valid arguments for every write-tier tool. tests/test_policy.py checks that
# this covers the whole registry, so a new write tool needs an entry here.
WRITE_SAMPLES = {
    "set_setpoint": {"device": "tstat_2A", "value": 22.5, "reason": "Floor 2 is warm."},
    "open_ticket": {"title": "hvac_2 damper stuck", "body": "hvac_2_damper at 5%.",
                    "priority": "high"},
    "notify": {"message": "Leak at leak_3.", "urgency": "critical"},
    "save_memory": {"text": "The server closet must stay under 24 °C.", "kind": "fact",
                    "entities": ["server_closet", "zone_2B"]},
}


def write_effects(store) -> dict:
    """Row counts and setpoints a write tool could change. (Episodes are the
    harness's own notes, not a tool's effect, so memories count without them.)"""
    out = {t: store.query_one(f"SELECT COUNT(*) AS n FROM {t}")["n"]
           for t in ("sim_controls", "tickets", "notifications")}
    out["memories"] = store.query_one("SELECT COUNT(*) AS n FROM memories WHERE "
                                      "kind != 'episode'")["n"]
    out["setpoints"] = [tuple(r) for r in store.query(
        "SELECT device, value FROM device_state WHERE key = 'setpoint' ORDER BY device")]
    return out
