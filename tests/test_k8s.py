from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from copilot.mcp_server import k8s

NOW = datetime.now(UTC)


def container(name="app", ready=True, restarts=0, waiting=None, last=None):
    return NS(
        name=name, ready=ready, restart_count=restarts,
        state=NS(waiting=NS(reason=waiting) if waiting else None),
        last_state=NS(terminated=NS(reason=last[0], exit_code=last[1])) if last else None,
    )


def pod(name, ns="platform-app-dev", phase="Running", containers=(), conditions=(), reason=None):
    return NS(
        metadata=NS(name=name, namespace=ns, creation_timestamp=NOW - timedelta(hours=2)),
        spec=NS(node_name="agent-0"),
        status=NS(phase=phase, reason=reason, container_statuses=list(containers), conditions=list(conditions)),
    )


class FakeCore:
    def __init__(self, pods=(), events=()):
        self.pods = list(pods)
        self.events = list(events)

    def list_pod_for_all_namespaces(self):
        return NS(items=self.pods)

    def list_namespaced_pod(self, namespace):
        return NS(items=[p for p in self.pods if p.metadata.namespace == namespace])

    def list_event_for_all_namespaces(self, field_selector):
        return NS(items=self.events)

    def list_namespaced_event(self, namespace, field_selector):
        return NS(items=[e for e in self.events if e.metadata.namespace == namespace])


class FakeCustom:
    def __init__(self, objects):
        self.objects = objects

    def list_namespaced_custom_object(self, group, version, namespace, plural):
        return {"items": self.objects.get(plural, [])}


def test_problem_pods_finds_each_failure_mode():
    pods = [
        pod("ok", containers=[container()]),
        pod("crash", containers=[container(waiting="CrashLoopBackOff", restarts=7, last=("OOMKilled", 137))]),
        pod("pull", containers=[container(waiting="ImagePullBackOff", ready=False)]),
        pod("pending", phase="Pending", conditions=[
            NS(type="PodScheduled", status="False", message="0/4 nodes available: Insufficient memory")]),
        pod("notready", containers=[container(ready=False)]),
    ]
    out = k8s.problem_pods(k8s.Kube(FakeCore(pods), None))
    assert "4 pod(s) com problema" in out
    assert "crash" in out and "CrashLoopBackOff" in out and "OOMKilled (exit 137)" in out
    assert "ImagePullBackOff" in out
    assert "Insufficient memory" in out
    assert "notready" in out and "não está Ready" in out
    assert "/ok " not in out


def test_namespace_allowlist():
    kube = k8s.Kube(FakeCore([pod("x", ns="kube-system", phase="Failed")]), None, ["platform-app-dev"])
    with pytest.raises(k8s.NamespaceNotAllowed):
        k8s.problem_pods(kube, "kube-system")
    # Sem namespace: lista tudo, mas esconde o que está fora da lista.
    assert "Nenhum pod com problema" in k8s.problem_pods(kube)


def test_warning_events_most_recent_first():
    def event(reason, minutes):
        return NS(
            metadata=NS(namespace="platform-app-dev", creation_timestamp=None),
            involved_object=NS(kind="Pod", name="app-1"),
            reason=reason, message=f"msg {reason}", count=2,
            last_timestamp=NOW - timedelta(minutes=minutes), event_time=None,
        )
    out = k8s.warning_events(k8s.Kube(FakeCore(events=[event("Old", 50), event("BackOff", 1)]), None))
    assert out.index("BackOff") < out.index("Old")
    assert "(x2)" in out


def test_argocd_apps_flags_unhealthy():
    apps = [
        {"metadata": {"name": "loki"}, "status": {"sync": {"status": "Synced", "revision": "abcdef123"},
                                                  "health": {"status": "Healthy"}}},
        {"metadata": {"name": "platform-app-dev"}, "status": {
            "sync": {"status": "Synced"}, "health": {"status": "Degraded", "message": "Rollout aborted"},
            "operationState": {"phase": "Failed", "message": "one or more objects failed"}}},
    ]
    out = k8s.argocd_apps(k8s.Kube(None, FakeCustom({"applications": apps})))
    assert "2 Applications, 1 fora de Synced/Healthy" in out
    assert "!! platform-app-dev" in out and "Rollout aborted" in out
    assert "revisão=abcdef1" in out


def test_rollout_status_shows_analysis_failure():
    rollout = {
        "metadata": {"name": "platform-app"},
        "spec": {"strategy": {"canary": {"steps": [{}, {}, {}, {}]}}},
        "status": {"phase": "Degraded", "message": "RolloutAborted: metric error-rate assessed Failed",
                   "currentStepIndex": 0, "abort": True, "stableRS": "6d9f", "currentPodHash": "7c4b"},
    }
    run = {"metadata": {"name": "platform-app-7c4b-1", "creationTimestamp": "2026-11-30T10:00:00Z"},
           "status": {"phase": "Failed", "message": "Metric \"error-rate\" assessed Failed",
                      "metricResults": [{"name": "error-rate", "phase": "Failed", "failed": 3, "successful": 0,
                                         "measurements": [{"value": "[0.29]"}]}]}}
    out = k8s.rollout_status(k8s.Kube(None, FakeCustom({"rollouts": [rollout], "analysisruns": [run]})),
                             "platform-app-dev")
    assert "fase=Degraded" in out and "abortado=sim" in out
    assert "error-rate: Failed" in out and "último valor=[0.29]" in out
