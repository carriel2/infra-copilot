"""Transcrições legíveis e o relatório agregado (markdown) de uma rodada."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any


def load(results_file: Path) -> list[dict[str, Any]]:
    lines = results_file.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def transcript(record: dict[str, Any]) -> str:
    lines = [f"# {record['scenario']} · {record['model']} · tentativa {record['attempt']}", ""]
    verdict = record.get("verdict") or {}
    lines += [f"- Causa raiz: **{verdict.get('causa_raiz', '?')}** ({verdict.get('justificativa', '')})",
              f"- Ferramentas: {record['n_tools']} · {record['seconds']:.0f}s · custo estimado "
              f"US$ {record['cost_usd'] or 0:.3f}", ""]
    if record.get("error"):
        lines += [f"> Erro: {record['error']}", ""]
    lines.append("## Ferramentas chamadas")
    for i, call in enumerate(record["tool_calls"], 1):
        args = json.dumps(call["input"], ensure_ascii=False)
        flag = " (erro)" if call.get("is_error") else ""
        lines.append(f"{i}. `{call['name']}` {args}{flag}")
    lines += ["", "## Resposta final", "", record["answer"] or "(vazia)", ""]
    return "\n".join(lines)


def _fmt_score(values: list[float]) -> str:
    return f"{mean(values) * 100:.0f}%" if values else "-"


def render(records: list[dict[str, Any]]) -> str:
    models = sorted({r["model"] for r in records})
    scenarios: list[str] = []
    for r in records:
        if r["scenario"] not in scenarios:
            scenarios.append(r["scenario"])
    by_cell: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_cell[(r["scenario"], r["model"])].append(r)

    out = ["# Benchmark de diagnóstico do Infra Copilot", ""]
    out += ["Acerto = média da nota da causa raiz (correta 1, parcial 0,5, errada 0).", ""]

    out += ["## Resumo por modelo", "",
            "| Modelo | Acerto | Causa correta | Ferramentas (média) | Tempo (média) | Custo total |",
            "|---|---|---|---|---|---|"]
    for model in models:
        rs = [r for r in records if r["model"] == model]
        correct = sum(1 for r in rs if (r.get("verdict") or {}).get("causa_raiz") == "correta")
        cost = sum(r["cost_usd"] or 0 for r in rs)
        out.append(f"| {model} | {_fmt_score([r['score'] for r in rs])} | {correct}/{len(rs)} | "
                   f"{mean(r['n_tools'] for r in rs):.1f} | {mean(r['seconds'] for r in rs):.0f}s | US$ {cost:.2f} |")

    out += ["", "## Por cenário", "", "| Cenário | Dificuldade | " + " | ".join(models) + " |",
            "|---|---|" + "---|" * len(models)]
    for scenario in scenarios:
        first = next(r for r in records if r["scenario"] == scenario)
        cells = []
        for model in models:
            rs = by_cell.get((scenario, model), [])
            cells.append(f"{_fmt_score([r['score'] for r in rs])} ({len(rs)}x)" if rs else "-")
        warn = "" if all(r.get("fault_visible", True) for r in records if r["scenario"] == scenario) else " ⚠"
        out.append(f"| {scenario}{warn} | {first['difficulty']} | " + " | ".join(cells) + " |")

    misses = [r for r in records if r["score"] < 1.0]
    if misses:
        out += ["", "## Onde errou", ""]
        for r in misses:
            v = r.get("verdict") or {}
            out.append(f"- **{r['scenario']}** · {r['model']} #{r['attempt']} · {v.get('causa_raiz', r.get('error'))}: "
                       f"{v.get('justificativa', '')}")

    notes = []
    if any(not r.get("fault_visible", True) for r in records):
        notes.append("⚠ a falha não apareceu como esperado antes do diagnóstico em ao menos uma execução.")
    if any(r.get("served_by_fallback") for r in records):
        notes.append("Alguma resposta foi concluída pelo modelo de fallback (ver results.jsonl).")
    if notes:
        out += ["", "## Observações", ""] + [f"- {n}" for n in notes]
    return "\n".join(out) + "\n"
