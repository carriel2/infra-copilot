# infra-copilot

Um agente de IA que **diagnostica** uma plataforma Kubernetes, sem poder mudar nada nela.

Um servidor **MCP** dá ao modelo ferramentas **só de leitura** sobre o cluster, as métricas, os logs
e a nuvem OpenStack por baixo. Um **RAG** sobre os runbooks, postmortems e ADRs da plataforma diz
como aquele problema já foi resolvido antes. O modelo junta as duas coisas e devolve evidências,
a causa provável e a correção, **como uma mudança no Git** para um humano revisar.

Ele roda sobre a [gitops-platform](https://github.com/carriel2/gitops-platform): k3s HA em OpenStack,
Argo CD, Argo Rollouts, Prometheus e Loki.

![Python](https://img.shields.io/badge/Python%203.12-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-servidor-000000)
![pgvector](https://img.shields.io/badge/Postgres%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-326CE5?logo=kubernetes&logoColor=white)
![OpenStack](https://img.shields.io/badge/OpenStack-ED1944?logo=openstack&logoColor=white)

## Arquitetura

```mermaid
flowchart LR
  user([Engenheiro]) -->|pergunta| client[Claude Code / Desktop<br/>cliente MCP]
  client -->|HTTPS + Bearer| ing

  subgraph iaas["IaaS OpenStack"]
    subgraph k3s["Cluster k3s (gitops-platform)"]
      ing[Ingress Traefik<br/>TLS cert-manager] --> mcp[infra-copilot<br/>servidor MCP]
      mcp -->|get/list<br/>ClusterRole só leitura| api[API do Kubernetes<br/>pods, eventos, Argo CD, Rollouts]
      mcp --> prom[Prometheus<br/>Alertmanager]
      mcp --> loki[Loki]
    end
    mcp -.->|credencial reader| os[APIs OpenStack<br/>quota, VMs, Heat]
  end

  subgraph paas["PaaS (containers)"]
    rag[API do RAG<br/>FastAPI + embeddings locais] --> pg[(Postgres<br/>pgvector + full-text)]
  end

  mcp -->|HTTPS + token de leitura| rag
  ci[CI do repositório GitOps] -->|merge na main:<br/>reingestão incremental| rag
```

**Por que o RAG fica fora do cluster:** se o cluster cair, o runbook de como recuperá-lo continua
acessível. E a IaaS e o PaaS aparecem cada um no papel em que são melhores: VMs e rede sob controle
total para o Kubernetes, containers gerenciados para um serviço pequeno com banco.

## Ferramentas

Todas marcadas como `readOnlyHint` no protocolo e limitadas por RBAC no cluster.

| Ferramenta | O que responde |
|---|---|
| `cluster_overview` | Nós (Ready, pressão de memória/disco), pods por fase |
| `list_problem_pods` | CrashLoopBackOff, ImagePull, Pending sem nó, OOMKilled, muitos restarts |
| `get_warning_events` | Eventos Warning mais recentes, por namespace ou objeto |
| `get_pod_logs` | Log do pod, inclusive da execução anterior ao restart |
| `argocd_applications` | Sync/health de cada Application e a última operação com falha |
| `rollout_status` | Canary: passo, pesos, se abortou e o resultado de cada métrica da análise |
| `prometheus_query` / `prometheus_trend` | PromQL instantânea ou resumo do período (mín/máx/primeiro/último) |
| `slo_status` | Erros e lentidão do platform-app na última hora e consumo do orçamento de erro |
| `active_alerts` | Alertas disparados no Alertmanager |
| `search_logs` | LogQL no Loki, para pods que já morreram |
| `openstack_overview` | Quota (instâncias, vCPU, RAM, rede), VMs fora de ACTIVE, stacks do Heat com falha |
| `search_runbooks` | Busca híbrida nos runbooks/postmortems/ADRs, com a fonte para citar |

Também há um prompt MCP, `diagnose`, que conduz a investigação e exige a resposta no formato
evidências → causa → correção via GitOps → como confirmar.

## Segurança

Dar a um LLM acesso ao cluster é o tipo de coisa que precisa de limites explícitos:

| Risco | Controle |
|---|---|
| Modelo (ou alguém o induzindo) muda o cluster | Nenhuma ferramenta escreve. ClusterRole só com `get`/`list`, sem `pods/exec` ([rbac.yaml](deploy/k8s/rbac.yaml)) |
| Ler credenciais | Sem acesso a `secrets` e `configmaps`; logs e eventos passam por mascaramento de tokens, senhas, JWT, chaves privadas e senha em URL ([safety.py](src/copilot/safety.py)) |
| **Prompt injection** por log | Todo dado do cluster volta dentro de um envelope "DADOS NÃO CONFIÁVEIS"; o conteúdo não consegue fechar o envelope (teste em [test_safety.py](tests/test_safety.py)) |
| Ler namespaces sensíveis | `ALLOWED_NAMESPACES` restringe o que as ferramentas mostram, além do RBAC |
| Acesso ao endpoint | TLS no ingress, `Authorization: Bearer` com comparação em tempo constante, proteção contra DNS rebinding (`MCP_ALLOWED_HOSTS`), NetworkPolicy só com o Traefik na entrada |
| Contexto estourado / custo | Saídas com teto de tamanho e aviso de corte; PromQL limitada a 40 séries; janelas de no máximo 7 dias |
| Ingestão maliciosa no RAG | Token de leitura (MCP) e de escrita (CI) separados |
| Texto dos runbooks saindo da empresa | Embeddings calculados localmente, em CPU, com modelo dentro da imagem |
| Pod comprometido | Usuário não root, filesystem só leitura, sem capabilities, Pod Security `restricted` |

## RAG: como a busca funciona

1. **Ingestão:** os Markdown são cortados nos títulos ("Postmortem > Causa"), porque runbooks já são
   organizados assim. Cada trecho carrega o caminho de títulos, que entra no embedding e na citação.
   A reingestão é **incremental**: só trechos com hash novo são reprocessados; os que sumiram são apagados.
2. **Busca híbrida** no mesmo Postgres: vetorial (pgvector, HNSW, distância de cosseno) e full-text
   com dicionário português. A semântica acha "o nó travou sem RAM" quando a pergunta é "server sem
   memória"; a palavra-chave acerta nomes exatos como `CrashLoopBackOff` ou `seal-grafana-admin.sh`.
3. **Fusão** por Reciprocal Rank Fusion, que usa só a posição em cada ranking (nada de calibrar notas).

Modelo de embedding: `paraphrase-multilingual-MiniLM-L12-v2` (384 dimensões, ONNX em CPU), porque os
documentos são em português.

**Avaliação nos documentos reais da gitops-platform** (11 arquivos, 76 trechos), com perguntas
escritas sem copiar o texto dos documentos:

| Pergunta | 1º resultado |
|---|---|
| "o nó do control plane parou de responder e o kubectl dá timeout" | postmortem *server sem memória > O que aconteceu* |
| "como recriar o cluster do zero" | runbook *recriação total* |
| "por que a versão nova voltou sozinha para a anterior" | ADR 0007 *canary com rollback automático* |
| "imagem não assinada foi bloqueada" | ADR 0005 *supply chain com assinatura keyless* |
| "o certificado TLS não foi emitido" | ADR 0008 *TLS com cert-manager* |

5 de 5 com o documento certo em 1º lugar.

## Rodando

### Local, com o Claude Code (stdio)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[embed,openstack,dev]"
cp .env.example .env   # preencha

# RAG local (Postgres + API)
docker compose -f deploy/compose.yaml --env-file .env up -d --build
RAG_ADMIN_TOKEN=... copilot-ingest --root ../gitops-platform --full-sync

# Acesso ao Prometheus/Loki do cluster
kubectl -n monitoring port-forward svc/kps-prometheus 9090 &
kubectl -n monitoring port-forward svc/kps-alertmanager 9093 &
kubectl -n monitoring port-forward svc/loki 3100 &

# Registrar no Claude Code (usa o kubeconfig atual)
claude mcp add infra-copilot -- copilot-mcp
```

### No cluster (GitOps)

1. A API do RAG sobe no PaaS com [deploy/vap/manifest.jps](deploy/vap/manifest.jps) (Postgres com pgvector
   + API). Os tokens aparecem no fim da instalação.
2. Gere o SealedSecret com o `MCP_TOKEN`, `RAG_URL` e `RAG_TOKEN` (ver
   [sealedsecret.example.yaml](deploy/k8s/sealedsecret.example.yaml)).
3. Copie [deploy/argocd/infra-copilot.yaml](deploy/argocd/infra-copilot.yaml) para `clusters/lab/` do
   repositório GitOps. O Argo CD aplica o resto.
4. Conecte o cliente:

```bash
claude mcp add --transport http infra-copilot https://copilot.<ip-do-lb>.nip.io/mcp \
  --header "Authorization: Bearer $MCP_TOKEN"
```

### Testes

```bash
pytest -q        # 31 testes; os de Postgres rodam no CI com pgvector de verdade
ruff check .
```

## Benchmark de diagnóstico

Quanto o copilot acerta? O [bench/](bench/README.md) injeta falhas conhecidas no ambiente dev
(OOM, canary com 5xx, imagem barrada pelo Kyverno, NetworkPolicy...), pede o diagnóstico
ao modelo com as ferramentas do copilot e compara com o gabarito.

## Decisões

- [0001: ferramentas só de leitura, correção via Git](docs/adr/0001-somente-leitura.md)
- [0002: RAG híbrido num Postgres só, fora do cluster](docs/adr/0002-rag-hibrido-fora-do-cluster.md)

## Roteiro

- [x] Servidor MCP com ferramentas de cluster, métricas, logs e OpenStack
- [x] RAG híbrido com ingestão incremental
- [x] Proteções: RBAC, mascaramento, envelope contra prompt injection, token, NetworkPolicy
- [ ] Deploy no cluster e no PaaS, com o resultado real aqui
- [ ] Demo gravada: canary com defeito → diagnóstico → PR de correção ([roteiro](docs/demo.md))
- [x] Benchmark de diagnóstico com falhas injetadas ([bench/](bench/README.md))
- [ ] Ingestão automática no CI do repositório GitOps
- [ ] OAuth no lugar do token estático (vários usuários)
