# 0001: Ferramentas só de leitura, correção via Git

## Contexto
Um agente com acesso ao cluster poderia, em tese, também corrigir: reiniciar um pod, escalar um
Deployment, abortar um Rollout. Isso encurta o caminho, mas:

- o modelo pode errar o diagnóstico, e uma ação errada em produção custa mais que a demora;
- o conteúdo que o modelo lê (logs, eventos, mensagens de erro) pode ser escrito por terceiros, e
  um texto bem montado pode tentar induzir uma ação (prompt injection);
- na gitops-platform ninguém roda `kubectl` para mudar estado: o Git é a fonte da verdade, e uma
  mudança direta seria desfeita pelo `selfHeal` do Argo CD de qualquer jeito.

## Decisão
O servidor MCP só tem ferramentas de leitura, e o RBAC garante isso no cluster (ClusterRole com
`get`/`list`, sem `secrets`, `configmaps` nem `pods/exec`). A saída do diagnóstico é uma **proposta
de mudança no repositório GitOps**, que passa pelo mesmo fluxo de PR, revisão e CI de qualquer outra.

## Consequências
- O pior caso de um diagnóstico errado (ou de uma injeção bem-sucedida) é uma resposta errada, não
  um incidente.
- A correção é mais lenta que um `kubectl` direto, mas fica registrada, revisada e reversível.
- Se um dia houver ações (ex.: abrir o PR sozinho), elas entram como ferramentas separadas, com
  confirmação humana, e nunca com credencial de escrita no cluster.
