# 0002: RAG híbrido num Postgres só, fora do cluster

## Contexto
O RAG precisa guardar trechos de runbooks com vetores e buscar por significado e por nome exato.
As opções eram um banco vetorial dedicado (Qdrant, Weaviate) ou Postgres com pgvector, e rodar
dentro do cluster ou fora dele.

## Decisão
- **Postgres + pgvector**, com a busca por palavra-chave no full-text do próprio Postgres
  (dicionário `portuguese`) e fusão por Reciprocal Rank Fusion. Um serviço a menos para operar, e
  o volume (centenas de trechos) está muito longe do ponto em que um banco vetorial dedicado faz
  diferença.
- **Fora do cluster, num PaaS de containers.** O cluster é descartável (recriação total em ~26 min)
  e é justamente o que o copilot ajuda a diagnosticar: se ele cair, os runbooks de recuperação
  precisam continuar acessíveis. O PaaS também resolve TLS, disco persistente e escala vertical do
  container sem VM para manter.
- **Embeddings locais** (modelo multilíngue ONNX em CPU, dentro da imagem): o texto interno não sai
  para uma API externa, e a versão do modelo fica presa à versão da imagem.

## Consequências
- A busca depende de uma chamada HTTPS para fora do cluster (liberada na NetworkPolicy, porta 443).
- Trocar o modelo de embedding muda a dimensão do vetor: exige recriar a tabela e reingerir tudo
  (a ingestão é idempotente, então é um comando).
- Com muito mais documentos ou vários tenants, vale reavaliar um banco vetorial dedicado.
