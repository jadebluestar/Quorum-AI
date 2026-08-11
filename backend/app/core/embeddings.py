"""MiniLM sentence embeddings (Weekend 9) — used for both conflict
detection (app/services/conflict_detection.py) and, from Weekend 11,
Synthesis's dedup logic. Model is loaded lazily and cached at module scope
so it's downloaded/loaded into memory once per process, not once per call.

Both real uses compare embeddings entirely in-memory, on ephemeral
FindingsObject dataclasses, before anything is persisted — there's
deliberately no persisted embedding column or pgvector dependency here
(audit fix: findings.embedding was write-only dead weight, never queried
by anything; removed rather than inventing a use for it).
"""

import numpy as np
from sentence_transformers import SentenceTransformer

EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"
EMBEDDING_DIM = 384

_model: SentenceTransformer | None = None


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        _model = SentenceTransformer(EMBEDDING_MODEL_NAME)
    return _model


def embed_text(text: str) -> list[float]:
    model = _get_model()
    vector = model.encode(text, normalize_embeddings=True)
    return vector.tolist()


def cosine_similarity(a: list[float], b: list[float]) -> float:
    a_arr, b_arr = np.array(a), np.array(b)
    denom = np.linalg.norm(a_arr) * np.linalg.norm(b_arr)
    if denom == 0:
        return 0.0
    return float(np.dot(a_arr, b_arr) / denom)
