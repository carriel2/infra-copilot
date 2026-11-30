"""Consultas ao Prometheus, Alertmanager e Loki pelas APIs HTTP (só GET)."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

MAX_SERIES = 40
MAX_LOG_LINES = 200
_DURATION = re.compile(r"^(\d+)([smhd])$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: str, maximum: str = "7d") -> int:
    """'15m' -> 900. Limita ao máximo para ninguém pedir 1 ano de logs."""
    def seconds(v: str) -> int:
        m = _DURATION.match(v.strip())
        if not m:
            raise ValueError(f"duração inválida '{v}': use número + s/m/h/d, ex. 30m")
        return int(m.group(1)) * _UNIT_SECONDS[m.group(2)]
    return min(seconds(value), seconds(maximum))


def _labels(metric: dict[str, str]) -> str:
    name = metric.get("__name__", "")
    rest = ", ".join(f'{k}="{v}"' for k, v in sorted(metric.items()) if k != "__name__")
    return f"{name}{{{rest}}}"


def _fmt_value(raw: str) -> str:
    try:
        number = float(raw)
    except ValueError:
        return raw
    return f"{number:.6g}"


class Observability:
    def __init__(self, prometheus_url: str, alertmanager_url: str, loki_url: str,
                 http: httpx.AsyncClient):
        self.prometheus_url = prometheus_url.rstrip("/")
        self.alertmanager_url = alertmanager_url.rstrip("/")
        self.loki_url = loki_url.rstrip("/")
        self.http = http

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        resp = await self.http.get(url, params=params)
        if resp.status_code >= 400:
            # O corpo de erro do Prometheus/Loki explica o problema da consulta;
            # devolver isso ajuda o modelo a corrigir a PromQL/LogQL sozinho.
            raise ValueError(f"HTTP {resp.status_code} em {url}: {resp.text[:500]}")
        return resp.json()

    # ------------------------------------------------------------------ Prometheus

    async def query(self, promql: str) -> str:
        body = await self._get(f"{self.prometheus_url}/api/v1/query", {"query": promql})
        data = body["data"]
        result = data["result"]
        if data["resultType"] == "scalar":
            return f"escalar: {_fmt_value(result[1])}"
        if not result:
            return "Sem resultado (nenhuma série casou com a consulta)."
        lines = [f"{_labels(s['metric'])} = {_fmt_value(s['value'][1])}" for s in result[:MAX_SERIES]]
        if len(result) > MAX_SERIES:
            lines.append(f"... mais {len(result) - MAX_SERIES} séries; agregue com sum/topk.")
        return "\n".join(lines)

    async def query_range_summary(self, promql: str, since: str = "1h", step: str = "1m") -> str:
        """Resume a série no período (mín, máx, primeiro, último) em vez de despejar pontos."""
        end = time.time()
        start = end - parse_duration(since)
        body = await self._get(
            f"{self.prometheus_url}/api/v1/query_range",
            {"query": promql, "start": start, "end": end, "step": parse_duration(step, "1h")},
        )
        result = body["data"]["result"]
        if not result:
            return "Sem resultado no período."
        lines = []
        for s in result[:MAX_SERIES]:
            values = [float(v[1]) for v in s["values"] if v[1] not in ("NaN", "+Inf", "-Inf")]
            if not values:
                continue
            lines.append(
                f"{_labels(s['metric'])}: primeiro={values[0]:.6g} último={values[-1]:.6g} "
                f"mín={min(values):.6g} máx={max(values):.6g} pontos={len(values)}"
            )
        if len(result) > MAX_SERIES:
            lines.append(f"... mais {len(result) - MAX_SERIES} séries.")
        return "\n".join(lines) or "Só valores não numéricos no período."

    async def active_alerts(self) -> str:
        alerts = await self._get(f"{self.alertmanager_url}/api/v2/alerts", {"active": "true"})
        if not alerts:
            return "Nenhum alerta ativo."
        lines = []
        for a in sorted(alerts, key=lambda x: x["labels"].get("severity", "")):
            labels = a["labels"]
            ann = a.get("annotations", {})
            where = labels.get("namespace") or labels.get("instance") or labels.get("node") or "-"
            lines.append(
                f"- [{labels.get('severity', '?')}] {labels.get('alertname')} ({where}) "
                f"desde {a.get('startsAt', '?')}: {ann.get('summary') or ann.get('description') or ''}"
                + (" [silenciado]" if a.get("status", {}).get("silencedBy") else "")
            )
        return f"{len(alerts)} alerta(s) ativo(s):\n" + "\n".join(lines)

    # ------------------------------------------------------------------ Loki

    async def search_logs(self, logql: str, since: str = "30m", limit: int = 100) -> str:
        if "{" not in logql:
            raise ValueError('LogQL precisa de um seletor de stream, ex.: {namespace="platform-app-dev"} |= "error"')
        limit = max(1, min(limit, MAX_LOG_LINES))
        end_ns = time.time_ns()
        start_ns = end_ns - parse_duration(since) * 1_000_000_000
        body = await self._get(
            f"{self.loki_url}/loki/api/v1/query_range",
            {"query": logql, "start": start_ns, "end": end_ns, "limit": limit, "direction": "backward"},
        )
        entries: list[tuple[str, str, str]] = []
        for stream in body["data"]["result"]:
            labels = stream.get("stream", {})
            source = labels.get("pod") or labels.get("app") or labels.get("job") or "?"
            for ts, line in stream.get("values", []):
                entries.append((ts, source, line))
        if not entries:
            return "Nenhuma linha de log no período."
        entries.sort(reverse=True)
        lines = [f"{_ns_to_iso(ts)} [{src}] {line}" for ts, src, line in entries[:limit]]
        return f"{len(lines)} linha(s), mais recentes primeiro:\n" + "\n".join(lines)


def _ns_to_iso(ts: str) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts) / 1e9))
