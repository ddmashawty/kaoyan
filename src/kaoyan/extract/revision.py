"""Replace one source in an isolated release candidate, never in the serving database."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from kaoyan.config import Settings
from kaoyan.db import KaoyanStore
from kaoyan.extract.apply import KEY_FIELDS, VALUE_FIELDS, _MODELS, apply_facts, row_key
from kaoyan.extract.base import ExtractContext, Fact
from kaoyan.extract.run import default_extractors
from kaoyan.ingest.pipeline import load_document

Row = dict[str, Any]
Key = tuple[Any, ...]


def _value(table: str, row: Row) -> Row:
    return {field: row.get(field) for field in VALUE_FIELDS[table]}


def _describe(key: Key) -> Row:
    table, *parts = key
    return {"table": table, **dict(zip(KEY_FIELDS[table][:-1], parts, strict=True))}


def _replace(store: KaoyanStore, previous_id: str | None, candidate_id: str | None, rows: dict[Key, Row]) -> Row:
    """Diff logical keys without source ID. Keep other sources even when they disagree."""
    old: dict[Key, list[Row]] = {}
    conflicts = []
    removed = 0
    with store.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for table in KEY_FIELDS:
            for item in conn.execute(
                f"SELECT * FROM {table} WHERE source_doc_id IN (?,?)", (previous_id, candidate_id)
            ):
                row = dict(item)
                key = row_key(table, row)[:-1]
                value = _value(table, row)
                if value not in old.setdefault(key, []):
                    old[key].append(value)
            removed += conn.execute(
                f"DELETE FROM {table} WHERE source_doc_id IN (?,?)", (previous_id, candidate_id)
            ).rowcount
            if rows:
                for item in conn.execute(f"SELECT * FROM {table}"):
                    row = dict(item)
                    key = row_key(table, row)[:-1]
                    if key in rows and _value(table, row) != _value(table, rows[key]):
                        conflicts.append(
                            {
                                **_describe(key),
                                "source_doc_id": row["source_doc_id"],
                                "existing": _value(table, row),
                                "candidate": _value(table, rows[key]),
                            }
                        )
        if old and candidate_id and not rows:
            raise ValueError("新版未解析出可入库事实，不能清空旧版")
        changes = []
        for key in sorted(old.keys() | rows.keys(), key=str):
            after = _value(key[0], rows[key]) if key in rows else None
            if old.get(key) != [after]:
                changes.append({**_describe(key), "before": old.get(key, []), "after": after})
        for key, row in rows.items():
            store.insert(conn, key[0], _MODELS[key[0]](**row))
        gaps = conn.execute("DELETE FROM data_gaps WHERE source_doc_id=?", (previous_id,)).rowcount
        notes = _invalidate_notes(conn, changes)
    return {
        "changes": changes,
        "conflicts": conflicts,
        "removed_previous": removed,
        "written": len(rows),
        "removed_gaps": gaps,
        "cleared_notes": notes,
    }


def _invalidate_notes(conn: sqlite3.Connection, changes: list[Row]) -> int:
    # Seed notes mix cycles and metrics, so editing individual numbers is unsafe.
    programs = {r["program_id"] for r in changes if r["program_id"]}
    schools = {r["school_id"] for r in changes if not r["program_id"] and r.get("school_id")}
    count = 0
    for column, ids in (("id", programs), ("school_id", schools)):
        count += conn.executemany(
            f"UPDATE programs SET notes=NULL WHERE {column}=? AND notes IS NOT NULL", [(i,) for i in ids]
        ).rowcount
    return count


def remove_facts(store: KaoyanStore, previous_id: str) -> Row:
    """An explicit withdrawal is the only way to remove an entire fact set."""
    return {"status": "withdrawn", **_replace(store, previous_id, None, {})}


def _validate(fact: Fact, ctx: ExtractContext) -> None:
    if (fact.source_doc_id, fact.school_id, fact.year) != (ctx.doc_id, ctx.school_id, ctx.year):
        raise ValueError("抽取事实与来源、学校或招生年不一致")
    if not fact.evidence_text.strip() or (fact.page is not None and fact.page < 1):
        raise ValueError("缺少有效证据或页码")
    if fact.program is None and (fact.table != "score_lines" or fact.kind != "school_baseline"):
        raise ValueError("专业事实缺少专业引用")
    for field in ("value", "total", "politics", "foreign_lang", "subject1", "subject2"):
        value = fact.values.get(field)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"无效数值 {field}")
    if fact.table == "exam_subjects" and fact.kind == "known":
        if fact.values.get("slot") not in range(1, 5) or not fact.values.get("code"):
            raise ValueError("无效科目编号或位置")


def replace_facts(store: KaoyanStore, settings: Settings, doc: Row, path: Path, previous_id: str | None) -> Row:
    """Prepare auditable rule facts for an already registered document version."""
    if doc.get("contains_personal_data"):
        raise ValueError("名单类材料不得进入版本抽取")
    if previous_id:
        previous = store.get_document(previous_id)
        if not previous or previous["school_id"] != doc["school_id"]:
            raise ValueError("旧版文档不存在或学校不一致")
    ctx = ExtractContext(
        doc_id=doc["id"],
        school_id=doc["school_id"],
        year=doc.get("intake_year"),
        college=doc.get("college_text") or doc.get("college_id"),
        title=doc["title"],
        doc_type=doc.get("doc_type"),
        format=doc.get("format"),
        local_path=doc.get("local_path") or path.name,
        publish_date=doc.get("publish_date"),
        page_url=doc.get("page_url") or "",
    )
    matching = [rule for rule in default_extractors() if rule.matches(ctx)]
    parsed = load_document(path, settings)
    if parsed.meta.get("redacted"):
        raise ValueError("个人信息材料不可发布")
    if not parsed.text.strip() and not parsed.tables:
        raise ValueError("未取得文档正文或表格")
    if matching and (not ctx.year or not 2000 <= ctx.year <= 2100):
        raise ValueError("缺少有效招生年，不能使用发布日期代替")
    facts = [fact for rule in matching for fact in rule.extract(parsed, ctx)]
    for fact in facts:
        _validate(fact, ctx)
        if parsed.meta.get("ocr_applied"):
            fact.extraction_method = "ocr"
    report = apply_facts(store, facts, write=False)
    rows: dict[Key, Row] = {}
    for result in report.results:
        if result.row is None:
            continue
        table = result.fact.table
        row = result.row
        key = row_key(table, row)[:-1]
        if key in rows and _value(table, rows[key]) != _value(table, row):
            raise ValueError(f"同一文档含互相冲突的事实：{key}")
        rows.setdefault(key, row)
    if matching and not rows:
        raise ValueError("已匹配解析器但未得到可入库事实")
    return {
        "status": "structured" if rows else "index_only",
        "extractors": [rule.name for rule in matching],
        "resolution": report.counts(),
        **_replace(store, previous_id, ctx.doc_id, rows),
    }
