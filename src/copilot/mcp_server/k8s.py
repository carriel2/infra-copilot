"""Leitura do estado do cluster: nós, pods com problema, eventos, logs, Argo CD e Argo Rollouts.

Só usa verbos get/list (ver deploy/k8s/rbac.yaml). As funções recebem os clientes
já criados, para os testes passarem dublês no lugar da API real.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from kubernetes import client, config
from kubernetes.client.rest import ApiException

BAD_WAITING_REASONS = {
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "ErrImagePull",
    "CreateContainerConfigError",
    "CreateContainerError",
    "InvalidImageName",
    "RunContainerError",
}
RESTART_THRESHOLD = 3


class NamespaceNotAllowed(ValueError):
    pass


class Kube:
    """Clientes da API do Kubernetes, criados uma vez por processo."""

    def __init__(self, core: Any, custom: Any, allowed_namespaces: list[str] | None = None):
        self.core = core
        self.custom = custom
        self.allowed = set(allowed_namespaces or [])

    @classmethod
    def from_environment(cls, allowed_namespaces: list[str] | None = None) -> Kube:
        try:
            config.load_incluster_config()  # rodando como pod: usa a ServiceAccount
        except config.ConfigException:
            config.load_kube_config()  # rodando local: usa o kubeconfig
        return cls(client.CoreV1Api(), client.CustomObjectsApi(), allowed_namespaces)

    def check_namespace(self, namespace: str | None) -> None:
        if namespace and self.allowed and namespace not in self.allowed:
            raise NamespaceNotAllowed(
                f"namespace '{namespace}' fora da lista permitida: {', '.join(sorted(self.allowed))}"
            )

    def _visible(self, namespace: str) -> bool:
        return not self.allowed or namespace in self.allowed


def _age(ts: datetime | None) -> str:
    if ts is None:
        return "?"
    seconds = int((datetime.now(UTC) - ts).total_seconds())
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


# --------------------------------------------------------------------------- nós e pods


def cluster_overview(kube: Kube) -> str:
    nodes = kube.core.list_node().items
    lines = [f"Nós ({len(nodes)}):"]
    for node in nodes:
        conditions = {c.type: c.status for c in (node.status.conditions or [])}
        ready = "Ready" if conditions.get("Ready") == "True" else "NotReady"
        pressure = [t for t in ("MemoryPressure", "DiskPressure", "PIDPressure") if conditions.get(t) == "True"]
        labels = node.metadata.labels or {}
        roles = [k.split("/", 1)[1] for k in labels if k.startswith("node-role.kubernetes.io/")] or ["worker"]
        alloc = node.status.allocatable or {}
        lines.append(
            f"- {node.metadata.name}: {ready}, papéis={','.join(roles)}, "
            f"kubelet={node.status.node_info.kubelet_version}, "
            f"cpu={alloc.get('cpu', '?')}, mem={alloc.get('memory', '?')}"
            + (f", PRESSÃO: {','.join(pressure)}" if pressure else "")
            + (", cordon" if node.spec.unschedulable else "")
        )

    pods = [p for p in kube.core.list_pod_for_all_namespaces().items if kube._visible(p.metadata.namespace)]
    phases = Counter(p.status.phase for p in pods)
    lines.append(f"\nPods ({len(pods)}): " + ", ".join(f"{k}={v}" for k, v in sorted(phases.items())))
    return "\n".join(lines)


def _pod_problems(pod: Any) -> list[str]:
    problems: list[str] = []
    phase = pod.status.phase
    if phase not in ("Running", "Succeeded"):
        reason = pod.status.reason or ""
        problems.append(f"fase {phase}" + (f" ({reason})" if reason else ""))
    for cs in pod.status.container_statuses or []:
        state = cs.state
        if state and state.waiting and state.waiting.reason in BAD_WAITING_REASONS:
            problems.append(f"{cs.name}: {state.waiting.reason}")
        if cs.restart_count >= RESTART_THRESHOLD:
            last = cs.last_state.terminated if cs.last_state else None
            detail = f", último término: {last.reason} (exit {last.exit_code})" if last else ""
            problems.append(f"{cs.name}: {cs.restart_count} restarts{detail}")
        elif phase == "Running" and not cs.ready and not (state and state.waiting):
            problems.append(f"{cs.name}: não está Ready")
    if phase == "Pending":
        for cond in pod.status.conditions or []:
            if cond.type == "PodScheduled" and cond.status == "False" and cond.message:
                problems.append(f"não agendado: {cond.message}")
    return problems


def problem_pods(kube: Kube, namespace: str | None = None) -> str:
    kube.check_namespace(namespace)
    pods = (
        kube.core.list_namespaced_pod(namespace).items
        if namespace
        else kube.core.list_pod_for_all_namespaces().items
    )
    lines = []
    for pod in pods:
        if not kube._visible(pod.metadata.namespace):
            continue
        problems = _pod_problems(pod)
        if problems:
            lines.append(
                f"- {pod.metadata.namespace}/{pod.metadata.name} "
                f"(nó {pod.spec.node_name or '-'}, idade {_age(pod.metadata.creation_timestamp)}): "
                + "; ".join(problems)
            )
    if not lines:
        return "Nenhum pod com problema" + (f" em {namespace}." if namespace else " no cluster.")
    return f"{len(lines)} pod(s) com problema:\n" + "\n".join(lines)


def warning_events(kube: Kube, namespace: str | None = None, object_name: str | None = None,
                   limit: int = 30) -> str:
    kube.check_namespace(namespace)
    selector = "type=Warning" + (f",involvedObject.name={object_name}" if object_name else "")
    events = (
        kube.core.list_namespaced_event(namespace, field_selector=selector).items
        if namespace
        else kube.core.list_event_for_all_namespaces(field_selector=selector).items
    )
    events = [e for e in events if kube._visible(e.metadata.namespace)]

    def when(e: Any) -> datetime:
        return e.last_timestamp or e.event_time or e.metadata.creation_timestamp or datetime.min.replace(tzinfo=UTC)

    events.sort(key=when, reverse=True)
    if not events:
        return "Nenhum evento Warning recente."
    lines = []
    for e in events[:limit]:
        obj = e.involved_object
        lines.append(
            f"- há {_age(when(e))} {e.metadata.namespace}/{obj.kind}/{obj.name}: "
            f"{e.reason} (x{e.count or 1}): {e.message}"
        )
    return "\n".join(lines)


def pod_logs(kube: Kube, namespace: str, pod: str, container: str | None = None,
             tail_lines: int = 100, previous: bool = False) -> str:
    kube.check_namespace(namespace)
    tail_lines = max(1, min(tail_lines, 500))
    try:
        return kube.core.read_namespaced_pod_log(
            pod, namespace, container=container, tail_lines=tail_lines, previous=previous, timestamps=True
        ) or "(log vazio)"
    except ApiException as exc:
        if exc.status == 400 and previous:
            return "Não há execução anterior desse container (ele não reiniciou)."
        raise


# --------------------------------------------------------------------------- Argo CD / Rollouts


def argocd_apps(kube: Kube, argocd_namespace: str = "argocd") -> str:
    apps = kube.custom.list_namespaced_custom_object(
        "argoproj.io", "v1alpha1", argocd_namespace, "applications"
    )["items"]
    lines = []
    unhealthy = 0
    for app in sorted(apps, key=lambda a: a["metadata"]["name"]):
        status = app.get("status", {})
        sync = status.get("sync", {}).get("status", "?")
        health = status.get("health", {})
        op = status.get("operationState", {})
        bad = sync != "Synced" or health.get("status") != "Healthy"
        unhealthy += bad
        line = f"- {'!! ' if bad else ''}{app['metadata']['name']}: sync={sync}, health={health.get('status', '?')}"
        if health.get("message"):
            line += f", msg={health['message']}"
        if op.get("phase") and op.get("phase") != "Succeeded":
            line += f", última operação={op['phase']}: {op.get('message', '')}"
        rev = status.get("sync", {}).get("revision")
        if rev:
            line += f", revisão={rev[:7]}"
        lines.append(line)
    header = f"{len(apps)} Applications, {unhealthy} fora de Synced/Healthy:"
    return header + "\n" + "\n".join(lines)


def rollout_status(kube: Kube, namespace: str, name: str | None = None) -> str:
    kube.check_namespace(namespace)
    rollouts = kube.custom.list_namespaced_custom_object(
        "argoproj.io", "v1alpha1", namespace, "rollouts"
    )["items"]
    if name:
        rollouts = [r for r in rollouts if r["metadata"]["name"] == name]
    if not rollouts:
        return f"Nenhum Rollout{f' {name}' if name else ''} em {namespace}."

    lines = []
    for ro in rollouts:
        st = ro.get("status", {})
        steps = ro.get("spec", {}).get("strategy", {}).get("canary", {}).get("steps", [])
        lines.append(
            f"Rollout {namespace}/{ro['metadata']['name']}: fase={st.get('phase', '?')}"
            + (f", mensagem={st['message']}" if st.get("message") else "")
            + f", passo={st.get('currentStepIndex', '?')}/{len(steps)}"
            + f", abortado={'sim' if st.get('abort') else 'não'}"
            + f", estável={st.get('stableRS', '?')}, atual={st.get('currentPodHash', '?')}"
        )
        if st.get("canary", {}).get("weights"):
            w = st["canary"]["weights"]
            lines.append(f"  pesos: canary={w.get('canary', {}).get('weight')}% estável={w.get('stable', {}).get('weight')}%")

    runs = kube.custom.list_namespaced_custom_object(
        "argoproj.io", "v1alpha1", namespace, "analysisruns"
    )["items"]
    runs.sort(key=lambda r: r["metadata"].get("creationTimestamp", ""), reverse=True)
    if runs:
        lines.append("\nAnalysisRuns mais recentes:")
    for run in runs[:3]:
        st = run.get("status", {})
        lines.append(f"- {run['metadata']['name']}: {st.get('phase', '?')} {st.get('message', '')}".rstrip())
        for metric in st.get("metricResults", []):
            last = (metric.get("measurements") or [{}])[-1]
            lines.append(
                f"    {metric.get('name')}: {metric.get('phase')}, "
                f"sucessos={metric.get('successful', 0)} falhas={metric.get('failed', 0)}, "
                f"último valor={last.get('value', '?')}"
            )
    return "\n".join(lines)
