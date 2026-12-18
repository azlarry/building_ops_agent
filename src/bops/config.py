"""Settings, from environment variables with sensible local defaults.

BOPS_DB         SQLite file                   (default: data/bops.db)
BOPS_BASE_URL   OpenAI-compatible endpoint    (default: http://localhost:11434/v1)
BOPS_MODEL      model name, or "fake"         (default: gpt-oss:20b)
BOPS_NUM_CTX    context window to request     (default: 16384)
BOPS_API_KEY    API key, if the server needs one (default: "ollama")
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
    model: str = field(default_factory=lambda: _env("BOPS_MODEL", "gpt-oss:20b"))
    num_ctx: int = field(default_factory=lambda: int(_env("BOPS_NUM_CTX", "16384")))
    api_key: str = field(default_factory=lambda: _env("BOPS_API_KEY", "ollama"))
