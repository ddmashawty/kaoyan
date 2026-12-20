"""Offline, same-corpus retrieval ablation. Never upload documents or queries."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["ANONYMIZED_TELEMETRY"] = "False"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np
from kaoyan.config import Settings
from kaoyan.eval.retrieval import load_spec_sources, run_l2
from kaoyan.eval.runner import load_rows
from kaoyan.ingest.chunking import TextChunk
from kaoyan.rag.store import DocumentStore, _tokenize


class LocalLSA:
    """Fit TF-IDF and project onto the leading right singular vectors of the corpus."""

    def __init__(self, texts):
        freq = Counter(t for text in texts for t in sorted(set(_tokenize(text))))
        self.words = {t: i for i, (t, _) in enumerate(freq.most_common(4096))}
        self.idf = np.array([np.log((len(texts) + 1) / (freq[t] + 1)) + 1 for t in self.words], dtype=np.float32)
        x = self.encode(texts)
        values, u = np.linalg.eigh(x @ x.T)
        keep = np.where(values > 1e-5)[0][-128:]
        self.projection = x.T @ (u[:, keep] / np.sqrt(values[keep]))

    def encode(self, texts):
        x = np.zeros((len(texts), len(self.words)), dtype=np.float32)
        for i, text in enumerate(texts):
            for t, n in Counter(_tokenize(text)).items():
                if t in self.words:
                    x[i, self.words[t]] = 1 + np.log(n)
        x *= self.idf
        return x / np.maximum(1e-8, np.linalg.norm(x, axis=1, keepdims=True))

    def embed_documents(self, texts):
        return (self.encode(texts) @ self.projection).tolist()

    def embed_query(self, text):
        return self.embed_documents([text])[0]


def experiment(index, output, dense, frozen):
    gold = ROOT / "data/gold"
    rows = load_rows(gold / "kaoyan_eval_v2.jsonl", {"test"} if frozen else None)
    spec = load_spec_sources(gold)
    chunks = [TextChunk(**json.loads(line)) for line in (index / "chunks.jsonl").read_text().splitlines()]
    ids = {c.doc_id for c in chunks if c.doc_id}
    modes = {
        "raw": dict(backend="bm25", rewrite=False),
        "baseline": dict(backend="bm25"),
        "rank": dict(backend="bm25", rerank=True),
        "context": dict(backend="bm25", context=True),
        "rank_context": dict(backend="bm25", rerank=True, context=True),
    }
    if dense:
        modes.update(
            dense=dict(backend="dense"),
            hybrid=dict(backend="hybrid"),
            hybrid_rank=dict(backend="hybrid", rerank=True),
            hybrid_context=dict(backend="hybrid", context=True),
        )
    report = {
        "documents": len(ids),
        "chunks": len(chunks),
        "split": "test" if frozen else "dev+adversarial",
        "corpus_sha256": hashlib.sha256(
            json.dumps([(c.chunk_id, c.text, c.metadata()) for c in chunks], sort_keys=True).encode()
        ).hexdigest(),
        "modes": {},
    }
    with TemporaryDirectory() as folder:
        settings = Settings(_env_file=None, kaoyan_chroma_dir=folder, embedding_base_url="")
        model = LocalLSA([c.text for c in chunks]) if dense else None
        store = DocumentStore(settings, embedder=model)
        if store.upsert_chunks(chunks) != len(chunks):
            raise ValueError("duplicate or missing input chunks")
        for label, options in modes.items():
            times = []
            lengths = []

            def search(query, school, k):
                start = perf_counter()
                hits = store.search(query, school=school, top_k=k, **options)
                times.append(1000 * (perf_counter() - start))
                lengths.append(sum(len(h.text) for h in hits[:5]))
                return hits

            layer = run_l2(rows, search, ids, spec)
            m = layer["summary"]
            stats = {
                **m,
                "search_count": len(times),
                "p50_ms": round(float(np.median(times)), 2),
                "p95_ms": round(float(np.percentile(times, 95)), 2),
                "avg_chars_at_5": round(float(np.mean(lengths))),
            }
            if not frozen:
                stats["misses"] = [
                    r["id"] for r in layer["rows"] if r.get("hits", {}).get("unfiltered chunk_all@5") is False
                ]
            report["modes"][label] = stats
            print(
                label,
                *(stats["unfiltered " + name + "@5"] for name in ("doc_any", "doc_all", "chunk_any", "chunk_all")),
                stats["avg_chars_at_5"],
                flush=True,
            )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--check", action="store_true", help="Enforce the M3 daily reranker thresholds")
    parser.add_argument("--lsa", action="store_true", help="Include corpus-only LSA with local Chroma")
    parser.add_argument("--frozen", action="store_true", help="Milestone totals only")
    args = parser.parse_args()
    if args.check and args.frozen:
        parser.error("the milestone split cannot be used for daily quality gates")
    experiment(args.index, args.out, args.lsa, args.frozen)
    if args.check:
        rank = json.loads(args.out.read_text())["modes"]["rank"]
        expected = {"rows": 24, "evidence_rows": 20, "skipped": 2}
        if any(rank[k] != n for k, n in expected.items()) or any(
            rank[f"{mode} doc_any@5"] < 0.9583 or rank[f"{mode} chunk_all@5"] < 0.75
            for mode in ("filtered", "unfiltered")
        ):
            raise SystemExit("M3 retrieval coverage or ranking regression")
