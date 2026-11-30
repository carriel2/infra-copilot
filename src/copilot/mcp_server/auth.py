"""Autenticação por token estático (Authorization: Bearer) para o transporte HTTP.

Suficiente para um cliente só (Claude Code/Desktop com cabeçalho configurado).
Com vários usuários, o passo seguinte é OAuth, que o SDK do MCP já suporta via
TokenVerifier + AuthSettings.
"""

from __future__ import annotations

import hmac
import json

from starlette.types import ASGIApp, Receive, Scope, Send

PUBLIC_PATHS = {"/healthz"}


class BearerAuth:
    def __init__(self, app: ASGIApp, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        # compare_digest: tempo constante, não vaza por timing quantos bytes acertaram.
        if not hmac.compare_digest(header, self.expected):
            body = json.dumps({"error": "unauthorized"}).encode()
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")],
            })
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
