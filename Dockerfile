# Uma imagem, dois processos: o servidor MCP (copilot-mcp) e a API do RAG (copilot-rag).
FROM python:3.12-slim-bookworm AS build
WORKDIR /src
RUN pip install --no-cache-dir --upgrade pip
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --prefix=/install ".[embed,openstack]"

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FASTEMBED_CACHE_PATH=/models \
    HF_HUB_OFFLINE=0
COPY --from=build /install /usr/local

# O modelo de embedding vai dentro da imagem: o pod sobe sem baixar nada da internet
# e a versão do modelo fica presa à versão da imagem.
ARG EMBED_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('${EMBED_MODEL}')" \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin copilot \
 && chown -R 10001 /models
ENV HF_HUB_OFFLINE=1

USER 10001
EXPOSE 8000 8080
CMD ["copilot-mcp"]
