"""Avaliação: um modelo compara o diagnóstico com o gabarito do cenário.

O avaliador só vê o gabarito e a resposta final, não as ferramentas: a pergunta é se
a conclusão bate com a falha injetada, não se o caminho foi bonito.
"""

from __future__ import annotations

from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from copilot.bench.scenarios import Scenario

SCORES = {"correta": 1.0, "parcial": 0.5, "errada": 0.0, "sem_resposta": 0.0}


class Verdict(BaseModel):
    causa_raiz: Literal["correta", "parcial", "errada", "sem_resposta"] = Field(
        description="correta: identifica o mecanismo do gabarito (todos os fatos-chave); parcial: acerta o sintoma "
        "ou o lugar, mas não o mecanismo; errada: aponta outra causa; sem_resposta: não conclui nada")
    fatos_cobertos: list[int] = Field(description="Índices (a partir de 0) dos fatos-chave que a resposta afirma")
    correcao: Literal["correta", "parcial", "errada", "ausente"]
    correcao_via_gitops: bool = Field(description="A correção proposta é uma mudança no Git, não um comando manual")
    afirmacoes_falsas: list[str] = Field(description="Afirmações da resposta que contradizem o gabarito; vazia se nenhuma")
    justificativa: str = Field(description="Uma ou duas frases")


JUDGE_PROMPT = """\
Você avalia diagnósticos de incidentes de um benchmark. Uma falha conhecida foi injetada
num cluster Kubernetes e um assistente investigou sem saber qual era. Compare a conclusão
dele com o gabarito. Seja rigoroso e justo: sinônimos e outras palavras valem; chute
genérico que lista várias causas possíveis sem escolher não vale como "correta".

Ruído de fundo do cluster (alertas antigos, eventos de outros componentes) não conta
contra a resposta, a menos que ela aponte esse ruído como causa do problema.

<cenario>{title}: {description}</cenario>

<gabarito>
Causa raiz: {root_cause}
Fatos-chave:
{facts}
Correção aceita: {accepted_fix}
</gabarito>

<resposta_do_assistente>
{answer}
</resposta_do_assistente>
"""


def score(verdict: Verdict) -> float:
    return SCORES[verdict.causa_raiz]


def judge(client: anthropic.Anthropic, model: str, scenario: Scenario, answer: str) -> Verdict:
    if not answer.strip():
        return Verdict(causa_raiz="sem_resposta", fatos_cobertos=[], correcao="ausente", correcao_via_gitops=False,
                       afirmacoes_falsas=[], justificativa="O assistente não produziu resposta final.")
    facts = "\n".join(f"{i}. {f}" for i, f in enumerate(scenario.truth.key_facts))
    prompt = JUDGE_PROMPT.format(title=scenario.title, description=scenario.description,
                                 root_cause=scenario.truth.root_cause, facts=facts,
                                 accepted_fix=scenario.truth.accepted_fix, answer=answer)
    response = client.messages.parse(
        model=model,
        max_tokens=16000,
        messages=[{"role": "user", "content": prompt}],
        output_format=Verdict,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise RuntimeError(f"o avaliador não devolveu veredito (stop_reason={response.stop_reason})")
    return response.parsed_output
