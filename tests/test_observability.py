import anyio
import httpx
import pytest

from copilot.mcp_server.observability import Observability, parse_duration


def make(handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Observability("http://prom", "http://am", "http://loki", http)


def run(coro_fn, *args):
    return anyio.run(coro_fn, *args)


def test_parse_duration_caps_at_maximum():
    assert parse_duration("15m") == 900
    assert parse_duration("30d") == 7 * 86400
    with pytest.raises(ValueError):
        parse_duration("ontem")


def test_query_formats_and_limits_series():
    def handler(req: httpx.Request):
        assert req.url.path == "/api/v1/query"
        result = [{"metric": {"__name__": "up", "pod": f"p{i}"}, "value": [0, "1"]} for i in range(50)]
        return httpx.Response(200, json={"data": {"resultType": "vector", "result": result}})

    out = run(make(handler).query, "up")
    assert 'up{pod="p0"} = 1' in out
    assert "mais 10 séries" in out


def test_query_error_is_explained():
    def handler(req):
        return httpx.Response(400, text='{"error":"parse error at char 5"}')

    with pytest.raises(ValueError, match="parse error"):
        run(make(handler).query, "up{")


def test_active_alerts():
    def handler(req):
        return httpx.Response(200, json=[{
            "labels": {"alertname": "PlatformAppErrorBudgetBurn", "severity": "critical",
                       "namespace": "platform-app-prod"},
            "annotations": {"summary": "Consumo rápido do orçamento de erro"},
            "startsAt": "2026-11-30T10:00:00Z", "status": {"silencedBy": []},
        }])

    out = run(make(handler).active_alerts)
    assert "[critical] PlatformAppErrorBudgetBurn (platform-app-prod)" in out


def test_search_logs_requires_selector_and_sorts():
    def handler(req):
        return httpx.Response(200, json={"data": {"result": [
            {"stream": {"pod": "a"}, "values": [["1764500000000000000", "antigo"]]},
            {"stream": {"pod": "b"}, "values": [["1764500100000000000", "novo"]]},
        ]}})

    obs = make(handler)
    with pytest.raises(ValueError, match="seletor"):
        run(obs.search_logs, 'error')
    out = run(obs.search_logs, '{namespace="x"}')
    assert out.index("novo") < out.index("antigo")
