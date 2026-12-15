import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from copilot.bench import report
from copilot.bench.agent import Usage, summarize
from copilot.bench.cluster import Kubectl, Lab, LabError
from copilot.bench.judge import Verdict, score
from copilot.bench.scenarios import ScenarioError, load_dir, parse

SCENARIOS_DIR = Path(__file__).resolve().parents[1] / "bench" / "scenarios"


def minimal(**over):
    data = {
        "id": "x",
        "title": "X",
        "truth": {"root_cause": "causa", "key_facts": ["fato"], "accepted_fix": "corrigir"},
        "inject": [["patch", "rollout", "platform-app", "-p", "{}"]],
    }
    data.update(over)
    return data


# ------------------------------------------------------------------ cenários


def test_all_shipped_scenarios_are_valid():
    scenarios = load_dir(SCENARIOS_DIR)
    assert len(scenarios) >= 9
    assert scenarios[0].id == "controle" and scenarios[0].inject == ()


@pytest.mark.parametrize("flag", ["-n", "--namespace=prod", "-A", "--kubeconfig", "--context=x"])
def test_steps_cannot_pick_their_own_target(flag):
    with pytest.raises(ScenarioError, match="não é permitido"):
        parse(minimal(inject=[["patch", "rollout", "platform-app", flag, "platform-app-prod"]]))


def test_only_known_verbs_are_allowed():
    with pytest.raises(ScenarioError, match="verbo"):
        parse(minimal(inject=[["exec", "pod", "--", "rm", "-rf", "/"]]))
    with pytest.raises(ScenarioError, match="verbo"):
        parse(minimal(settle={"until": {"argv": ["delete", "pods", "--all"], "contains": "x"}}))


def test_manifest_cannot_pin_a_namespace():
    with pytest.raises(ScenarioError, match="namespace"):
        parse(minimal(inject=[{"argv": ["apply", "-f", "-"], "stdin": "metadata:\n  namespace: platform-app-prod\n"}]))


def test_missing_truth_is_reported():
    data = minimal()
    del data["truth"]
    with pytest.raises(ScenarioError, match="truth"):
        parse(data)


def test_unknown_scenario_filter_fails():
    with pytest.raises(ScenarioError, match="inexistentes"):
        load_dir(SCENARIOS_DIR, ["nao-existe"])


# ------------------------------------------------------------------ cluster


