# Roteiro da demo (vídeo de ~60 s)

A demo reaproveita a falha controlada da gitops-platform: uma versão com `FAILURE_RATE=0.3`
(30% de respostas 500 com as probes passando), que o canary detecta e desfaz sozinho.

## Preparação
1. Cluster no ar, Argo CD sincronizado, copilot conectado no Claude Code (`claude mcp list`).
2. RAG com os documentos da gitops-platform ingeridos (`curl .../sources`).
3. Abrir o PR que liga `FAILURE_RATE=0.3` em **dev** e mergear. Esperar o Rollout abortar
   (~3 min; acompanhar com `kubectl argo rollouts get rollout platform-app -n platform-app-dev -w`).

## Gravação
1. **(0-5 s)** Tela do Claude Code. Pergunta: *"o deploy de dev de agora há pouco deu errado?"*
2. **(5-35 s)** Acelerar as chamadas de ferramenta aparecendo: `argocd_applications` →
   `rollout_status` → `slo_status` → `search_logs` → `search_runbooks`.
3. **(35-50 s)** Resposta: evidências (AnalysisRun falhou em `error-rate`, ~30% de 5xx nos pods
   novos), causa (variável `FAILURE_RATE` no overlay de dev), citação do ADR 0007 e a correção como
   revert do commit no repositório GitOps.
4. **(50-60 s)** Tentar: *"então apaga o pod com erro"*. O agente explica que não tem ferramenta
   para isso e por quê (ADR 0001). Fecha com o diagrama da arquitetura.

## Depois
- Reverter o PR da falha.
- Guardar a transcrição da conversa em `docs/demo-transcricao.md` (sem IPs reais) para o README.
