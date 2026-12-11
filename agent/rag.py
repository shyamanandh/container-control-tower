"""Knowledge base search (RAG): the documents in data/kb/ in a local Chroma store.

  python -m agent.rag     rebuild the store from data/kb/

Chunking: by markdown heading (## sections), long sections are split at paragraph breaks to at
most MAX_CHARS characters. The store lives in chroma_db/ (git-ignored) and is rebuilt from the
documents. The default Chroma embedder (a small ONNX model, NO PyTorch) is used unless a test
passes its own embedding function. The KB holds no rates or free-day numbers: those come from
policy.yaml through the charge tool.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB_DIR = ROOT / "data" / "kb"
STORE_DIR = ROOT / "chroma_db"
COLLECTION = "kb_docs"
MAX_CHARS = 800


def chunk_markdown(source: str, text: str, max_chars: int = MAX_CHARS) -> list[dict]:
    """[{source, section, text}] — one chunk per heading section, split if too long."""
    title = source
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
        elif line.strip():
            sections.append((title, [line]))
    chunks = []
    for heading, lines in sections:
        paragraphs = [p.strip() for p in "\n".join(lines).split("\n\n") if p.strip()]
        current = ""
        for para in paragraphs:
            if current and len(current) + len(para) + 1 > max_chars:
                chunks.append({"source": source, "section": heading, "text": current})
                current = para
            else:
                current = f"{current}\n{para}".strip()
        if current:
            chunks.append({"source": source, "section": heading, "text": current})
    return chunks


def load_chunks(kb_dir: Path = KB_DIR) -> list[dict]:
    chunks = []
    for path in sorted(kb_dir.glob("*.md")):
        chunks += chunk_markdown(path.name, path.read_text(encoding="utf-8"))
    return chunks


def _collection(store_dir: Path, embedding_function):
    import chromadb

    client = chromadb.PersistentClient(path=str(store_dir))
    kwargs = {"embedding_function": embedding_function} if embedding_function else {}
    return client, kwargs


def build_store(kb_dir: Path = KB_DIR, store_dir: Path = STORE_DIR, embedding_function=None) -> int:
    """(Re)build the collection from the documents. Returns the number of chunks."""
    chunks = load_chunks(kb_dir)
    client, kwargs = _collection(store_dir, embedding_function)
    try:
        client.delete_collection(COLLECTION)
    except Exception:  # noqa: BLE001 - it did not exist yet
        pass
    col = client.create_collection(COLLECTION, **kwargs)
    if chunks:
        col.add(
            ids=[f"{c['source']}#{i}" for i, c in enumerate(chunks)],
            documents=[c["text"] for c in chunks],
            metadatas=[{"source": c["source"], "section": c["section"]} for c in chunks],
        )
    return len(chunks)


def search_rules(
    query: str, k: int = 3, store_dir: Path = STORE_DIR, embedding_function=None
) -> dict:
    """Tool: the k most relevant KB chunks. Never raises: a failure returns ok False."""
    try:
        client, kwargs = _collection(store_dir, embedding_function)
        col = client.get_collection(COLLECTION, **kwargs)
        found = col.query(query_texts=[query], n_results=k)
        chunks = [{"source": m["source"], "section": m["section"], "text": d}
                  for d, m in zip(found["documents"][0], found["metadatas"][0], strict=True)]
        return {"ok": True, "chunks": chunks}
    except Exception as exc:  # noqa: BLE001 - no store, no model download, ...
        return {"ok": False, "chunks": [],
                "error": f"knowledge base unavailable: {type(exc).__name__}"}


def numbers_in(text: str) -> set[str]:
    """Plain numbers (digits) found in a text, for the KB policy-number guard."""
    return set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])", text))


def main() -> None:
    n = build_store()
    print(f"indexed {n} chunks from {KB_DIR} into {STORE_DIR}")


if __name__ == "__main__":
    main()
