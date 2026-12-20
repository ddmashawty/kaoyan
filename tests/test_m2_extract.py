import json
import shutil
import sqlite3

import pytest

from kaoyan.config import Settings
from kaoyan.db import KaoyanStore
from kaoyan.extract.revision import remove_facts, replace_facts
from kaoyan.models import Document


@pytest.fixture
def revision(tmp_path, kaoyan_store):
    settings = Settings(ocr_backend="none")
    store = KaoyanStore(shutil.copyfile(kaoyan_store.db_path, tmp_path / "revision.db"))
    source = store.get_document("sysu-078")
    path = settings.kaoyan_data_path / source["local_path"]
    candidate = {**source, "id": "sysu-078-v2", "parent_doc_id": source["id"]}
    with store.transaction() as conn:
        store.upsert(conn, "documents", Document(**candidate))
    return store, settings, candidate, path, source["id"]


def test_real_retest_replaces_all_and_withdraws(revision):
    store, settings, doc, path, old = revision
    result = replace_facts(*revision)
    json.dumps(result)
    assert result["status"] == "structured" and result["written"] > 0
    assert result["extractors"] == ["sysu_retest_html"]
    assert store.count("plans", "source_doc_id=?", (old,)) == 0
    assert store.count("plans", "source_doc_id=? AND value=49 AND evidence_text IS NOT NULL", (doc["id"],)) == 1
    result2 = replace_facts(*revision)
    assert result2["written"] == result["written"] and not result2["changes"]
    assert remove_facts(store, doc["id"])["removed_previous"] == result["written"]
    assert remove_facts(store, doc["id"])["removed_previous"] == 0


def test_changed_numbers_other_source_and_notes(revision, tmp_path):
    store, settings, doc, path, old = revision
    html = tmp_path / "new.html"
    html.write_text(
        """<html><meta charset="utf-8"><body><table>
    <tr><th>专业代码</th><th>总计划</th><th>已招推免</th><th>公开招考</th></tr>
    <tr><td>085404</td><td>215</td><td>165</td><td>50</td></tr>
    </table></body></html>""",
        encoding="utf-8",
    )
    with store.transaction() as conn:
        conn.execute("""insert into plans (program_id,year,kind,value,source_doc_id,extraction_method)
            values ('sysu-670-085404',2026,'public_exam',43,'sysu-072','manual_seed')""")
    result = replace_facts(store, settings, doc, html, old)
    assert result["written"] == 3
    change = next(
        c for c in result["changes"] if c.get("kind") == "public_exam" and c["program_id"] == "sysu-670-085404"
    )
    assert change["before"][0]["value"] == 49 and change["after"]["value"] == 50
    assert result["conflicts"][0]["existing"]["value"] == 43
    assert store.count("plans", "source_doc_id='sysu-072' AND value=43") == 1
    assert store.count("programs", "id='sysu-670-085404' AND notes IS NULL") == 1


def test_index_only_cannot_destroy_structured_data(revision, tmp_path):
    store, settings, doc, path, old = revision
    text = tmp_path / "notice.txt"
    text.write_text("复试时间调整公告", encoding="utf-8")
    notice = {**doc, "doc_type": "notice", "format": "txt"}
    count = store.count("plans")
    with pytest.raises(ValueError, match="不能清空"):
        replace_facts(store, settings, notice, text, old)
    assert store.count("plans") == count
    assert replace_facts(store, settings, notice, text, None)["status"] == "index_only"
    with pytest.raises(ValueError, match="招生年"):
        replace_facts(store, settings, {**doc, "intake_year": None}, path, old)
    with pytest.raises(ValueError, match="名单"):
        replace_facts(store, settings, {**doc, "contains_personal_data": 1}, path, old)


def test_failed_insert_rolls_back_all_tables(revision):
    store, *_ = revision
    before = store.query("select * from plans")
    with store.transaction() as conn:
        conn.execute("""create trigger fail_revision before insert on plans
        begin select raise(abort,'fail_revision'); end""")
    with pytest.raises(sqlite3.IntegrityError, match="fail_revision"):
        replace_facts(*revision)
    assert before == store.query("select * from plans")


@pytest.mark.parametrize("old,rule", [("scnu-022", "scnu_zsml_html"), ("jnu-010", "jnu_catalog_html")])
def test_catalog_with_hashed_cache_name(revision, tmp_path, old, rule):
    store, settings, *_ = revision
    source = store.get_document(old)
    path = shutil.copyfile(settings.kaoyan_data_path / source["local_path"], tmp_path / "abc123.html")
    candidate = {**source, "id": old + "-v2", "parent_doc_id": old, "local_path": path.name}
    with store.transaction() as conn:
        store.upsert(conn, "documents", Document(**candidate))
    report = replace_facts(store, settings, candidate, path, old)
    assert report["extractors"] == [rule] and report["written"] > 0
