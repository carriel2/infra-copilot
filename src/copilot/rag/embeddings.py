"""Embeddings locais, em CPU, sem mandar o texto dos runbooks para nenhuma API externa."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedder:
    """Modelo ONNX via fastembed. Baixa o modelo na primeira execução (~120 MB)."""

    def __init__(self, model_name: str, dim: int):
        from fastembed import TextEmbedding  # dependência opcional (extra "embed")

        self.model = TextEmbedding(model_name=model_name)
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = [_normalize(v.tolist()) for v in self.model.embed(texts)]
        if vectors and len(vectors[0]) != self.dim:
            raise ValueError(f"modelo gera {len(vectors[0])} dimensões, EMBED_DIM={self.dim}")
        return vectors


def _normalize(vec: list[float]) -> list[float]:
    # Este modelo não devolve vetores unitários. O pgvector usa distância de cosseno e
    # não liga, mas com vetor unitário produto interno = cosseno em qualquer backend.
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


class HashingEmbedder:
    """Embedding determinístico por hashing de palavras. Só para testes e desenvolvimento:
    captura sobreposição de vocabulário, não significado."""

    def __init__(self, dim: int = 384):
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dim
            for word in re.findall(r"\w+", text.lower()):
                h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest(), "big")
                vec[h % self.dim] += 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out
