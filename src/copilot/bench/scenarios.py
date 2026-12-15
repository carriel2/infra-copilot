"""Cenários de falha: o que injetar, quando a falha já apareceu e qual é o gabarito.

Cada cenário é um YAML em bench/scenarios. Os passos são argumentos do kubectl, sem
shell. O namespace não aparece nos passos: o harness acrescenta o namespace alvo em
todos, e a validação recusa passos que tentem escolher outro.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# Verbos que podem mudar o cluster (injetar ou desfazer) e os que só leem.
WRITE_VERBS = {"patch", "scale", "apply", "delete", "label", "annotate"}
READ_VERBS = {"get"}
# Opções que trocariam o alvo: o namespace é sempre o do harness.
FORBIDDEN_FLAGS = {"-n", "--namespace", "-A", "--all-namespaces", "--context", "--kubeconfig", "--cluster", "--server"}


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class Step:
    argv: tuple[str, ...]
    stdin: str | None = None


@dataclass(frozen=True)
class Wait:
    argv: tuple[str, ...]
    contains: str
    timeout_seconds: int = 300


@dataclass(frozen=True)
class Truth:
    root_cause: str
    key_facts: tuple[str, ...]
    accepted_fix: str


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    difficulty: str
    description: str
    truth: Truth
    inject: tuple[Step, ...] = ()
    revert: tuple[Step, ...] = ()
    min_seconds: int = 0
    until: Wait | None = None
    source: Path | None = field(default=None, compare=False)


def _check_argv(argv: Any, allowed_verbs: set[str], where: str) -> tuple[str, ...]:
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ScenarioError(f"{where}: o passo precisa ser uma lista de strings")
    verb = argv[0]
    if verb not in allowed_verbs:
        raise ScenarioError(f"{where}: verbo {verb!r} não permitido (permitidos: {sorted(allowed_verbs)})")
    for arg in argv:
        flag = arg.split("=", 1)[0]
        if flag in FORBIDDEN_FLAGS:
            raise ScenarioError(f"{where}: {flag} não é permitido; o namespace e o cluster vêm do harness")
    return tuple(argv)


def _step(raw: Any, where: str) -> Step:
    if isinstance(raw, dict):
        stdin = raw.get("stdin")
        if stdin is not None and not isinstance(stdin, str):
            raise ScenarioError(f"{where}: stdin precisa ser texto")
        if stdin is not None and "namespace:" in stdin:
            raise ScenarioError(f"{where}: o manifesto não pode fixar namespace")
        return Step(_check_argv(raw.get("argv"), WRITE_VERBS, where), stdin)
    return Step(_check_argv(raw, WRITE_VERBS, where))


def parse(data: dict[str, Any], source: Path | None = None) -> Scenario:
    where = str(source or data.get("id", "cenário"))
    try:
        truth = data["truth"]
        settle = data.get("settle") or {}
        until_raw = settle.get("until")
        until = None
        if until_raw:
            until = Wait(
                argv=_check_argv(until_raw.get("argv"), READ_VERBS, f"{where} settle.until"),
                contains=str(until_raw["contains"]),
                timeout_seconds=int(until_raw.get("timeout_seconds", 300)),
            )
        key_facts = truth["key_facts"]
        if not isinstance(key_facts, list) or not key_facts:
            raise ScenarioError(f"{where}: truth.key_facts precisa ter ao menos um item")
        return Scenario(
            id=str(data["id"]),
            title=str(data["title"]),
            difficulty=str(data.get("difficulty", "media")),
            description=" ".join(str(data.get("description", "")).split()),
            truth=Truth(
                root_cause=" ".join(str(truth["root_cause"]).split()),
                key_facts=tuple(str(f) for f in key_facts),
                accepted_fix=" ".join(str(truth["accepted_fix"]).split()),
            ),
            inject=tuple(_step(s, f"{where} inject[{i}]") for i, s in enumerate(data.get("inject") or [])),
            revert=tuple(_step(s, f"{where} revert[{i}]") for i, s in enumerate(data.get("revert") or [])),
            min_seconds=int(settle.get("min_seconds", 0)),
            until=until,
            source=source,
        )
    except KeyError as exc:
        raise ScenarioError(f"{where}: campo obrigatório ausente: {exc}") from exc


def load_dir(directory: Path, only: list[str] | None = None) -> list[Scenario]:
    scenarios = [parse(yaml.safe_load(p.read_text(encoding="utf-8")), p) for p in sorted(directory.glob("*.yaml"))]
    ids = [s.id for s in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ScenarioError(f"ids repetidos: {sorted(duplicates)}")
    if only:
        unknown = set(only) - set(ids)
        if unknown:
            raise ScenarioError(f"cenários inexistentes: {sorted(unknown)} (existem: {ids})")
        scenarios = [s for s in scenarios if s.id in only]
    return scenarios