class FakeKubectl:
    """Simula o kubectl: guarda as chamadas e responde pela tabela."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, argv, input=None, **_):
        self.calls.append(argv)
        for key, value in self.answers.items():
            if key in " ".join(argv):
                out = value(argv) if callable(value) else value
                return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def make_lab(answers):
    fake = FakeKubectl(answers)
    clock = iter(range(0, 100_000, 10))
    lab = Lab(Kubectl("lab.kubeconfig", runner=fake), sleep=lambda s: None, clock=lambda: next(clock))
    return lab, fake


def test_every_call_carries_the_explicit_kubeconfig():
    lab, fake = make_lab({"destination": "platform-app-dev"})
    lab.verify_target()
    assert fake.calls[0][:3] == ["kubectl", "--kubeconfig", "lab.kubeconfig"]


def test_wrong_cluster_is_refused_before_any_change():
    lab, fake = make_lab({"destination": ""})
    with pytest.raises(LabError, match="Nada foi alterado"):
        lab.verify_target()
    assert all("patch" not in c for c in fake.calls)


def test_inject_disables_autosync_applies_in_the_dev_namespace_and_waits():
    state = {"automated": {"prune": True, "selfHeal": True}}

    def app_json(_):
        policy = {"automated": state["automated"]} if state["automated"] else {}
        return json.dumps({"spec": {"syncPolicy": policy}})

    def patch_app(argv):
        state["automated"] = None
        return ""

    lab, fake = make_lab({
        "application platform-app-dev -o json": app_json,
        "patch application": patch_app,
        "containerStatuses": "OOMKilled",
    })
    scenario = next(s for s in load_dir(SCENARIOS_DIR) if s.id == "oom-kill")
    saved = []
    assert lab.inject(scenario, saved) is True
    assert saved == [{"prune": True, "selfHeal": True}]
    rollout_patch = next(c for c in fake.calls if "rollout" in c and "patch" in c)
    assert rollout_patch[3:5] == ["-n", "platform-app-dev"]
    assert any("delete" in c and "events" in c for c in fake.calls)


def test_inject_refuses_when_appset_puts_autosync_back():
    lab, _ = make_lab({"application platform-app-dev -o json": json.dumps(
        {"spec": {"syncPolicy": {"automated": {"prune": True}}}})})
    scenario = next(s for s in load_dir(SCENARIOS_DIR) if s.id == "oom-kill")
    with pytest.raises(LabError, match="ignoreApplicationDifferences"):
        lab.inject(scenario, [])


def test_restore_reenables_the_saved_policy_and_waits_for_healthy():
    statuses = iter(["OutOfSync/Degraded", "Synced/Progressing", "Synced/Healthy"])
    lab, fake = make_lab({
        "jsonpath={.status.sync.status}": lambda _: next(statuses),
        "jsonpath={.items[*].status.phase}": "Healthy",
    })
    scenario = next(s for s in load_dir(SCENARIOS_DIR) if s.id == "networkpolicy")
    lab.restore(scenario, {"prune": True, "selfHeal": True})
    flat = [" ".join(c) for c in fake.calls]
    assert any("delete networkpolicy default-deny-ingress" in c for c in flat)
    merge = next(c for c in fake.calls if "merge" in c)
    assert json.loads(merge[-1]) == {"spec": {"syncPolicy": {"automated": {"prune": True, "selfHeal": True}}}}


def test_restore_gives_up_loudly_when_env_does_not_heal():
    lab, _ = make_lab({"jsonpath={.status.sync.status}": "OutOfSync/Degraded"})
    with pytest.raises(LabError, match="não voltou ao normal"):
        lab.restore(None, None, timeout_seconds=60)


# ------------------------------------------------------------------ agente e relatório


def block(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


def response(content, stop="end_turn", iterations=None, **usage):
    base = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0, "iterations": iterations}
    base.update(usage)
    return SimpleNamespace(content=content, stop_reason=stop, usage=SimpleNamespace(**base))


def test_summarize_keeps_only_the_text_after_the_last_tool_and_sums_usage():
    first = response([
        block("text", text="Vou olhar o cluster."),
        block("mcp_tool_use", id="t1", name="list_problem_pods", input={"namespace": "platform-app-dev"}),
        block("mcp_tool_result", tool_use_id="t1", is_error=False, content=[block("text", text="OOMKilled")]),
    ], stop="pause_turn", input_tokens=1000, output_tokens=100)
    second = response([
        block("mcp_tool_use", id="t2", name="get_warning_events", input={}),
        block("mcp_tool_result", tool_use_id="t2", is_error=True, content="erro"),
        block("text", text="## Causa raiz\nLimite de memória baixo."),
    ], input_tokens=2000, output_tokens=300, iterations=[SimpleNamespace(type="fallback_message")])
    diag = summarize([first, second], "claude-opus-5-5")
    assert [c.name for c in diag.tool_calls] == ["list_problem_pods", "get_warning_events"]
    assert diag.tool_calls[0].result_preview == "OOMKilled" and diag.tool_calls[1].is_error
    assert diag.answer == "## Causa raiz\nLimite de memória baixo."
    assert diag.usage.input_tokens == 3000 and diag.served_by_fallback


def test_cost_is_estimated_only_for_known_models():
    usage = Usage(input_tokens=1_000_000, output_tokens=100_000)
    assert usage.cost_usd("claude-opus-5-5") == pytest.approx(6.0)
    assert usage.cost_usd("modelo-desconhecido") is None


def test_score_maps_partial_to_half():
    v = Verdict(causa_raiz="parcial", fatos_cobertos=[0], correcao="ausente", correcao_via_gitops=False,
                afirmacoes_falsas=[], justificativa="")
    assert score(v) == 0.5


def test_report_summarizes_by_model_and_lists_misses(tmp_path):
    def rec(scenario, model, s, verdict):
        return {"scenario": scenario, "difficulty": "media", "model": model, "attempt": 1, "score": s,
                "n_tools": 6, "seconds": 90.0, "cost_usd": 0.5, "fault_visible": True, "answer": "x",
                "tool_calls": [], "verdict": {"causa_raiz": verdict, "justificativa": "porque sim"}}

    records = [rec("oom-kill", "claude-opus-5-5", 1.0, "correta"),
               rec("networkpolicy", "claude-opus-5-5", 0.0, "errada")]
    md = report.render(records)
    assert "| claude-opus-5-5 | 50% | 1/2 |" in md
    assert "**networkpolicy**" in md and "porque sim" in md
    (tmp_path / "results.jsonl").write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    assert len(report.load(tmp_path / "results.jsonl")) == 2
