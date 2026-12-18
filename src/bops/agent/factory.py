"""Build the configured model and a ready-to-run agent."""

from __future__ import annotations

from bops.agent.loop import Agent, Limits
from bops.agent.openai_compat import OpenAICompatModel
from bops.config import Settings
from bops.context import Budget
from bops.memory import Memory, OllamaEmbedder
from bops.sim.clock import parse
from bops.store import Store
from bops.tools import default_registry


def make_model(settings: Settings, temperature: float | None = None) -> OpenAICompatModel:
    return OpenAICompatModel(settings.base_url, settings.model, settings.api_key,
                             temperature=temperature)


def make_memory(settings: Settings, store: Store, chat_model: str | None = None) -> Memory:
    """Memory over `store`, with the configured embedder (none if "off", or
    when the chat model is the tests' fake one)."""
    embedder = None
    if settings.embed_model.lower() != "off" and (chat_model or settings.model) != "fake":
        embedder = OllamaEmbedder(settings.base_url, settings.embed_model, settings.api_key)
    return Memory(store, embedder, ttl_days=settings.memory_ttl_days)


def make_agent(settings: Settings, store: Store, model=None,
               limits: Limits | None = None, trace_dir: str | None = None) -> Agent:
    """An agent over `store`, whose 'now' is the simulation's stored time."""

    def now():
        value = store.get_meta("now")
        if value is None:
            raise RuntimeError("no simulation in this database; run `bops sim init`")
        return parse(value)

    return Agent(model or make_model(settings), default_registry(), store, now=now,
                 limits=limits, trace_dir=trace_dir,
                 memory=make_memory(settings, store, model and model.name),
                 budget=Budget(total=settings.context_budget))
