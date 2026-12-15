"""O que o harness faz no cluster: injetar, esperar a falha aparecer e desfazer.

O Argo CD do ambiente tem selfHeal: uma mudança feita com kubectl seria desfeita em
segundos. Por isso o auto-sync da Application de dev fica desligado só enquanto o
cenário roda. Para desfazer, basta religá-lo: o próprio GitOps devolve o estado do Git.
O ApplicationSet precisa permitir isso (ignoreApplicationDifferences em /spec/syncPolicy).
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from copilot.bench.scenarios import Scenario, Step, Wait

log = logging.getLogger("copilot.bench")

BENCH_LABEL = "app.kubernetes.io/managed-by=copilot-bench"
# Tipos que um cenário pode criar fora do Git. O restore apaga os que têm o label do bench.
BENCH_KINDS = "networkpolicies,resourcequotas,limitranges"
DEFAULT_AUTOSYNC = {"prune": True, "selfHeal": True}


class LabError(RuntimeError):
    pass


Runner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass
class Kubectl:
    """Chama o kubectl sempre com o kubeconfig explícito; nunca o contexto padrão da máquina."""

    kubeconfig: str
    binary: str = "kubectl"
    runner: Runner = subprocess.run

    def run(self, args: list[str] | tuple[str, ...], namespace: str | None, stdin: str | None = None,
            check: bool = True) -> str:
        argv = [self.binary, "--kubeconfig", self.kubeconfig]
        if namespace:
            argv += ["-n", namespace]
        argv += list(args)
        result = self.runner(argv, input=stdin, capture_output=True, text=True, timeout=120)  # noqa: S603
        if check and result.returncode != 0:
            raise LabError(f"kubectl {' '.join(args[:3])} falhou: {result.stderr.strip()[:500]}")
        return result.stdout


@dataclass
class Lab:
    kube: Kubectl
    namespace: str = "platform-app-dev"
    app: str = "platform-app-dev"
    argocd_namespace: str = "argocd"
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    # ------------------------------------------------------------------ guarda

    def verify_target(self) -> None:
        """Confere que o kubeconfig aponta para o cluster da plataforma antes de mudar qualquer coisa."""
        out = self.kube.run(["get", "application", self.app, "-o", "jsonpath={.spec.destination.namespace}"],
                            self.argocd_namespace, check=False)
        if out.strip() != self.namespace:
            raise LabError(
                f"este kubeconfig não parece ser o da plataforma: a Application {self.argocd_namespace}/{self.app} "
                f"não existe ou não implanta em {self.namespace}. Nada foi alterado."
            )

    # ------------------------------------------------------------------ auto-sync

    def _app(self) -> dict[str, Any]:
        return json.loads(self.kube.run(["get", "application", self.app, "-o", "json"], self.argocd_namespace))

    def autosync(self) -> dict[str, Any] | None:
        return (self._app().get("spec", {}).get("syncPolicy") or {}).get("automated")

    def disable_autosync(self) -> dict[str, Any]:
        saved = self.autosync()
        if not saved:
            raise LabError("o auto-sync já está desligado; rode `copilot-bench restore` antes de começar")
        patch = [{"op": "remove", "path": "/spec/syncPolicy/automated"}]
        self.kube.run(["patch", "application", self.app, "--type", "json", "-p", json.dumps(patch)],
                      self.argocd_namespace)
        self.sleep(2)
        if self.autosync():
            raise LabError("o ApplicationSet religou o auto-sync: falta ignoreApplicationDifferences em /spec/syncPolicy")
        return saved

    def enable_autosync(self, saved: dict[str, Any] | None = None) -> None:
        patch = {"spec": {"syncPolicy": {"automated": saved or DEFAULT_AUTOSYNC}}}
        self.kube.run(["patch", "application", self.app, "--type", "merge", "-p", json.dumps(patch)],
                      self.argocd_namespace)
        # Pede ao Argo CD para comparar com o Git agora, sem esperar o ciclo de 3 minutos.
        self.kube.run(["annotate", "application", self.app, "argocd.argoproj.io/refresh=normal", "--overwrite"],
                      self.argocd_namespace)

    # ------------------------------------------------------------------ cenário

    def clear_events(self) -> None:
        """Eventos de cenários anteriores confundiriam o diagnóstico do próximo."""
        self.kube.run(["delete", "events", "--all"], self.namespace, check=False)

    def apply(self, steps: tuple[Step, ...], check: bool = True) -> None:
        for step in steps:
            self.kube.run(step.argv, self.namespace, stdin=step.stdin, check=check)

    def wait_for(self, wait: Wait) -> bool:
        deadline = self.clock() + wait.timeout_seconds
        while True:
            out = self.kube.run(wait.argv, self.namespace, check=False)
            if wait.contains in out:
                return True
            if self.clock() >= deadline:
                return False
            self.sleep(10)

    def inject(self, scenario: Scenario, saved_box: list[dict[str, Any]]) -> bool:
        """Injeta e espera a falha aparecer. Devolve se ela apareceu como esperado.

        O auto-sync salvo vai para saved_box assim que é desligado: se a injeção falhar no
        meio, quem chamou ainda consegue religá-lo com a configuração original.
        """
        self.clear_events()
        saved_box.append(self.disable_autosync())
        self.apply(scenario.inject)
        self.sleep(scenario.min_seconds)
        if scenario.until and not self.wait_for(scenario.until):
            log.warning("%s: a falha não apareceu como esperado em %ss", scenario.id, scenario.until.timeout_seconds)
            return False
        return True

    def status(self) -> str:
        """Ex.: "Synced/Healthy/Healthy" = sync do Argo CD / saúde da Application / fase do Rollout."""
        app = self.kube.run(["get", "application", self.app, "-o",
                             "jsonpath={.status.sync.status}/{.status.health.status}"], self.argocd_namespace, check=False)
        rollout = self.kube.run(["get", "rollouts.argoproj.io", "-o", "jsonpath={.items[*].status.phase}"],
                                self.namespace, check=False)
        return f"{app.strip()}/{rollout.strip() or '?'}"

    def restore(self, scenario: Scenario | None, saved: dict[str, Any] | None, timeout_seconds: int = 900) -> None:
        if scenario:
            self.apply(scenario.revert, check=False)
        self.kube.run(["delete", BENCH_KINDS, "-l", BENCH_LABEL, "--ignore-not-found"], self.namespace, check=False)
        self.enable_autosync(saved)
        self.sleep(15)  # deixa o Argo CD reagir; logo após o patch o status ainda é o antigo
        deadline = self.clock() + timeout_seconds
        while (state := self.status()) != "Synced/Healthy/Healthy":
            if self.clock() >= deadline:
                raise LabError(f"o ambiente não voltou ao normal em {timeout_seconds}s (Argo CD: {state})")
            self.sleep(10)
