import hashlib
import json

import pytest

from kaoyan.config import Settings
from kaoyan.db import KaoyanStore
from kaoyan.index import build_revision_index, revision_path
from kaoyan.rag.store import get_store


@pytest.fixture
def revision(tmp_path):
    store = KaoyanStore(tmp_path / "copy.db")
    settings = Settings(
        kaoyan_data_dir=str(tmp_path / "bundle"),
        crawl_cache_dir=str(tmp_path / "cache"),
        embedding_base_url="",
        ocr_backend="none",
        kaoyan_chroma_dir=str(tmp_path / "current"),
    )
    with store.transaction() as conn:
        conn.execute("INSERT INTO schools (id,name) VALUES ('jnu','暨南大学')")

    def add(doc_id, text="招生政策", *, cache=False, personal=False, active=True, suffix=".txt"):
        root = settings.crawl_cache_path if cache else settings.kaoyan_data_path / "raw"
        root.mkdir(parents=True, exist_ok=True)
        path = root / (doc_id + suffix)
        path.write_text(text, encoding="utf-8")
        local = path if cache else path.relative_to(settings.kaoyan_data_path)
        with store.transaction() as conn:
            conn.execute(
                """INSERT INTO documents (id, title, school_id, intake_year, local_path, sha256,
                    status, contains_personal_data, doc_type, publish_date)
                    VALUES (?, ?, 'jnu', 2027, ?, ?, ?, ?, 'notice', '2026-12-01')""",
                (
                    doc_id,
                    doc_id,
                    str(local),
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    "active" if active else "superseded",
                    personal,
                ),
            )
        return path

    return store, settings, add


def test_index_active_public_registered_files_only(revision, tmp_path):
    store, settings, add = revision
    add("a", "招生目录")
    add("b", "调剂公告", cache=True)
    add("old", active=False)
    add("private", personal=True)
    add("missing").unlink()
    (settings.kaoyan_data_path / "raw" / "unlisted.txt").write_text("未登记")
    out = tmp_path / "candidate"
    report = build_revision_index(store, settings, out, "b")
    assert report["indexed_ids"] == ["a", "b"]
    assert report["docs_personal"] == ["private"]
    assert report["docs_missing"] == ["missing"]
    rows = [json.loads(line) for line in (out / "chunks.jsonl").read_text().splitlines()]
    assert {(r["doc_id"], r["year"], r["school"]) for r in rows} == {("a", 2027, "jnu"), ("b", 2027, "jnu")}
    with pytest.raises(ValueError, match="empty"):
        build_revision_index(store, settings, out, "b")


@pytest.mark.parametrize("problem", ["empty", "hash", "missing", "inactive", "personal", "unsupported"])
def test_changed_document_failure_keeps_serving_index(revision, tmp_path, problem):
    store, settings, add = revision
    add("seed")
    build_revision_index(store, settings, tmp_path / "current", "seed")
    serving = settings.chroma_path / "chunks.jsonl"
    before = serving.read_bytes()
    path = add(
        "bad",
        "" if problem == "empty" else "公告",
        active=problem != "inactive",
        personal=problem == "personal",
        suffix=".bad" if problem == "unsupported" else ".txt",
    )
    if problem == "hash":
        path.write_text("篡改")
    if problem == "missing":
        path.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        build_revision_index(store, settings, tmp_path / "candidate", "bad")
    assert serving.read_bytes() == before


def test_path_escape_including_symlink(revision, tmp_path):
    store, settings, add = revision
    path = add("doc")
    external = tmp_path / "external.txt"
    path.rename(external)
    path.symlink_to(external)
    with pytest.raises(ValueError, match="outside"):
        revision_path(settings, store.get_document("doc"))


def test_cache_pins_revision_directory(revision, tmp_path):
    store, settings, add = revision
    add("a")
    build_revision_index(store, settings, tmp_path / "v1", "a")
    settings.chroma_path.symlink_to(tmp_path / "v1")
    first = get_store(settings)
    add("b")
    build_revision_index(store, settings, tmp_path / "v2", "b")
    settings.chroma_path.unlink()
    settings.chroma_path.symlink_to(tmp_path / "v2")
    second = get_store(settings)
    assert first.chunk_count == 1 and second.chunk_count == 2
    assert first.settings.chroma_path == tmp_path / "v1"
    assert second.settings.chroma_path == tmp_path / "v2"
