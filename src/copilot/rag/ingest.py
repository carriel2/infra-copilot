"""Envia os Markdown de um repositório para a API do RAG.

Uso típico (no CI do repositório GitOps, a cada merge na main):

    RAG_ADMIN_TOKEN=... copilot-ingest --url https://rag.exemplo.com \\
        --root ../gitops-platform --include "docs/**/*.md" --include README.md --full-sync

A reingestão é incremental: trechos que não mudaram não são reprocessados.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx

DEFAULT_INCLUDES = ["docs/**/*.md", "README.md"]


def collect(root: Path, includes: list[str], prefix: str = "") -> list[dict[str, str]]:
    seen: dict[str, dict[str, str]] = {}
    for pattern in includes:
        for path in sorted(root.glob(pattern)):
            if path.is_file():
                rel = path.relative_to(root).as_posix()
                source = f"{prefix}/{rel}" if prefix else rel
                seen[source] = {"source": source, "content": path.read_text(encoding="utf-8")}
    return list(seen.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=os.environ.get("RAG_URL", "http://localhost:8080"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--include", action="append", help=f"glob relativo ao root (padrão: {DEFAULT_INCLUDES})")
    parser.add_argument("--prefix", default="", help="prefixo das fontes, ex.: nome do repositório")
    parser.add_argument("--full-sync", action="store_true", help="remove do índice o que não está mais no repo")
    args = parser.parse_args(argv)

    token = os.environ.get("RAG_ADMIN_TOKEN")
    if not token:
        print("defina RAG_ADMIN_TOKEN", file=sys.stderr)
        return 2

    docs = collect(args.root, args.include or DEFAULT_INCLUDES, args.prefix)
    if not docs:
        print("nenhum arquivo encontrado; confira --root e --include", file=sys.stderr)
        return 1
    print(f"enviando {len(docs)} documento(s)...")
    resp = httpx.post(
        f"{args.url.rstrip('/')}/ingest",
        json={"documents": docs, "full_sync": args.full_sync},
        headers={"Authorization": f"Bearer {token}"},
        timeout=300,
    )
    if resp.status_code >= 400:
        print(f"falhou: HTTP {resp.status_code}: {resp.text}", file=sys.stderr)
        return 1
    r = resp.json()
    print(f"inseridos={r['inserted']} removidos={r['deleted']} iguais={r['unchanged']} "
          f"fontes removidas={r['removed_sources']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
