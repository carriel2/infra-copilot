"""Fusão dos rankings da busca vetorial e da busca por palavra-chave (Reciprocal Rank Fusion).

Por que híbrida: a busca semântica acha "nó travou por falta de RAM" quando a pergunta
é "server sem memória", mas erra nomes exatos ("CrashLoopBackOff", "kps-prometheus",
"Heat port not found"). A busca por palavra-chave acerta esses nomes. O RRF combina as
duas usando só a posição de cada resultado, sem precisar calibrar as notas das duas.
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence

RRF_K = 60  # valor do artigo original (Cormack et al., 2009); suaviza o peso do 1º lugar


def reciprocal_rank_fusion(rankings: Sequence[Sequence[Hashable]], k: int = RRF_K) -> list[tuple[Hashable, float]]:
    scores: dict[Hashable, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], str(kv[0])))
