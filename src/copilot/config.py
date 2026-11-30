"""Configuração por variáveis de ambiente (12-factor). Nenhum segredo tem valor padrão."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _csv(value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        return value
    return [item.strip() for item in value.split(",") if item.strip()]


CsvList = Annotated[list[str], NoDecode]


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # stdio: cliente local (Claude Code/Desktop) abre o processo.
    # http: servidor remoto, dentro do cluster, atrás do ingress com TLS.
    mcp_transport: Literal["stdio", "http"] = "stdio"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8000
    # Token exigido no modo http (Authorization: Bearer ...). Sem ele o servidor não sobe,
    # a não ser que mcp_allow_no_auth seja ligado de propósito (só para teste local).
    mcp_token: SecretStr | None = None
    mcp_allow_no_auth: bool = False
    # Valores aceitos no cabeçalho Host (proteção contra DNS rebinding). Ex.: copilot.exemplo.com
    mcp_allowed_hosts: CsvList = Field(default_factory=list)

    # Endpoints internos do kube-prometheus-stack e do Loki (nomes do gitops-platform).
    prometheus_url: str = "http://kps-prometheus.monitoring.svc:9090"
    alertmanager_url: str = "http://kps-alertmanager.monitoring.svc:9093"
    loki_url: str = "http://loki.monitoring.svc:3100"

    # API do RAG (roda no PaaS). Vazio desliga a ferramenta search_runbooks.
    rag_url: str = ""
    rag_token: SecretStr | None = None

    # Namespaces que as ferramentas podem ler. Vazio = todos os que o RBAC permitir.
    allowed_namespaces: CsvList = Field(default_factory=list)

    # Nome da nuvem no clouds.yaml. Vazio desliga a ferramenta de quota do OpenStack.
    os_cloud: str = ""

    http_timeout_seconds: float = 15.0
    max_output_chars: int = 12_000

    def model_post_init(self, __context: object) -> None:
        self.mcp_allowed_hosts = _csv(self.mcp_allowed_hosts)
        self.allowed_namespaces = _csv(self.allowed_namespaces)


class RagSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: SecretStr
    # Token de leitura (busca) e token de escrita (ingestão) separados:
    # o servidor MCP só recebe o de leitura.
    rag_api_token: SecretStr
    rag_admin_token: SecretStr
    # Multilíngue porque os runbooks são em português.
    embed_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embed_dim: int = 384
    rag_host: str = "0.0.0.0"  # noqa: S104 - roda em container
    rag_port: int = 8080
