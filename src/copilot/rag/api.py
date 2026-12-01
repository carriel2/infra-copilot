"""API do RAG: busca (token de leitura) e ingestão (token de admin).

Roda no PaaS, separada do cluster que ela ajuda a diagnosticar: se o cluster cair,
os runbooks de como recuperá-lo continuam acessíveis.
"""

from __future__ import annotations

import hmac
import logging
import time
from collections.abc import Callable

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from copilot.rag.chunking import chunk_markdown
from copilot.rag.embeddings import Embedder
from copilot.rag.store import Store

log = logging.getLogger("infra-copilot.rag")
MAX_DOC_CHARS = 200_000


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=1000)
    k: int = Field(default=4, ge=1, le=10)


class SearchHit(BaseModel):
    source: str
    heading: str
    content: str
    score: float


class SearchResponse(BaseModel):
    results: list[SearchHit]


class Document(BaseModel):
    source: str = Field(min_length=1, max_length=300, pattern=r"^[\w./-]+$")
    content: str = Field(max_length=MAX_DOC_CHARS)


class IngestRequest(BaseModel):
    documents: list[Document] = Field(max_length=500)
    # true: a lista é o acervo inteiro; documentos que não vieram são removidos.
    full_sync: bool = False


class IngestResponse(BaseModel):
    inserted: int
    deleted: int
    unchanged: int
    removed_sources: list[str]


def create_app(store: Store, embedder: Embedder, api_token: str, admin_token: str) -> FastAPI:
    app = FastAPI(title="Infra Copilot RAG", version="0.1.0")
    bearer = HTTPBearer(auto_error=False)

    def _matches(creds: HTTPAuthorizationCredentials | None, *tokens: str) -> bool:
        if creds is None:
            return False
        given = creds.credentials.encode()
        return any(hmac.compare_digest(given, t.encode()) for t in tokens)

    def reader(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:  # noqa: B008
        if not _matches(creds, api_token, admin_token):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token inválido",
                                headers={"WWW-Authenticate": "Bearer"})

    def admin(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:  # noqa: B008
        if not _matches(creds, admin_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "ingestão exige o token de admin")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/search", response_model=SearchResponse, dependencies=[Depends(reader)])
    def search(req: SearchRequest) -> SearchResponse:
        vector = embedder.embed([req.query])[0]
        hits = store.search(req.query, vector, req.k)
        return SearchResponse(results=[SearchHit(**h.__dict__) for h in hits])

    @app.get("/sources", dependencies=[Depends(reader)])
    def sources() -> dict[str, int]:
        return store.sources()

    @app.post("/ingest", response_model=IngestResponse, dependencies=[Depends(admin)])
    def ingest(req: IngestRequest) -> IngestResponse:
        inserted = deleted = unchanged = 0
        for doc in req.documents:
            chunks = chunk_markdown(doc.source, doc.content)
            existing = store.existing_hashes(doc.source)
            fresh = [c for c in chunks if c.content_hash not in existing]
            vectors = embedder.embed([c.embedding_text() for c in fresh]) if fresh else []
            ins, dele = store.sync_source(doc.source, {c.content_hash for c in chunks}, list(zip(fresh, vectors, strict=True)))
            inserted += ins
            deleted += dele
            unchanged += len(chunks) - len(fresh)

        removed: list[str] = []
        if req.full_sync:
            wanted = {d.source for d in req.documents}
            for source in store.sources():
                if source not in wanted:
                    deleted += store.delete_source(source)
                    removed.append(source)
        log.info("ingestão: +%d -%d =%d, fontes removidas=%s", inserted, deleted, unchanged, removed)
        return IngestResponse(inserted=inserted, deleted=deleted, unchanged=unchanged, removed_sources=removed)

    return app


def migrate_when_ready(
    store: Store, attempts: int = 60, delay: float = 2.0, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Cria o schema, esperando o banco aceitar conexões.

    No PaaS os dois containers sobem juntos, e a API costuma ficar pronta antes do Postgres:
    sem a espera, o processo morre com "connection refused" e não volta sozinho.
    """
    import psycopg

    for attempt in range(1, attempts + 1):
        try:
            store.migrate()
            return
        except psycopg.OperationalError as exc:
            if attempt == attempts:
                raise
            log.warning("banco ainda indisponível (tentativa %d/%d): %s", attempt, attempts, exc)
            sleep(delay)


def main() -> None:
    import uvicorn

    from copilot.config import RagSettings
    from copilot.rag.embeddings import FastEmbedder
    from copilot.rag.store import PgStore

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = RagSettings()
    store = PgStore(settings.database_url.get_secret_value(), settings.embed_dim)
    migrate_when_ready(store)
    app = create_app(
        store,
        FastEmbedder(settings.embed_model, settings.embed_dim),
        settings.rag_api_token.get_secret_value(),
        settings.rag_admin_token.get_secret_value(),
    )
    uvicorn.run(app, host=settings.rag_host, port=settings.rag_port, proxy_headers=True)


if __name__ == "__main__":
    main()
