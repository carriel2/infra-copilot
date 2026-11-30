"""Cliente da API do RAG (que roda no PaaS). Usa só o token de leitura."""

from __future__ import annotations

import httpx


class RagClient:
    def __init__(self, base_url: str, token: str | None, http: httpx.AsyncClient):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = http

    async def search(self, query: str, k: int = 4) -> str:
        resp = await self.http.post(
            f"{self.base_url}/search", json={"query": query, "k": k}, headers=self.headers
        )
        if resp.status_code >= 400:
            raise ValueError(f"RAG respondeu HTTP {resp.status_code}: {resp.text[:300]}")
        hits = resp.json()["results"]
        if not hits:
            return "Nenhum runbook ou postmortem relevante encontrado."
        blocks = []
        for i, hit in enumerate(hits, 1):
            blocks.append(
                f"[{i}] {hit['source']} > {hit['heading']} (relevância {hit['score']:.3f})\n{hit['content']}"
            )
        return "\n\n".join(blocks)
