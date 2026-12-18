"""Settings, from environment variables with sensible local defaults.

BOPS_DB         SQLite file                   (default: data/bops.db)
BOPS_BASE_URL   OpenAI-compatible endpoint    (default: http://localhost:11434/v1)
BOPS_MODEL      model name, or "fake"         (default: gpt-oss-20b-16k)
BOPS_API_KEY    API key, if the server needs one (default: "ollama")
BOPS_EMBED_MODEL  embedding model for memory retrieval, or "off"
                (default: mxbai-embed-large; decision D8)
BOPS_MEMORY_TTL_DAYS  simulated days an unconfirmed memory lives unused (default: 14)
BOPS_CONTEXT_BUDGET   estimated prompt tokens per model call (default: 6000; D9)

gpt-oss-20b-16k is gpt-oss:20b with its context window pinned to 16K tokens in
models/gpt-oss-20b-16k.Modelfile, because Ollama's /v1 endpoint ignores a
per-request num_ctx (docs/decisions.md D5).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


@dataclass
class Settings:
    db: str = field(default_factory=lambda: _env("BOPS_DB", "data/bops.db"))
    base_url: str = field(
        default_factory=lambda: _env("BOPS_BASE_URL", "http://localhost:11434/v1"))
    model: str = field(default_factory=lambda: _env("BOPS_MODEL", "gpt-oss-20b-16k"))
    api_key: str = field(default_factory=lambda: _env("BOPS_API_KEY", "ollama"))
    embed_model: str = field(
        default_factory=lambda: _env("BOPS_EMBED_MODEL", "mxbai-embed-large"))
    memory_ttl_days: float = field(
        default_factory=lambda: float(_env("BOPS_MEMORY_TTL_DAYS", "14")))
    context_budget: int = field(
        default_factory=lambda: int(_env("BOPS_CONTEXT_BUDGET", "6000")))
