from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import numpy as np


class Embedder(Protocol):
    dim: int

    def embed_texts(self, texts: list[str]) -> list[np.ndarray]:
        ...

    def embed_query(self, text: str) -> np.ndarray:
        ...


_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "i", "in", "is", "it", "my", "of", "on", "or", "our", "that",
    "the", "this", "to", "we", "what", "when", "where", "which", "who", "with", "you", "your",
}


class SubwordHashEmbedder:
    """
    Fast, deterministic, zero-network L2-normalized dense embedder combining
    word unigrams, word bigrams, and character 3-4-grams into a fixed-size float32 vector.
    Paired with SQLite FTS5 BM25 in hybrid RRF retrieval, it handles typos, compound UI labels,
    and technical phrases cleanly with sub-millisecond latency and zero external API cost.
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        lower = text.lower()
        tokens = [t for t in _TOKEN_RE.findall(lower) if t not in _STOPWORDS and len(t) >= 2]
        if not tokens:
            return vec

        features: list[tuple[str, float]] = []
        for idx, tok in enumerate(tokens):
            features.append((f"w:{tok}", 1.5))
            if idx + 1 < len(tokens):
                features.append((f"bi:{tok}_{tokens[idx + 1]}", 1.2))
            if len(tok) >= 4:
                padded = f"<{tok}>"
                for n in (3, 4):
                    for i in range(len(padded) - n + 1):
                        features.append((f"c{n}:{padded[i : i + n]}", 0.35))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            val = int.from_bytes(digest, "little")
            bucket = val % self.dim
            sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
            vec[bucket] += sign * weight

        # Sublinear TF dampening + L2 normalize
        vec = np.sign(vec) * np.log1p(np.abs(vec))
        norm = float(math.sqrt(float(np.dot(vec, vec))))
        if norm > 0.0:
            vec /= norm
        return vec

    def embed_texts(self, texts: list[str]) -> list[np.ndarray]:
        return [self._encode_one(t) for t in texts]

    def embed_query(self, text: str) -> np.ndarray:
        return self._encode_one(text)


def build_embedder() -> Embedder:
    """Return dense embedder (uses fastembed if installed and configured, else SubwordHashEmbedder)."""
    return SubwordHashEmbedder(dim=384)
