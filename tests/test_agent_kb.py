"""Knowledge-base tests. They use a tiny fake embedder, so NOTHING is downloaded."""

import hashlib
import re
from decimal import Decimal

import chromadb
import pytest
from chromadb import Documents, EmbeddingFunction, Embeddings

from agent.rag import KB_DIR, build_store, chunk_markdown, load_chunks, numbers_in, search_rules
from core.policy import load_policy

DIM = 64


class HashEmbedder(EmbeddingFunction[Documents]):
    """Bag-of-words hashing: deterministic, offline, good enough to test the plumbing."""

    def __init__(self):
        pass

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002 - chromadb's signature
        out = []
        for text in input:
            v = [0.0] * DIM
            for word in re.findall(r"[a-z]{4,}", text.lower()):  # skip short filler words
                v[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIM] += 1.0
            norm = sum(x * x for x in v) ** 0.5 or 1.0
            out.append([x / norm for x in v])
        return out

    @staticmethod
    def name() -> str:
        return "hash-embedder"

    def get_config(self) -> dict:
        return {}

    @staticmethod
    def build_from_config(config: dict) -> "HashEmbedder":
        return HashEmbedder()


# ------------------------------------------------------------------ the three documents
def test_the_three_kb_documents_exist():
    names = {p.name for p in KB_DIR.glob("*.md")}
    assert names == {"sample_policy.md", "edi_basics.md", "sample_carrier_terms.md"}


def policy_numbers(node, found=None):
    """Every number written in policy.yaml: values AND numeric keys such as the size classes."""
    found = set() if found is None else found
    if isinstance(node, dict):
        for k, v in node.items():
            if re.fullmatch(r"\d+(\.\d+)?", str(k)):
                found.add(Decimal(str(k)).normalize())
            policy_numbers(v, found)
    elif isinstance(node, (list, tuple)):
        for v in node:
            policy_numbers(v, found)
    elif isinstance(node, (int, float, Decimal)) and not isinstance(node, bool):
        found.add(Decimal(str(node)).normalize())
    return found


def test_no_number_from_policy_yaml_appears_in_the_kb():
    numbers = policy_numbers(load_policy())
    assert {Decimal(4), Decimal(70), Decimal("0.7")} <= numbers  # the guard really sees them
    for path in KB_DIR.glob("*.md"):
        for token in numbers_in(path.read_text(encoding="utf-8")):
            assert Decimal(token).normalize() not in numbers, (
                f"{path.name} repeats the policy number {token}: the policy file must stay "
                "the single source")


def test_the_kb_has_no_digits_next_to_units():
    unit = re.compile(r"\d+\s*(?:days?|usd|\$|per day|/day|ft|feet|kg|%|hours?|h\b)",
                      re.IGNORECASE)
    for path in KB_DIR.glob("*.md"):
        assert not unit.search(path.read_text(encoding="utf-8")), path.name


def test_the_guard_would_catch_a_leak():
    assert numbers_in("free for 4 days at 35 per day") == {"4", "35"}


# ------------------------------------------------------------------ chunking
def test_chunks_follow_headings_and_keep_their_source():
    chunks = chunk_markdown("doc.md", "# Title\nintro\n\n## One\nalpha\n\n## Two\nbeta")
    assert [(c["section"], c["text"]) for c in chunks] == [
        ("Title", "intro"), ("One", "alpha"), ("Two", "beta")]
    assert all(c["source"] == "doc.md" for c in chunks)


def test_long_sections_are_split_at_paragraphs():
    text = "## Big\n" + "\n\n".join(["word " * 60] * 6)
    chunks = chunk_markdown("d.md", text, max_chars=700)
    assert len(chunks) > 1 and all(len(c["text"]) <= 700 for c in chunks)


def test_real_documents_chunk_into_small_sections():
    chunks = load_chunks()
    assert 8 <= len(chunks) <= 30 and all(len(c["text"]) <= 800 for c in chunks)
    assert {c["source"] for c in chunks} == {"sample_policy.md", "edi_basics.md",
                                             "sample_carrier_terms.md"}


# ------------------------------------------------------------------ the Chroma store
@pytest.fixture
def store(tmp_path):
    n = build_store(store_dir=tmp_path / "chroma", embedding_function=HashEmbedder())
    return tmp_path / "chroma", n


def test_search_finds_the_right_document(store):
    path, n = store
    assert n > 5
    found = search_rules("how are calendar days counted for free time", 3, path, HashEmbedder())
    assert found["ok"] and found["chunks"][0]["source"] == "sample_policy.md"
    cut = search_rules("rolled containers carrier discretion export cut-off", 1, path,
                       HashEmbedder())
    assert cut["chunks"][0]["source"] == "sample_carrier_terms.md"


def test_rebuilding_does_not_duplicate_chunks(tmp_path):
    first = build_store(store_dir=tmp_path / "c", embedding_function=HashEmbedder())
    second = build_store(store_dir=tmp_path / "c", embedding_function=HashEmbedder())
    col = chromadb.PersistentClient(path=str(tmp_path / "c")).get_collection(
        "kb_docs", embedding_function=HashEmbedder())
    assert first == second == col.count()


def test_search_never_raises_when_the_store_is_missing(tmp_path):
    found = search_rules("anything", 3, tmp_path / "nothing_here", HashEmbedder())
    assert found["ok"] is False and found["chunks"] == [] and "unavailable" in found["error"]


def test_chroma_store_is_git_ignored():
    gitignore = (KB_DIR.parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "chroma_db/" in gitignore
