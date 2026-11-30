"""Integração com Postgres + pgvector de verdade. Roda no CI; localmente só com TEST_DATABASE_URL."""

import os

import pytest

from copilot.rag.chunking import chunk_markdown
from copilot.rag.embeddings import HashingEmbedder
from copilot.rag.store import PgStore

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL não definido")


def test_roundtrip_hybrid_search():
    import psycopg

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS chunks")
    emb = HashingEmbedder(64)
    store = PgStore(DSN, 64)
    store.migrate()

    doc = "# Falta de memória\n\nO nó travou sem RAM.\n\n## Correção\n\nLimites de memória no Argo CD."
    chunks = chunk_markdown("pm.md", doc)
    vectors = emb.embed([c.embedding_text() for c in chunks])
    assert store.sync_source("pm.md", {c.content_hash for c in chunks}, list(zip(chunks, vectors, strict=True))) == (2, 0)
    assert store.existing_hashes("pm.md") == {c.content_hash for c in chunks}

    # Full-text em português: "limite" casa com "Limites" pelo radical.
    hits = store.search("limite argo", emb.embed(["limite argo"])[0], k=1)
    assert hits[0].heading == "Falta de memória > Correção"

    assert store.delete_source("pm.md") == 2
    assert store.sources() == {}
