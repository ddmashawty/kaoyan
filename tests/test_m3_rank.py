"""Local, deterministic ablations. No vector service is required."""

from __future__ import annotations

import pytest

from kaoyan.config import Settings
from kaoyan.ingest.chunking import TextChunk
from kaoyan.rag import store as retrieval
from kaoyan.rag.embeddings import Hit
from kaoyan.rag.rerank import rerank_evidence


@pytest.fixture
def index(tmp_path):
    settings = Settings(kaoyan_chroma_dir=str(tmp_path), embedding_base_url="")
    store = retrieval.DocumentStore(settings)
    store.upsert_chunks(
        [
            TextChunk("a1", "/a", 1, "甲" * 500, "a", doc_id="a", school="jnu", year=2026),
            TextChunk("a2", "/a", 1, "综合成绩按百分制折算", "a", doc_id="a", school="jnu", year=2026),
            TextChunk("a3", "/a", 1, "乙" * 500, "a", doc_id="a", school="jnu", year=2026),
            TextChunk("a4", "/a", 2, "学费每年缴纳", "a", doc_id="a", school="jnu", year=2026),
            TextChunk("b1", "/b", 2, "另一份材料", "b", doc_id="b", school="jnu", year=2026),
            TextChunk("b2", "/b", 2, "调剂意向", "b", doc_id="b", school="jnu", year=2026),
            TextChunk("b3", "/b", 2, "不同年度", "b", doc_id="b", school="jnu", year=2027),
            TextChunk("c1", "/c", 2, "英语考核", "c", doc_id="c", school="scnu", redacted=True),
            TextChunk("c2", "/c", 2, "匿名信息", "c", doc_id="c", school="scnu", redacted=True),
        ]
    )
    return store


@pytest.mark.parametrize("backend", ["dense", "hybrid", "invalid"])
def test_explicit_backend_cannot_silently_become_bm25(index, backend):
    with pytest.raises(ValueError):
        index.search("调剂", backend=backend)


def test_bm25_without_rewrite_avoids_embedders_and_expansion(index, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("disabled dependency invoked")

    monkeypatch.setattr(retrieval, "get_remote_embeddings", forbidden)
    monkeypatch.setattr(retrieval, "expand_queries", forbidden)
    (hit,) = index.search("综合成绩", backend="bm25", rewrite=False, top_k=1)
    assert hit.chunk_id == "a2" and hit.backend == "bm25"


def test_embedding_injection_and_rrf(index, monkeypatch):
    model = object()
    store = retrieval.DocumentStore(index.settings, embedder=model)
    seen = []

    def fake_dense(query, k, embedder, doc_name, filters, *, strict):
        assert strict and embedder is model
        assert filters == {"school": "jnu", "year": 2026}
        seen.append(query)
        return [Hit("b2", "/b", 2, "b", "调剂意向", 0.8, "chroma", {"doc_id": "b"})]

    monkeypatch.setattr(store, "_search_dense", fake_dense)
    args = {"school": "暨大", "year": 2026, "rewrite": False}
    dense = store.search("综合成绩", backend="dense", **args)
    hybrid = store.search("综合成绩", backend="hybrid", **args)
    assert seen == ["综合成绩", "综合成绩"]
    assert [(h.chunk_id, h.backend) for h in dense] == [("b2", "dense")]
    assert {h.chunk_id for h in hybrid} == {"a2", "b2"}
    assert {h.backend for h in hybrid} == {"hybrid"}


def test_rerank_official_policy_over_generic_section():
    def candidate(text, year, score):
        return {"hit": Hit("c", "/a", 1, "a", text, score, "bm25", {"year": year}), "score": score}

    items = [
        candidate("复试考生请登录系统", 2026, 0.02),
        candidate("综合成绩按百分制折算", 2026, 0.015),
        candidate("综合成绩按百分制折算", 2025, 0.015),
    ]
    rerank_evidence("2026年复试成绩怎么算", items)
    assert items[1]["score"] > max(items[0]["score"], items[2]["score"])


def test_bounded_context_does_not_change_index(index):
    (expanded,) = index.search("综合成绩", top_k=1, context=True, rerank=True)
    assert expanded.metadata["context_chunk_ids"] == ["a1", "a2", "a3"]
    assert expanded.text.count("甲") == expanded.text.count("乙") == 400
    (original,) = index.search("综合成绩", top_k=1)
    assert original.text == "综合成绩按百分制折算"
    assert "context_chunk_ids" not in original.metadata


def test_context_cannot_cross_page_document_year_or_personal_boundary(index):
    (fee,) = index.search("学费", top_k=1, context=True)
    assert fee.text == "学费每年缴纳"
    (transfer,) = index.search("调剂", top_k=1, context=True)
    assert transfer.metadata["context_chunk_ids"] == ["b1", "b2"]
    assert "不同年度" not in transfer.text
    (redacted,) = index.search("英语考核", top_k=1, context=True)
    assert redacted.text == "英语考核"
