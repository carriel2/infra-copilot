import pytest
from pydantic import ValidationError

from copilot.config import McpSettings, RagSettings

STRONG_A = "a" * 32
STRONG_B = "b" * 32


def rag(**overrides):
    values = {"database_url": "postgresql://x", "rag_api_token": STRONG_A, "rag_admin_token": STRONG_B}
    values.update(overrides)
    return RagSettings(_env_file=None, **values)


@pytest.mark.parametrize("bad", ["", "   ", "curto", "${globals.API_TOKEN}"])
def test_rag_refuses_weak_or_unfilled_tokens(bad):
    with pytest.raises(ValidationError, match="pelo menos 24"):
        rag(rag_api_token=bad)


def test_rag_tokens_must_differ():
    with pytest.raises(ValidationError, match="diferentes"):
        rag(rag_admin_token=STRONG_A)


def test_rag_accepts_strong_tokens():
    assert rag().rag_port == 8080


def test_mcp_token_optional_but_strong_when_set():
    assert McpSettings(_env_file=None).mcp_token is None
    with pytest.raises(ValidationError, match="MCP_TOKEN"):
        McpSettings(_env_file=None, mcp_token="123")


def test_listas_vem_de_variavel_separada_por_virgula(monkeypatch):
    from copilot.config import McpSettings

    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "copilot.exemplo.com")
    monkeypatch.setenv("ALLOWED_NAMESPACES", "platform-app-dev, argocd ,,monitoring")
    s = McpSettings(_env_file=None)
    assert s.mcp_allowed_hosts == ["copilot.exemplo.com"]
    assert s.allowed_namespaces == ["platform-app-dev", "argocd", "monitoring"]
