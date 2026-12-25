"""Text embedders used to compare risk units.

Two interchangeable backends behind one small interface:

- `SentenceTransformerEmbedder`: the real one (local model, no API cost). Semantic, so
  a reworded paragraph still scores high.
- `HashingEmbedder`: hashed word + bigram counts, no ML dependency. Lexical only, but
  deterministic and fast; used in tests and as a cheap baseline for ablations.

Both return L2-normalized vectors, so cosine similarity is a plain dot product.
"""

import hashlib
import re
from collections import Counter
from typing import Protocol

import numpy as np

from secdelta.config import EmbeddingSettings

_WORD = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> np.ndarray: ...


class HashingEmbedder:
    def __init__(self, dim: int = 4096) -> None:
        self.dim = dim
        self.name = f"hashing-{dim}"

    def embed(self, texts: list[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            words = _WORD.findall(text.lower())
            features = Counter(words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)])
            for feature, count in features.items():
                digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
                index = int.from_bytes(digest[:4], "little") % self.dim
                sign = 1.0 if digest[4] & 1 else -1.0
                matrix[row, index] += sign * (1.0 + np.log(count))
        return _l2_normalize(matrix)


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise RuntimeError(
                "embeddings.backend is 'sentence_transformers' but the package is not "
                'installed. Run: pip install -e ".[ml]"  (or set backend: hashing)'
            ) from exc
        self.name = model_name
        self._model = SentenceTransformer(model_name)

    def embed(self, texts: list[str]) -> np.ndarray:  # pragma: no cover - needs model
        vectors = self._model.encode(texts, batch_size=32, show_progress_bar=False)
        return _l2_normalize(np.asarray(vectors, dtype=np.float32))


class CachingEmbedder:
    """Wraps an embedder so each text is embedded once: a 10-K is `current` for one
    pair and `prior` for the next, and the threshold sweep re-aligns the same texts."""

    def __init__(self, inner: Embedder) -> None:
        self.inner = inner
        self.name = inner.name
        self._cache: dict[str, np.ndarray] = {}

    def embed(self, texts: list[str]) -> np.ndarray:
        missing = [t for t in dict.fromkeys(texts) if t not in self._cache]
        if missing:
            for text, vec in zip(missing, self.inner.embed(missing), strict=True):
                self._cache[text] = vec
        return np.stack([self._cache[t] for t in texts]) if texts else np.zeros((0, 1))


def make_embedder(settings: EmbeddingSettings) -> Embedder:
    if settings.backend == "hashing":
        return HashingEmbedder(settings.hashing_dim)
    return SentenceTransformerEmbedder(settings.model_name)


def _l2_normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms
