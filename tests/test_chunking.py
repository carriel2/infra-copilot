from copilot.rag.chunking import chunk_markdown

DOC = """# Server sem memória

Resumo do incidente.

## Causa

Nenhum componente do Argo CD tinha limite de memória.

```bash
# isto é um comentário, não um título
kubectl top nodes
```

### Detalhe

O health check do LB era TCP.

## O que mudou

Limites de memória em todos os componentes.
"""


def test_heading_path_and_code_blocks():
    chunks = chunk_markdown("docs/postmortems/pm.md", DOC)
    headings = [c.heading for c in chunks]
    assert headings == [
        "Server sem memória",
        "Server sem memória > Causa",
        "Server sem memória > Causa > Detalhe",
        "Server sem memória > O que mudou",
    ]
    assert "kubectl top nodes" in chunks[1].content
    assert "# isto é um comentário" in chunks[1].content


def test_long_section_is_split_with_overlap():
    body = "\n\n".join(f"Parágrafo {i}. " + "texto " * 40 for i in range(20))
    chunks = chunk_markdown("doc.md", f"# T\n\n{body}", max_chars=600, overlap=100)
    assert len(chunks) > 3
    assert all(len(c.content) <= 600 for c in chunks)
    assert [c.position for c in chunks] == list(range(len(chunks)))


def test_giant_paragraph_is_hard_cut():
    chunks = chunk_markdown("doc.md", "x" * 5000, max_chars=1000, overlap=100)
    assert len(chunks) >= 5
    assert all(len(c.content) <= 1000 for c in chunks)


def test_hash_changes_with_content_only():
    a = chunk_markdown("a.md", "# T\n\num")[0]
    b = chunk_markdown("a.md", "# T\n\num")[0]
    c = chunk_markdown("a.md", "# T\n\ndois")[0]
    assert a.content_hash == b.content_hash != c.content_hash


def test_document_without_headings_uses_file_name():
    [chunk] = chunk_markdown("docs/runbooks/recriacao-total.md", "Passo 1: rode o tofu apply.")
    assert chunk.heading == "recriacao-total"
