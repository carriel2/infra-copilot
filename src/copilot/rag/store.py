"""Armazenamento dos trechos: Postgres + pgvector (produção) e memória (testes).

Um banco só faz as duas buscas: vetorial (índice HNSW do pgvector) e por palavra-chave
(full-text search do Postgres com dicionário em português). Sem um serviço a mais de
busca para operar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from copilot.rag.chunking import Chunk
from copilot.rag.search import reciprocal_rank_fusion

CANDIDATES = 20  # quantos resultados cada busca traz antes da fusão


@dataclass(frozen=True)
class Hit:
    source: str
    heading: str
    content: str
    score: float


class Store(Protocol):
    def existing_hashes(self, source: str) -> set[str]: ...
    def sync_source(self, source: str, keep: set[str], new: list[tuple[Chunk, list[float]]]) -> tuple[int, int]: ...
    def search(self, query: str, vector: list[float], k: int) -> list[Hit]: ...
    def sources(self) -> dict[str, int]: ...
    def delete_source(self, source: str) -> int: ...


# --------------------------------------------------------------------------- Postgres


SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS chunks (
    id           bigserial PRIMARY KEY,
    source       text NOT NULL,
    heading      text NOT NULL,
    content      text NOT NULL,
    position     int  NOT NULL,
    content_hash text NOT NULL UNIQUE,
    embedding    vector({dim}) NOT NULL,
    tsv          tsvector GENERATED ALWAYS AS (
                   to_tsvector('portuguese', heading || ' ' || content)) STORED,
    ingested_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_gin ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_source ON chunks (source);
"""


class PgStore:
    def __init__(self, dsn: str, dim: int):
        self.dsn = dsn
        self.dim = dim

    def _connect(self):  # noqa: ANN202
        import psycopg
        from pgvector.psycopg import register_vector

        conn = psycopg.connect(self.dsn, autocommit=False)
        register_vector(conn)
        return conn

    def migrate(self) -> None:
        import psycopg

        # A extensão precisa existir antes de registrar o tipo vector na conexão.
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(SCHEMA.format(dim=int(self.dim)))

    def existing_hashes(self, source: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT content_hash FROM chunks WHERE source = %s", (source,)).fetchall()
        return {r[0] for r in rows}

    def sync_source(self, source: str, keep: set[str], new: list[tuple[Chunk, list[float]]]) -> tuple[int, int]:
        """Deixa o documento igual ao arquivo: apaga trechos que sumiram, insere os novos.
        Trechos iguais não são re-embedados (economiza CPU na reingestão)."""
        import numpy as np

        with self._connect() as conn, conn.transaction():
            deleted = conn.execute(
                "DELETE FROM chunks WHERE source = %s AND NOT (content_hash = ANY(%s))",
                (source, list(keep)),
            ).rowcount
            for chunk, vector in new:
                conn.execute(
                    "INSERT INTO chunks (source, heading, content, position, content_hash, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (content_hash) DO NOTHING",
                    (chunk.source, chunk.heading, chunk.content, chunk.position, chunk.content_hash,
                     np.array(vector, dtype=np.float32)),
                )
        return len(new), deleted

    def search(self, query: str, vector: list[float], k: int) -> list[Hit]:
        import numpy as np

        q = np.array(vector, dtype=np.float32)
        with self._connect() as conn:
            semantic = [r[0] for r in conn.execute(
                "SELECT id FROM chunks ORDER BY embedding <=> %s LIMIT %s", (q, CANDIDATES)
            ).fetchall()]
            keyword = [r[0] for r in conn.execute(
                "SELECT id FROM chunks, websearch_to_tsquery('portuguese', %s) query "
                "WHERE tsv @@ query ORDER BY ts_rank_cd(tsv, query) DESC LIMIT %s",
                (query, CANDIDATES),
            ).fetchall()]
            fused = reciprocal_rank_fusion([semantic, keyword])[:k]
            if not fused:
                return []
            ids = [i for i, _ in fused]
            rows = {r[0]: r[1:] for r in conn.execute(
                "SELECT id, source, heading, content FROM chunks WHERE id = ANY(%s)", (ids,)
            ).fetchall()}
        return [Hit(*rows[i], score=score) for i, score in fused if i in rows]

    def sources(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT source, count(*) FROM chunks GROUP BY source ORDER BY source").fetchall()
        return {r[0]: r[1] for r in rows}

    def delete_source(self, source: str) -> int:
        with self._connect() as conn, conn.transaction():
            return conn.execute("DELETE FROM chunks WHERE source = %s", (source,)).rowcount


# --------------------------------------------------------------------------- memória


class MemoryStore:
    """Mesma interface, sem banco. A busca por palavra-chave é contagem de termos em comum."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[Chunk, list[float]]] = {}

    def existing_hashes(self, source: str) -> set[str]:
        return {h for h, (c, _) in self.rows.items() if c.source == source}

    def sync_source(self, source: str, keep: set[str], new: list[tuple[Chunk, list[float]]]) -> tuple[int, int]:
        stale = [h for h in self.existing_hashes(source) if h not in keep]
        for h in stale:
            del self.rows[h]
        for chunk, vector in new:
            self.rows.setdefault(chunk.content_hash, (chunk, vector))
        return len(new), len(stale)

    def search(self, query: str, vector: list[float], k: int) -> list[Hit]:
        def cosine_distance(v: list[float]) -> float:
            return 1 - sum(a * b for a, b in zip(v, vector, strict=True))

        semantic = sorted(self.rows, key=lambda h: cosine_distance(self.rows[h][1]))[:CANDIDATES]
        terms = set(re.findall(r"\w+", query.lower()))

        def overlap(h: str) -> int:
            chunk = self.rows[h][0]
            return len(terms & set(re.findall(r"\w+", f"{chunk.heading} {chunk.content}".lower())))

        keyword = sorted((h for h in self.rows if overlap(h)), key=overlap, reverse=True)[:CANDIDATES]
        fused = reciprocal_rank_fusion([semantic, keyword])[:k]
        return [Hit(self.rows[h][0].source, self.rows[h][0].heading, self.rows[h][0].content, s) for h, s in fused]

    def sources(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for chunk, _ in self.rows.values():
            counts[chunk.source] = counts.get(chunk.source, 0) + 1
        return dict(sorted(counts.items()))

    def delete_source(self, source: str) -> int:
        stale = self.existing_hashes(source)
        for h in stale:
            del self.rows[h]
        return len(stale)
