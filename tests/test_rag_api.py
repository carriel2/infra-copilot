import pytest
from fastapi.testclient import TestClient

from copilot.rag.api import create_app
from copilot.rag.embeddings import HashingEmbedder
from copilot.rag.store import MemoryStore

READ = {"Authorization": "Bearer leitura"}
ADMIN = {"Authorization": "Bearer admin"}

POSTMORTEM = """# Server do control plane travado por falta de memória

## Causa
Nenhum componente do Argo CD tinha limite de memória. O nó ficou sem RAM e parou de responder.

## O que mudou
Limites de memória em todos os componentes do Argo CD.
"""

RUNBOOK = """# Recriação total do cluster

## Passo 1
Rode tofu apply para recriar as VMs no OpenStack.

## Passo 2
Rode scripts/seal-grafana-admin.sh de novo: a chave do Sealed Secrets muda.
"""


@pytest.fixture
def client():
    app = create_app(MemoryStore(), HashingEmbedder(256), api_token="leitura", admin_token="admin")
    return TestClient(app)


def ingest(client, docs, full_sync=False):
    return client.post("/ingest", json={"documents": docs, "full_sync": full_sync}, headers=ADMIN)


def test_auth(client):
    assert client.post("/search", json={"query": "memória"}).status_code == 401
    assert client.post("/search", json={"query": "memória"}, headers={"Authorization": "Bearer x"}).status_code == 401
    # O token de leitura não pode ingerir.
    assert client.post("/ingest", json={"documents": []}, headers=READ).status_code == 403
    assert client.get("/healthz").status_code == 200


def test_ingest_is_incremental_and_search_finds_the_right_doc(client):
    docs = [
        {"source": "docs/postmortems/pm.md", "content": POSTMORTEM},
        {"source": "docs/runbooks/recriacao.md", "content": RUNBOOK},
    ]
    first = ingest(client, docs).json()
    assert first["inserted"] == 4 and first["unchanged"] == 0

    again = ingest(client, docs).json()
    assert again["inserted"] == 0 and again["unchanged"] == 4

    hits = client.post("/search", json={"query": "nó sem memória Argo CD", "k": 2}, headers=READ).json()["results"]
    assert hits[0]["source"] == "docs/postmortems/pm.md"

    hits = client.post("/search", json={"query": "seal-grafana-admin chave", "k": 1}, headers=READ).json()["results"]
    assert hits[0]["heading"] == "Recriação total do cluster > Passo 2"


def test_changed_section_replaces_only_that_chunk(client):
    ingest(client, [{"source": "r.md", "content": RUNBOOK}])
    edited = RUNBOOK.replace("Rode tofu apply", "Rode tofu apply -parallelism=4")
    r = ingest(client, [{"source": "r.md", "content": edited}]).json()
    assert (r["inserted"], r["deleted"], r["unchanged"]) == (1, 1, 1)


def test_full_sync_removes_missing_sources(client):
    ingest(client, [{"source": "a.md", "content": RUNBOOK}, {"source": "b.md", "content": POSTMORTEM}])
    r = ingest(client, [{"source": "a.md", "content": RUNBOOK}], full_sync=True).json()
    assert r["removed_sources"] == ["b.md"]
    assert client.get("/sources", headers=READ).json() == {"a.md": 2}


def test_rejects_weird_source_names(client):
    r = ingest(client, [{"source": "../../etc/passwd; DROP", "content": "x"}])
    assert r.status_code == 422


class _FlakyStore:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0

    def migrate(self) -> None:
        import psycopg

        self.calls += 1
        if self.calls <= self.failures:
            raise psycopg.OperationalError("connection refused")


def test_migrate_espera_o_banco_subir():
    from copilot.rag.api import migrate_when_ready

    store = _FlakyStore(failures=2)
    sleeps: list[float] = []
    migrate_when_ready(store, attempts=5, delay=1.5, sleep=sleeps.append)
    assert store.calls == 3
    assert sleeps == [1.5, 1.5]


def test_migrate_desiste_depois_das_tentativas():
    import psycopg
    import pytest

    from copilot.rag.api import migrate_when_ready

    store = _FlakyStore(failures=10)
    with pytest.raises(psycopg.OperationalError):
        migrate_when_ready(store, attempts=3, delay=0, sleep=lambda _: None)
    assert store.calls == 3
