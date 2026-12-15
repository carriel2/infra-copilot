# Benchmark de diagnóstico

O copilot parece bom numa demo. Mas acerta quanto, e erra como? Este benchmark mede
isso com falhas reais num cluster real:

1. **Injeta** uma falha conhecida no ambiente dev (`platform-app-dev`).
2. **Espera** a falha aparecer (o pod morrer, o evento surgir, o rollout abortar).
3. **Abre um chamado** genérico para o modelo, igual para todo cenário: *"algo não está
   certo com o platform-app em dev"*. O modelo investiga com as ferramentas do copilot.
4. **Avalia**: outro modelo compara a conclusão com o gabarito do cenário.
5. **Desfaz**: religa o auto-sync do Argo CD, que devolve o estado do Git, e espera o
   ambiente voltar a `Synced/Healthy`.

```text
 cenário (YAML)          cluster k3s                        API da Anthropic
 ──────────────          ───────────                        ────────────────
 inject ──kubectl──▶ platform-app-dev quebra
                          │                      chamado ──▶ modelo
                          │◀── ferramentas MCP (só leitura) ──┘  │
                          │                                      ▼
 gabarito ───────────────────────────────────────────▶ avaliador ──▶ results.jsonl
 restore ──auto-sync──▶ Argo CD volta ao Git                           report.md
```

## Cenários

| Cenário | Dificuldade | O que é injetado |
|---|---|---|
| `controle` | armadilha | nada: a resposta certa é "não há problema" |
| `canary-5xx` | média | `FAILURE_RATE=0.3`: a análise do canary reprova e o rollout aborta |
| `oom-kill` | fácil | limite de memória de 20Mi: OOMKilled em loop |
| `imagem-nao-assinada` | média | tag sem assinatura: o Kyverno nega a criação do pod |
| `readiness-errada` | média | readinessProbe em `/prontinho`: pod roda, mas nunca fica Ready |
| `agendamento` | fácil | `nodeSelector` que nenhum nó atende: pod Pending |
| `crashloop-config` | média | o app sai na inicialização: "DATABASE_URL não definida" |
| `sem-trafego` | difícil | gerador de tráfego em 0 réplicas: o app está bem, mas as métricas somem |
| `networkpolicy` | difícil | NetworkPolicy fora do Git barra a entrada; não há ferramenta que liste NetworkPolicy |

Cada YAML tem os passos (`inject`, `revert`), a condição de "a falha já apareceu"
(`settle`) e o gabarito (`truth`: causa raiz, fatos-chave e correção aceita).

## Rodando

Pré-requisitos:

- o ApplicationSet do repositório GitOps precisa ter `ignoreApplicationDifferences` em
  `/spec/syncPolicy/automated` para a Application de dev. Sem isso, o harness para antes
  de injetar qualquer coisa.
- `kubectl` com o kubeconfig **da plataforma** (passado sempre com `--kubeconfig`; o
  contexto padrão da máquina nunca é usado).
- credencial da API: `ant auth login` ou `ANTHROPIC_API_KEY`.
- o token do servidor MCP em `COPILOT_MCP_TOKEN`.

```bash
pip install -e ".[bench]"

copilot-bench plan                                  # o que cada cenário faria; não toca em nada
copilot-bench smoke --mcp-url https://<host>/mcp    # um diagnóstico sem falha: testa a conexão

copilot-bench run --kubeconfig ~/.kube/platform-vhi.yaml --mcp-url https://<host>/mcp \
  --models claude-opus-5-5 claude-sonnet-5-5 --attempts 3

copilot-bench restore --kubeconfig ~/.kube/platform-vhi.yaml   # se algo for interrompido
```

A saída vai para `bench/results/<data>/` (fora do Git, porque tem nomes e hosts do cluster):
`results.jsonl`, uma transcrição por diagnóstico e o `report.md`.

Em cada falha injetada, todos os modelos e tentativas diagnosticam **ao mesmo tempo**: todos
olham o mesmo estado do cluster, e a comparação entre modelos fica justa.

## Proteções

- Passos de cenário são argumentos do kubectl, sem shell. Só `patch`, `scale`, `apply`,
  `delete`, `label` e `annotate` mudam algo; a espera só pode usar `get`.
- O namespace é sempre o do harness. Um passo com `-n`, `-A`, `--context` ou `--kubeconfig`
  é recusado ao carregar o cenário, e manifestos não podem fixar namespace.
- Antes de mudar qualquer coisa, o harness confere que a Application `argocd/platform-app-dev`
  existe e implanta em `platform-app-dev`. Em outro cluster, ele para sem alterar nada.
- O restore roda num `finally`: Ctrl+C ou erro no meio também religam o auto-sync.

## Limitações conhecidas

- As janelas de SLO são de 1h: erros de um cenário ainda aparecem nas métricas do seguinte.
  O `--cooldown` (5 min por padrão) e a limpeza dos eventos do namespace reduzem, mas não
  zeram esse ruído.
- O auto-sync desligado aparece no `argocd_applications`. Como ele fica desligado em todos os
  cenários, inclusive no controle, não diz qual é a falha.
- O avaliador é um modelo. Ele vê só o gabarito e a resposta final; as transcrições ficam
  salvas para conferir à mão qualquer nota que pareça estranha.
- Custos são estimativas a partir dos tokens informados pela API e da tabela de preços em
  `copilot/bench/agent.py`.
