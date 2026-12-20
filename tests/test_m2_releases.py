"""End-to-end offline release test with real seed, school extractor and BM25."""

import hashlib
import sqlite3
from shutil import copyfile

import pytest

from kaoyan.collect.versions import cache_file, register_version
from kaoyan.config import get_settings
from kaoyan.db import KaoyanStore, get_kaoyan_store
from kaoyan.models import Document
from kaoyan.publication import pin_release, published_settings
from kaoyan.query import KaoyanQuery
from kaoyan.rag.store import get_store
from kaoyan.releases import Releases

HTML = """<html><meta charset="utf-8"><body><p>修订样例 计算机技术招生通知</p><table>
<tr><th>专业代码</th><th>总计划</th><th>已招推免</th><th>公开招考</th></tr>
<tr><td>085404</td><td>215</td><td>165</td><td>50</td></tr></table></body></html>""".encode()


def _assert_serving(number, doc_id):
    store = get_kaoyan_store()
    rows = store.query(
        "SELECT DISTINCT value,source_doc_id FROM plans WHERE year=2026 AND "
        "kind='public_exam' AND program_id='sysu-670-085404'"
    )
    assert rows == ([dict(value=number, source_doc_id=doc_id)] if doc_id else [])
    candidates = {"sysu-078", "sysu-078-v2"}
    expected = {doc_id} if doc_id else set()
    sources = KaoyanQuery(store).list_sources()
    assert {d["doc_id"] for d in sources} & candidates == expected
    index = get_store(published_settings())
    assert {d["doc_id"] for d in index.list_documents()} & candidates == expected
    if number == 50:
        hits = index.search("修订样例 计算机技术招生通知", school="sysu", year=2026)
        assert any(h.metadata["doc_id"] == doc_id for h in hits)


def test_review_publish_withdraw_and_rollback(kaoyan_store, tmp_path, monkeypatch):
    s = get_settings()
    stage = KaoyanStore(copyfile(kaoyan_store.db_path, tmp_path / "stage.db"))
    monkeypatch.setattr(s, "kaoyan_db", str(stage.db_path))
    monkeypatch.setattr(s, "crawl_cache_dir", str(tmp_path / "cache"))
    manager = Releases(s)
    base = manager.prepare("bootstrap")
    assert base["state"] == "pending", base["report"].get("error")
    assert base["report"]["facts"]["data_gaps"] > 0
    assert manager.history()["current"] is None
    manager.decide(base["id"], "approve", "review", "baseline")
    _assert_serving(49, "sysu-078")
    with pytest.raises(sqlite3.OperationalError), get_kaoyan_store().transaction() as conn:
        conn.execute("DELETE FROM documents")

    old = stage.get_document("sysu-078")
    sha = hashlib.sha256(HTML).hexdigest()
    path = cache_file(s.crawl_cache_path, s.kaoyan_data_path, "new.html", HTML, sha)
    doc = Document(
        **{
            **old,
            "id": "sysu-078-v2",
            "parent_doc_id": old["id"],
            "local_path": path,
            "sha256": sha,
            "bytes": len(HTML),
        }
    )
    register_version(stage, doc)
    assert manager.inbox("sysu") == [{"action": "update", "doc_id": doc.id, "school": "sysu"}]
    bad = doc.model_copy(update={"id": "bad", "parent_doc_id": None, "sha256": "0" * 64})
    register_version(stage, bad)
    failed = manager.prepare("update", "bad")
    assert failed["state"] == "failed" and "sha256" in failed["report"]["error"]
    with pytest.raises(ValueError):
        manager.decide(failed["id"], "approve", "review", "blocked")

    draft = manager.prepare("update", doc.id)
    key = draft["id"]
    assert draft["state"] == "pending", draft["report"].get("error")
    assert draft["report"]["index"]["chunks_reused"] > 0
    assert manager.prepare("update", doc.id)["id"] == key
    assert manager.show(key)["report"]["facts"]["changes"]
    with pytest.raises(ValueError, match="显式"):
        manager.decide(key, "approve", "review", "without confirmation")
    _assert_serving(49, old["id"])
    stale = manager.prepare("withdraw", old["id"])
    assert stale["state"] == "pending"
    with pin_release():
        manager.decide(key, "approve", "review", "verified", accept_changes=True)
        _assert_serving(49, old["id"])
    _assert_serving(50, doc.id)
    with pytest.raises(ValueError, match="基线"):
        manager.decide(stale["id"], "approve", "review", "stale", accept_changes=True)
    manager.decide(stale["id"], "reject", "review", "stale")
    assert manager.show(stale["id"])["state"] == "rejected"

    removal = manager.prepare("withdraw", doc.id)
    manager.decide(removal["id"], "approve", "review", "withdraw", accept_changes=True)
    _assert_serving(None, None)
    manager.decide(base["id"], "rollback", "review", "restore")
    _assert_serving(49, old["id"])
    (manager.root / key / "index/chunks.jsonl").write_text("broken")
    with pytest.raises(ValueError, match="校验"):
        manager.decide(key, "rollback", "review", "corrupt")
    assert len(manager.history()["switches"]) == 4
    assert manager.history()["current"] == base["id"]
