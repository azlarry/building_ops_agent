"""Text embeddings for memory retrieval (optional).

Vectors come from a small local model through the OpenAI-compatible
`/embeddings` endpoint and are stored as float32 blobs in the memories table;
similarity is computed in Python (decision D2: no vector server). Retrieval
works without them, on keywords and entity links, so an embedder that is off
or down only drops one signal.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from array import array
from typing import Protocol

import httpx


class EmbedError(Exception):
    pass


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]]: ...


# Some embedding models are trained with a task prefix on queries or documents.
_PREFIXES = {
    "mxbai-embed": ("Represent this sentence for searching relevant passages: ", ""),
    "nomic-embed": ("search_query: ", "search_document: "),
}


def _prefix(model: str, query: bool) -> str:
    for key, (q, d) in _PREFIXES.items():
        if key in model:
            return q if query else d
    return ""


class OllamaEmbedder:
    """Any OpenAI-compatible `/embeddings` endpoint (Ollama by default).
    After a failure it stays off for `retry_after_s`, so a missing server
    costs one short timeout, not one per memory."""

    def __init__(self, base_url: str, model: str, api_key: str = "ollama",
                 timeout_s: float = 10.0, retry_after_s: float = 60.0):
        self.name = model
        self.url = base_url.rstrip("/") + "/embeddings"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.timeout_s = timeout_s
        self.retry_after_s = retry_after_s
        self._down_until = 0.0

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        if time.monotonic() < self._down_until:
            raise EmbedError(f"embedder {self.name} unavailable (recent failure)")
        prefix = _prefix(self.name, query)
        try:
            r = httpx.post(self.url, headers=self.headers, timeout=self.timeout_s,
                           json={"model": self.name, "input": [prefix + t for t in texts]})
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d["index"])
            vectors = [d["embedding"] for d in data]
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as e:
            self._down_until = time.monotonic() + self.retry_after_s
            raise EmbedError(f"embedder {self.name}: {type(e).__name__}: {e}") from e
        if len(vectors) != len(texts):
            raise EmbedError(f"embedder {self.name}: {len(vectors)} vectors for "
                             f"{len(texts)} texts")
        return vectors


class HashEmbedder:
    """Deterministic bag-of-words vectors for tests: texts that share words
    are similar. No model, no network."""

    name = "hash"

    def __init__(self, dims: int = 256):
        self.dims = dims

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dims
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=4).digest(), "big")
                v[h % self.dims] += 1.0
            out.append(v)
        return out


def pack(v: list[float]) -> bytes:
    return array("f", v).tobytes()


def unpack(b: bytes) -> list[float]:
    a = array("f")
    a.frombytes(b)
    return a.tolist()


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
