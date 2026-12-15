"""copilot-bench: injeta falhas, pede o diagnóstico e mede o acerto.

    copilot-bench plan                      mostra o que cada cenário faria (não toca em nada)
    copilot-bench smoke --mcp-url URL       um diagnóstico sem falha injetada (testa a conexão)
    copilot-bench run --kubeconfig K --mcp-url URL [--models ...] [--attempts N]
    copilot-bench restore --kubeconfig K    religa o auto-sync e limpa o que o bench criou
    copilot-bench report DIR                refaz o relatório de uma rodada

O token do servidor MCP vem de COPILOT_MCP_TOKEN; a credencial da Anthropic, do SDK
(ANTHROPIC_API_KEY ou `ant auth login`).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from copilot.bench import report
from copilot.bench.cluster import Kubectl, Lab
from copilot.bench.scenarios import Scenario, load_dir

log = logging.getLogger("copilot.bench")

DEFAULT_SCENARIOS = Path("bench/scenarios")
DEFAULT_OUT = Path("bench/results")
DEFAULT_MODEL = "claude-opus-5-5"


def _token() -> str:
    token = os.environ.get("COPILOT_MCP_TOKEN")
    if not token:
        raise SystemExit("defina COPILOT_MCP_TOKEN com o token do servidor MCP")
    return token


def _client() -> Any:
    import anthropic

    return anthropic.Anthropic()


def cmd_plan(args: argparse.Namespace) -> None:
    for s in load_dir(args.scenarios_dir, args.scenarios):
        print(f"\n== {s.id} ({s.difficulty}) — {s.title}\n   {s.description}")
        for step in s.inject:
            print(f"   injeta : kubectl -n <ns> {' '.join(step.argv)}" + (" < manifesto" if step.stdin else ""))
        for step in s.revert:
            print(f"   desfaz : kubectl -n <ns> {' '.join(step.argv)}")
        wait = f"; espera '{s.until.contains}' em até {s.until.timeout_seconds}s" if s.until else ""
        print(f"   assenta: {s.min_seconds}s{wait}")
        print(f"   gabarito: {s.truth.root_cause}")


def cmd_smoke(args: argparse.Namespace) -> None:
    from copilot.bench.agent import diagnose

    diag = diagnose(_client(), args.model, args.mcp_url, _token(), args.effort)
    for call in diag.tool_calls:
        print(f"- {call.name} {json.dumps(call.input, ensure_ascii=False)}{' (erro)' if call.is_error else ''}")
    print(f"\n{diag.answer}\n")
    cost = diag.usage.cost_usd(diag.model)
    print(f"{len(diag.tool_calls)} ferramentas · {diag.seconds:.0f}s · stop={diag.stop_reason} · "
          f"US$ {cost or 0:.3f} (estimado) · fallback={diag.served_by_fallback}")
    if diag.error:
        raise SystemExit(f"erro: {diag.error}")


def _attempt(client: Any, args: argparse.Namespace, scenario: Scenario, model: str, attempt: int,
             fault_visible: bool, run_id: str) -> dict[str, Any]:
    from copilot.bench.agent import diagnose
    from copilot.bench.judge import judge, score

    diag = diagnose(client, model, args.mcp_url, _token(), args.effort)
    verdict = None
    judge_error = None
    try:
        verdict = judge(client, args.judge_model, scenario, diag.answer)
    except Exception as exc:  # noqa: BLE001 - registra e segue; dá para reavaliar depois
        judge_error = f"{type(exc).__name__}: {exc}"[:300]
    return {
        "run_id": run_id,
        "scenario": scenario.id,
        "difficulty": scenario.difficulty,
        "model": model,
        "attempt": attempt,
        "effort": args.effort,
        "fault_visible": fault_visible,
        "answer": diag.answer,
        "tool_calls": [asdict(c) for c in diag.tool_calls],
        "n_tools": len(diag.tool_calls),
        "seconds": round(diag.seconds, 1),
        "usage": asdict(diag.usage),
        "cost_usd": diag.usage.cost_usd(model),
        "stop_reason": diag.stop_reason,
        "served_by_fallback": diag.served_by_fallback,
        "error": diag.error or judge_error,
        "judge_model": args.judge_model,
        "verdict": verdict.model_dump() if verdict else None,
        "score": score(verdict) if verdict else 0.0,
    }


def cmd_run(args: argparse.Namespace) -> None:
    scenarios = load_dir(args.scenarios_dir, args.scenarios)
    lab = Lab(Kubectl(args.kubeconfig))
    lab.verify_target()
    _token()
    client = _client()

    run_id = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out = args.out / run_id
    (out / "transcripts").mkdir(parents=True, exist_ok=True)
    (out / "run.json").write_text(json.dumps({
        "run_id": run_id, "models": args.models, "attempts": args.attempts, "effort": args.effort,
        "judge_model": args.judge_model, "scenarios": [s.id for s in scenarios], "cooldown": args.cooldown,
    }, indent=2), encoding="utf-8")
    results_file = out / "results.jsonl"
    log.info("rodada %s: %d cenário(s) × %d modelo(s) × %d tentativa(s)", run_id, len(scenarios),
             len(args.models), args.attempts)

    for index, scenario in enumerate(scenarios):
        if index:
            log.info("esperando %ss para as métricas do cenário anterior assentarem", args.cooldown)
            time.sleep(args.cooldown)
        saved: list[dict[str, Any]] = []
        try:
            log.info("[%s] injetando: %s", scenario.id, scenario.title)
            visible = lab.inject(scenario, saved)
            log.info("[%s] falha %s; diagnosticando", scenario.id, "visível" if visible else "NÃO apareceu")
            jobs = [(m, a) for m in args.models for a in range(1, args.attempts + 1)]
            # Todos os modelos/tentativas olham o mesmo estado ao mesmo tempo: comparação justa.
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                futures = [pool.submit(_attempt, client, args, scenario, m, a, visible, run_id) for m, a in jobs]
                records = [f.result() for f in futures]
        finally:
            log.info("[%s] desfazendo (auto-sync religado; o Argo CD volta ao estado do Git)", scenario.id)
            lab.restore(scenario, saved[0] if saved else None)
        with results_file.open("a", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                name = f"{record['scenario']}__{record['model']}__{record['attempt']}.md"
                (out / "transcripts" / name).write_text(report.transcript(record), encoding="utf-8")
                v = record["verdict"] or {}
                log.info("[%s] %s #%d: %s (%d ferramentas, %.0fs)", scenario.id, record["model"], record["attempt"],
                         v.get("causa_raiz", record["error"]), record["n_tools"], record["seconds"])

    (out / "report.md").write_text(report.render(report.load(results_file)), encoding="utf-8")
    print(f"\nrelatório: {out / 'report.md'}")


def cmd_restore(args: argparse.Namespace) -> None:
    lab = Lab(Kubectl(args.kubeconfig))
    lab.verify_target()
    for scenario in load_dir(args.scenarios_dir):
        lab.apply(scenario.revert, check=False)
    lab.restore(None, None)
    print(f"ambiente de volta: {lab.status()}")


def cmd_report(args: argparse.Namespace) -> None:
    path = args.dir / "report.md"
    path.write_text(report.render(report.load(args.dir / "results.jsonl")), encoding="utf-8")
    print(path.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="copilot-bench", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scenarios-dir", type=Path, default=DEFAULT_SCENARIOS)
    sub = p.add_subparsers(dest="cmd", required=True)

    plan = sub.add_parser("plan")
    plan.add_argument("--scenarios", nargs="*")
    plan.set_defaults(func=cmd_plan)

    smoke = sub.add_parser("smoke")
    smoke.add_argument("--mcp-url", required=True)
    smoke.add_argument("--model", default=DEFAULT_MODEL)
    smoke.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    smoke.set_defaults(func=cmd_smoke)

    run = sub.add_parser("run")
    run.add_argument("--kubeconfig", required=True)
    run.add_argument("--mcp-url", required=True)
    run.add_argument("--models", nargs="+", default=[DEFAULT_MODEL])
    run.add_argument("--attempts", type=int, default=1, help="diagnósticos por modelo em cada falha injetada")
    run.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    run.add_argument("--judge-model", default=DEFAULT_MODEL)
    run.add_argument("--scenarios", nargs="*")
    run.add_argument("--cooldown", type=int, default=300, help="segundos entre cenários")
    run.add_argument("--out", type=Path, default=DEFAULT_OUT)
    run.set_defaults(func=cmd_run)

    restore = sub.add_parser("restore")
    restore.add_argument("--kubeconfig", required=True)
    restore.set_defaults(func=cmd_restore)

    rep = sub.add_parser("report")
    rep.add_argument("dir", type=Path)
    rep.set_defaults(func=cmd_report)
    return p


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr] - console do Windows
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
