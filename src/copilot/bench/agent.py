"""O diagnóstico em si: o modelo recebe o chamado e usa as ferramentas do copilot.

As ferramentas chegam pelo conector MCP da API da Anthropic: a API conecta direto no
servidor MCP publicado (o mesmo que o Claude Code usa), então o benchmark mede o
copilot exatamente como ele roda, sem um loop de ferramentas local.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import anthropic

from copilot.mcp_server.server import INSTRUCTIONS

MCP_BETA = "mcp-client-2025-11-20"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Modelos com fallback no servidor: se um classificador recusar, outro modelo continua.
# O resultado registra quando isso acontece, para não contar como acerto do modelo medido.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}
SERVER_NAME = "infra-copilot"

SYSTEM = INSTRUCTIONS + """
Você está atendendo um chamado de plantão. Investigue com as ferramentas antes de
concluir; não invente dado que nenhuma ferramenta mostrou. Termine com estas seções:

## Causa raiz
Uma ou duas frases. Se não houver problema real, diga isso explicitamente.

## Evidências
O que cada ferramenta mostrou que sustenta a conclusão.

## Correção sugerida
O que mudar (de preferência no repositório GitOps) e como confirmar que resolveu.
"""

TICKET = (
    "Chegou um chamado dizendo que algo não está certo com o platform-app no ambiente dev "
    "(namespace platform-app-dev), começando há poucos minutos. Investigue e diga qual é a causa raiz. "
    "Se não encontrar problema, diga isso claramente."
)

# USD por milhão de tokens: entrada, saída, escrita no cache, leitura do cache. Estimativa.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
    "claude-fable-5-2": (8.00, 40.00, 10.00, 0.20),
}


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    is_error: bool = False
    result_preview: str = ""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def add(self, usage: Any) -> None:
        for name in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
            setattr(self, name, getattr(self, name) + (getattr(usage, name, 0) or 0))

    def cost_usd(self, model: str) -> float | None:
        price = PRICES.get(model)
        if price is None:
            return None
        p_in, p_out, p_write, p_read = price
        return (self.input_tokens * p_in + self.output_tokens * p_out
                + self.cache_creation_input_tokens * p_write + self.cache_read_input_tokens * p_read) / 1_000_000


@dataclass
class Diagnosis:
    model: str
    answer: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    seconds: float = 0.0
    stop_reason: str | None = None
    served_by_fallback: bool = False
    error: str | None = None


def _text(block: Any) -> str:
    content = getattr(block, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(getattr(c, "text", "") or "" for c in content)
    return ""


def summarize(responses: list[Any], model: str) -> Diagnosis:
    """Junta as respostas (uma por retomada de pause_turn) num diagnóstico só."""
    diag = Diagnosis(model=model, answer="")
    calls_by_id: dict[str, ToolCall] = {}
    final_text: list[str] = []
    for response in responses:
        diag.usage.add(response.usage)
        diag.stop_reason = response.stop_reason
        iterations = getattr(response.usage, "iterations", None) or []
        if any(getattr(it, "type", None) == "fallback_message" for it in iterations):
            diag.served_by_fallback = True
        for block in response.content:
            kind = getattr(block, "type", None)
            if kind == "mcp_tool_use":
                call = ToolCall(name=block.name, input=dict(getattr(block, "input", {}) or {}))
                calls_by_id[block.id] = call
                diag.tool_calls.append(call)
                final_text = []  # o texto que vale é o que vem depois da última ferramenta
            elif kind == "mcp_tool_result":
                call = calls_by_id.get(getattr(block, "tool_use_id", ""))
                if call:
                    call.is_error = bool(getattr(block, "is_error", False))
                    call.result_preview = _text(block)[:400]
            elif kind == "text":
                final_text.append(block.text)
    diag.answer = "\n".join(t for t in final_text if t.strip()).strip()
    return diag


def diagnose(client: anthropic.Anthropic, model: str, mcp_url: str, mcp_token: str, effort: str = "high",
             max_resumes: int = 8) -> Diagnosis:
    betas = [MCP_BETA]
    extra: dict[str, Any] = {}
    if model in FALLBACK_MODELS:
        betas.append(FALLBACK_BETA)
        extra["fallbacks"] = "default"
    messages: list[dict[str, Any]] = [{"role": "user", "content": TICKET}]
    responses: list[Any] = []
    start = time.monotonic()
    try:
        for _ in range(max_resumes + 1):
            with client.beta.messages.stream(
                model=model,
                max_tokens=64000,
                system=SYSTEM,
                betas=betas,
                output_config={"effort": effort},
                mcp_servers=[{"type": "url", "url": mcp_url, "name": SERVER_NAME, "authorization_token": mcp_token}],
                tools=[{"type": "mcp_toolset", "mcp_server_name": SERVER_NAME}],
                messages=messages,
                **extra,
            ) as stream:
                response = stream.get_final_message()
            responses.append(response)
            if response.stop_reason != "pause_turn":
                break
            # O loop de ferramentas no servidor pausou: devolve a resposta como está e continua.
            messages.append({"role": "assistant", "content": response.content})
    except anthropic.APIError as exc:
        diag = summarize(responses, model)
        diag.error = f"{type(exc).__name__}: {exc}"[:500]
        diag.seconds = time.monotonic() - start
        return diag
    diag = summarize(responses, model)
    diag.seconds = time.monotonic() - start
    if diag.stop_reason == "refusal":
        diag.error = "o modelo recusou a tarefa (stop_reason=refusal)"
    elif diag.stop_reason == "pause_turn":
        diag.error = f"parou após {max_resumes} retomadas sem concluir"
    return diag
