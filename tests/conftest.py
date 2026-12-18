from __future__ import annotations

import pytest

from bops.sim import build, get_scenario
from bops.store import Store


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
