"""Divide Markdown em trechos por seção, guardando o caminho de títulos para citar a fonte.

Runbooks e postmortems já são organizados por título ("## Causa", "## O que mudou"),
então cortar nos títulos mantém cada trecho com um assunto só. Seções grandes são
quebradas por parágrafo, com um pouco de sobreposição para não perder contexto.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^(```|~~~)")


@dataclass(frozen=True)
class Chunk:
    source: str      # caminho do arquivo, ex.: docs/postmortems/2026-11-10-server-sem-memoria.md
    heading: str     # caminho de títulos, ex.: "Server travado > Causa"
    content: str
    position: int    # ordem dentro do documento

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(f"{self.source}\0{self.heading}\0{self.content}".encode()).hexdigest()

    def embedding_text(self) -> str:
        # O título entra no texto que vira vetor: "Causa" sozinho não diz nada,
        # "Server sem memória > Causa" diz.
        return f"{self.heading}\n\n{self.content}"


def _sections(markdown: str) -> list[tuple[list[str], str]]:
    """Lista de (caminho de títulos, corpo). Ignora '#' dentro de blocos de código."""
    path: list[tuple[int, str]] = []
    sections: list[tuple[list[str], str]] = []
    body: list[str] = []
    in_code = False

    def flush() -> None:
        text = "\n".join(body).strip()
        if text:
            sections.append(([t for _, t in path], text))
        body.clear()

    for line in markdown.splitlines():
        if _FENCE.match(line.strip()):
            in_code = not in_code
        match = None if in_code else _HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            path = [(lvl, t) for lvl, t in path if lvl < level] + [(level, match.group(2).strip())]
        else:
            body.append(line)
    flush()
    return sections


def _split_long(text: str, max_chars: int, overlap: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    paragraphs: list[str] = []
    step = max_chars - overlap
    for para in (p for p in re.split(r"\n\s*\n", text) if p.strip()):
        # Parágrafo maior que o limite (tabela, log colado): corte duro com sobreposição.
        while len(para) > max_chars:
            paragraphs.append(para[:max_chars])
            para = para[step:]
        paragraphs.append(para)

    parts: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) > max_chars and current:
            parts.append(current)
            # Repete o fim do trecho anterior no começo do próximo, se couber no limite.
            tail = current[-overlap:] if overlap else ""
            fits = bool(tail) and len(tail) + 2 + len(para) <= max_chars
            current = f"{tail}\n\n{para}" if fits else para
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def chunk_markdown(source: str, markdown: str, max_chars: int = 1500, overlap: int = 200) -> list[Chunk]:
    chunks: list[Chunk] = []
    title = source.rsplit("/", 1)[-1].removesuffix(".md")
    for path, body in _sections(markdown):
        heading = " > ".join(path) if path else title
        for part in _split_long(body, max_chars, overlap):
            chunks.append(Chunk(source=source, heading=heading, content=part, position=len(chunks)))
    return chunks
