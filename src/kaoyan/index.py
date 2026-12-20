"""考研 RAG index: bundle files → chunks carrying doc_id / school / year / doc_type."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from kaoyan.config import Settings, get_settings
from kaoyan.db import KaoyanStore
from kaoyan.ingest.chunking import TextChunk, chunk_document
from kaoyan.ingest.loaders import iter_source_files
from kaoyan.ingest.pipeline import load_document
from kaoyan.privacy import is_personal_file, is_within
from kaoyan.rag.store import DocumentStore, get_store, reset_store


def source_documents(data_dir: Path) -> dict[Path, dict[str, Any]]:
    """Resolved local path → sources.json document entry."""
    sources = data_dir / "sources.json"
    if not sources.exists():
        return {}
    meta = json.loads(sources.read_text(encoding="utf-8"))
    return {
        (data_dir / d["local_path"]).resolve(): d
        for d in meta.get("documents") or []
        if d.get("local_path")
    }


def chunk_meta(entry: dict[str, Any]) -> dict[str, Any]:
    year = entry.get("intake_year")
    if not year and str(entry.get("publish_date") or "")[:4].isdigit():
        year = int(str(entry["publish_date"])[:4])
    return {
        "doc_id": entry.get("doc_id"),
        "school": entry.get("school"),
        "college": entry.get("college"),
        "year": int(year) if year else None,
        "doc_type": entry.get("doc_type"),
        "title": entry.get("title"),
        "url": entry.get("attachment_url") or entry.get("page_url"),
    }


def _school_from_path(path: Path, data_dir: Path) -> str | None:
    raw = data_dir / "raw"
    if not is_within(path, raw):
        return None
    parts = path.resolve().relative_to(raw.resolve()).parts
    return parts[0] if len(parts) > 1 else None


def ingest_kaoyan(
    settings: Settings | None = None,
    *,
    paths: list[str | Path] | None = None,
    reindex: bool = False,
) -> dict[str, Any]:
    """Index bundle files (default ``<kaoyan_data_dir>/raw``) into the 考研 store.

    Personal-data files are redacted by ``load_document`` and their chunks carry
    ``redacted=True``; tables are chunked by rows with caption + header repeated.
    """
    s = settings or get_settings()
    store = get_store(s)
    if reindex:
        store.clear()
        reset_store()
        store = get_store(s)

    data_dir = s.kaoyan_data_path
    listed = source_documents(data_dir)
    targets = [s.resolve(p) for p in paths] if paths else [data_dir / "raw"]
    files: list[Path] = []
    for target in targets:
        files.extend(iter_source_files(target))

    missing = sorted(
        e["doc_id"]
        for p, e in listed.items()
        if not p.exists() and any(is_within(p, t) for t in targets)
    )
    docs_ok = 0
    docs_redacted = 0
    docs_failed: list[dict[str, str]] = []
    docs_needs_ocr: list[str] = []
    unlisted: list[str] = []
    all_chunks = []
    for f in files:
        entry = listed.get(f.resolve())
        if entry:
            meta = chunk_meta(entry)
        else:
            meta = {"school": _school_from_path(f, data_dir)}
            unlisted.append(str(f))
        try:
            doc = load_document(f, s)
            meta["redacted"] = bool(doc.meta.get("redacted"))
            chunks = chunk_document(
                doc,
                chunk_size=s.chunk_size,
                overlap=s.chunk_overlap,
                meta=meta,
                table_rows=True,
            )
        except Exception as exc:  # noqa: BLE001
            docs_failed.append({"path": str(f), "error": str(exc)})
            continue
        if doc.needs_ocr:
            docs_needs_ocr.append(str(f))
        if meta["redacted"]:
            docs_redacted += 1
        if chunks:
            all_chunks.extend(chunks)
            docs_ok += 1
        elif not doc.needs_ocr:
            docs_failed.append({"path": str(f), "error": "No extractable text"})

    added = store.upsert_chunks(all_chunks, reindex=False)
    return {
        "docs_indexed": docs_ok,
        "docs_failed": docs_failed,
        "docs_needs_ocr": docs_needs_ocr,
        "docs_redacted": docs_redacted,
        "docs_missing": missing,
        "docs_unlisted": unlisted,
        "chunks_added": added,
        "chunks_total": store.chunk_count,
        "collection": store.settings.collection_name,
        "chroma_dir": str(store.settings.chroma_path),
        "retrieval_backend": store.retrieval_backend,
    }


def revision_path(settings: Settings, doc: dict[str, Any]) -> Path:
    """Only resolve registered files under raw/ or the configured crawler cache."""
    doc_id = doc["id"]
    if not doc.get("local_path"):
        raise FileNotFoundError(f"{doc_id}: missing local_path")
    data_dir = settings.kaoyan_data_path.resolve()
    path = (data_dir / doc["local_path"]).resolve()
    if not (path.is_relative_to(data_dir / "raw") or path.is_relative_to(settings.crawl_cache_path.resolve())):
        raise ValueError(f"{doc_id}: outside raw and crawl cache")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if digest != doc.get("sha256"):
        raise ValueError(f"{doc_id}: sha256 mismatch")
    if doc.get("bytes") is not None and path.stat().st_size != doc["bytes"]:
        raise ValueError(f"{doc_id}: size mismatch")
    return path


def build_revision_index(
    store: KaoyanStore, settings: Settings, output: Path, changed_id: str | None,
    *, previous: tuple[Path, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a private candidate index. Publication belongs to the revision manager."""
    if output.is_symlink() or (output.exists() and any(output.iterdir())):
        raise ValueError("revision index output must be empty")
    rows = store.query("SELECT * FROM documents WHERE status = 'active' ORDER BY id")
    if changed_id is not None and not any(r["id"] == changed_id for r in rows):
        raise ValueError(f"{changed_id}: not an active document")
    missing, personal, failed, needs_ocr, indexed = [], [], [], [], []
    chunks = []
    # A release starts from a verified copy of the previous SQL snapshot; only changed_id
    # may introduce new chunks. Never re-read unrelated staged files during review.
    if previous:
        directory, prior = previous
        keep = {r["id"] for r in rows if not r["contains_personal_data"]} - {changed_id}
        with (directory / "chunks.jsonl").open(encoding="utf-8") as lines:
            for line in lines:
                data = json.loads(line)
                if data["doc_id"] in keep:
                    chunks.append(TextChunk(**data))
        indexed = sorted({c.doc_id for c in chunks})
        for ids, field in ((missing, "docs_missing"), (failed, "docs_failed"),
                           (personal, "docs_personal"), (needs_ocr, "docs_needs_ocr")):
            ids.extend(d for d in prior[field] if d in keep)
        personal.extend(r["id"] for r in rows if r["contains_personal_data"])
        rows = [r for r in rows if r["id"] == changed_id]
    reused = len(chunks)
    for row in rows:
        did = row["id"]
        if row["contains_personal_data"]:
            personal.append(did)
            continue
        try:
            path = revision_path(settings, row)
        except FileNotFoundError:
            if did == changed_id:
                raise
            missing.append(did)
            continue
        if is_personal_file(path, settings.kaoyan_data_path):
            personal.append(did)
            continue
        year = row["intake_year"]
        if (not row["school_id"] or not row["title"].strip() or not row["doc_type"]
                or (year is not None and (not isinstance(year, int) or not 2000 <= year <= 2100))):
            raise ValueError(f"{did}: invalid document metadata")
        # Published notices without an intake year must not inherit their publication year.
        meta = {
            "doc_id": did, "school": row["school_id"], "college": row["college_text"],
            "year": year, "doc_type": row["doc_type"], "title": row["title"],
            "url": row["attachment_url"] or row["page_url"],
        }
        try:
            # Files in an external cache need the same PDF/table and notice privacy rules as raw files.
            parser_settings = settings
            if not is_within(path, settings.kaoyan_data_path):
                parser_settings = settings.model_copy(update={"kaoyan_data_dir": str(settings.crawl_cache_path)})
            parsed = load_document(path, parser_settings)
            if parsed.meta.get("redacted"):
                personal.append(did)
                continue
            if parsed.needs_ocr:
                needs_ocr.append(did)
            parts = chunk_document(parsed, chunk_size=settings.chunk_size, overlap=settings.chunk_overlap,
                                   meta=meta, table_rows=True)
        except Exception as exc:
            if did == changed_id:
                raise ValueError(f"{did}: document parsing failed") from exc
            failed.append(did)
            continue
        if not parts:
            if did == changed_id:
                raise ValueError(f"{did}: no extractable text")
            failed.append(did)
            continue
        indexed.append(did)
        chunks.extend(parts)
    if changed_id in personal:
        raise ValueError(f"{changed_id}: personal document cannot be indexed")
    # Don't mutate the serving cache or clear an existing version, even on failure.
    candidate = DocumentStore(settings.model_copy(update={"kaoyan_chroma_dir": str(output.resolve())}))
    if len({c.chunk_id for c in chunks}) != len(chunks) or candidate.upsert_chunks(chunks) != len(chunks):
        raise ValueError("revision index contains duplicate or missing chunks")
    return {
        "chunks_reused": reused, "docs_indexed": len(indexed), "indexed_ids": indexed, "docs_missing": missing,
        "docs_personal": personal, "docs_failed": failed, "docs_needs_ocr": needs_ocr,
        "chunks_total": candidate.chunk_count, "retrieval_backend": candidate.retrieval_backend,
    }
