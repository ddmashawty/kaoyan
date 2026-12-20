"""Offline review queue. Staging is mutable, published SQL/index pairs are immutable."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from kaoyan.config import Settings
from kaoyan.db import KaoyanStore
from kaoyan.extract.revision import remove_facts, replace_facts
from kaoyan.extract.run import run_extraction
from kaoyan.index import build_revision_index, revision_path
from kaoyan.models import Document
from kaoyan.privacy import is_personal_file
from kaoyan.publication import current_id, release_root
from kaoyan.seed import seed_kaoyan

_SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates(
 id TEXT PRIMARY KEY, base TEXT, action TEXT NOT NULL, doc_id TEXT, state TEXT NOT NULL,
 report TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP, reviewer TEXT, reason TEXT, reviewed TEXT
);
CREATE TABLE IF NOT EXISTS switches(
 seq INTEGER PRIMARY KEY, target TEXT NOT NULL REFERENCES candidates(id),
 action TEXT NOT NULL, reviewer TEXT NOT NULL, reason TEXT NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _fingerprints(folder: Path) -> dict:
    return {name: _digest(folder / name) for name in ("facts.db", "index/chunks.jsonl")}


class Releases:
    def __init__(self, settings: Settings):
        self.settings = settings.model_copy(update={"embedding_base_url": "", "ocr_backend": "none"})
        self.root = release_root(settings)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.ledger = self.root / "ledger.sqlite"
        with closing(sqlite3.connect(self.ledger)) as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _session(self, write=False):
        with closing(sqlite3.connect(self.ledger, timeout=30)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    def history(self):
        with self._session() as conn:
            return {
                "current": current_id(conn),
                "switches": [dict(r) for r in conn.execute("SELECT * FROM switches ORDER BY seq")],
                "candidates": [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id,base,action,doc_id,state,created,reviewer,reason,reviewed FROM candidates ORDER BY rowid"
                    )
                ],
            }

    @staticmethod
    def _get(conn, key):
        row = conn.execute("SELECT * FROM candidates WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("未知版本")
        return {**dict(row), "report": json.loads(row["report"])}

    def show(self, key):
        with self._session() as conn:
            return self._get(conn, key)

    def inbox(self, school=None):
        """Newest staged versions absent from the active release, plus withdrawal signals."""
        with self._session() as conn:
            base = current_id(conn)
            if not base:
                raise ValueError("请先发布基线")
            serving = KaoyanStore(self.root / base / "facts.db", readonly=True)
            active = {r["id"] for r in serving.query("SELECT id FROM documents WHERE status='active'")}
            staged = KaoyanStore(self.settings.kaoyan_db_path, readonly=True)
            docs = staged.query(
                "SELECT id,school_id,status,parent_doc_id,contains_personal_data FROM documents "
                "WHERE (? IS NULL OR school_id=?) ORDER BY id",
                (school, school),
            )
            parents = {d["id"]: d["parent_doc_id"] for d in docs}
            ancestors = set(parents.values())
            result = []
            for doc in docs:
                key = doc["id"]
                if key in ancestors or doc["contains_personal_data"]:
                    continue
                if doc["status"] == "active" and key not in active:
                    result.append({"action": "update", "doc_id": key, "school": doc["school_id"]})
                elif doc["status"] == "removed":
                    seen = set()
                    while key and key not in active and key not in seen:
                        seen.add(key)
                        key = parents.get(key)
                    if key in active:
                        result.append({"action": "withdraw", "doc_id": key, "school": doc["school_id"]})
            return result

    def _stage_doc(self, doc_id):
        store = KaoyanStore(self.settings.kaoyan_db_path, readonly=True)
        doc = store.get_document(doc_id)
        if not doc or doc["status"] != "active" or store.count("documents", "parent_doc_id=?", (doc_id,)):
            raise ValueError("需要采集库中最新的有效版本")
        if doc["contains_personal_data"] or not doc["sha256"]:
            raise ValueError("名单或无内容指纹的材料不可发布")
        path = revision_path(self.settings, doc)
        if is_personal_file(path, self.settings.kaoyan_data_path):
            raise ValueError("禁止发布名单")
        return doc, path

    def _apply(self, store, action, doc_id):
        if action == "bootstrap":
            seed_kaoyan(store, self.settings.kaoyan_data_path)
            run = run_extraction(store, self.settings)
            failed = [d.doc_id for d in run.docs if d.status == "failed"]
            if failed or run.apply.conflicts:
                raise ValueError(f"基线抽取异常：{failed}，冲突 {len(run.apply.conflicts)}")
            return {
                "status": "baseline",
                "programs": store.count("programs"),
                "data_gaps": store.count("data_gaps"),
                "resolution": run.apply.counts(),
            }
        if action == "withdraw":
            old = store.get_document(doc_id)
            if not old or old["status"] != "active":
                raise ValueError("只能撤回当前有效文档")
            with store.transaction() as conn:
                conn.execute("UPDATE documents SET status='removed' WHERE id=?", (doc_id,))
            return remove_facts(store, doc_id)

        doc, path = self._stage_doc(doc_id)
        if store.get_document(doc_id):
            raise ValueError("文档 ID 已存在，修订必须使用新 ID")
        # An intermediate draft may have been rejected. Resolve the nearest published ancestor.
        parent = doc["parent_doc_id"]
        seen = {doc_id}
        staging = KaoyanStore(self.settings.kaoyan_db_path, readonly=True)
        while parent and not store.get_document(parent):
            ancestor = staging.get_document(parent)
            if not ancestor or parent in seen or ancestor["school_id"] != doc["school_id"]:
                raise ValueError("版本链无效")
            seen.add(parent)
            parent = ancestor["parent_doc_id"]
        if parent:
            previous = store.get_document(parent)
            if previous["status"] == "superseded" or previous["school_id"] != doc["school_id"]:
                raise ValueError("版本分叉或学校不一致")
            if previous["intake_year"] and previous["intake_year"] != doc["intake_year"]:
                raise ValueError("修订不能覆盖其他招生年度，请按新来源登记")
            if previous["contains_personal_data"]:
                raise ValueError("禁止以修订方式发布名单")
        if store.count("documents", "school_id=? AND sha256=? AND status='active'", (doc["school_id"], doc["sha256"])):
            raise ValueError("相同内容已发布")
        with store.transaction() as conn:
            conn.execute("UPDATE documents SET status='superseded' WHERE id=?", (parent,))
            store.insert(conn, "documents", Document(**{**doc, "parent_doc_id": parent}))
        return {
            "previous_id": parent,
            "sha256": doc["sha256"],
            "title": doc["title"],
            "school": doc["school_id"],
            "year": doc["intake_year"],
            "url": doc["attachment_url"] or doc["page_url"],
            **replace_facts(store, self.settings, doc, path, parent),
        }

    def prepare(self, action: str, doc_id: str | None = None):
        if action not in {"bootstrap", "update", "withdraw"} or bool(doc_id) != (action != "bootstrap"):
            raise ValueError("无效操作或文档编号")
        with self._session(write=True) as conn:
            base = current_id(conn)
            if bool(base) != (action != "bootstrap"):
                raise ValueError("请先初始化并审核基线，已有基线不能重复初始化")
            row = conn.execute(
                "SELECT id FROM candidates WHERE base IS ? AND action=? AND doc_id IS ? AND state='pending'",
                (base, action, doc_id),
            ).fetchone()
            if row:
                return self._get(conn, row[0])
            key = uuid4().hex
            folder = self.root / key
            folder.mkdir()
            report = {"parser_version": "m2.1"}
            try:
                path = folder / "facts.db"
                if base:
                    old = self._get(conn, base)["report"]
                    if _fingerprints(self.root / base) != old["files"]:
                        raise ValueError("当前发布文件已损坏")
                    with closing(
                        sqlite3.connect((self.root / base / "facts.db").as_uri() + "?mode=ro", uri=True)
                    ) as src:
                        with closing(sqlite3.connect(path)) as dst:
                            src.backup(dst)
                store = KaoyanStore(path)
                report["facts"] = self._apply(store, action, doc_id)
                if (
                    store.query("PRAGMA foreign_key_check")
                    or store.query_one("PRAGMA quick_check")["quick_check"] != "ok"
                ):
                    raise ValueError("候选库完整性校验失败")
                index = build_revision_index(
                    store,
                    self.settings,
                    folder / "index",
                    doc_id if action == "update" else None,
                    previous=(self.root / base / "index", old["index"]) if base else None,
                )
                report["index"] = index
                if base:
                    retired = doc_id if action == "withdraw" else report["facts"]["previous_id"]
                    lost = set(old["index"]["indexed_ids"]) - set(index["indexed_ids"]) - {retired}
                    if lost:
                        raise ValueError(f"其他已发布文档丢失：{sorted(lost)}")
                if not index["chunks_total"]:
                    raise ValueError("索引为空")
                report["files"] = _fingerprints(folder)
                state = "pending"
            except Exception as exc:
                report["error"] = f"{type(exc).__name__}: {exc}"
                state = "failed"
            conn.execute(
                "INSERT INTO candidates(id,base,action,doc_id,state,report) VALUES(?,?,?,?,?,?)",
                (key, base, action, doc_id, state, json.dumps(report, ensure_ascii=False)),
            )
            return self._get(conn, key)

    def decide(self, key, action, reviewer, reason, *, accept_changes=False):
        if action not in {"approve", "reject", "rollback"} or not reviewer.strip() or not reason.strip():
            raise ValueError("需要审核动作、审核人和理由")
        with self._session(write=True) as conn:
            row = self._get(conn, key)
            current = current_id(conn)
            if action == "rollback":
                if row["state"] != "approved" or current == key:
                    raise ValueError("只能切换到其他已审核版本")
            elif row["state"] != "pending":
                raise ValueError("只能审核待审版本")
            if action == "approve":
                if current != row["base"]:
                    raise ValueError("基线已变更，请拒绝旧候选并重新构建")
                facts = row["report"]["facts"]
                if (
                    facts.get("conflicts") or facts.get("changes") or row["action"] == "withdraw"
                ) and not accept_changes:
                    raise ValueError("请核对差异及冲突并显式确认")
                if row["action"] == "update":
                    doc, _ = self._stage_doc(row["doc_id"])
                    if doc["sha256"] != facts["sha256"]:
                        raise ValueError("采集材料已变更")
            if action != "reject":
                if _fingerprints(self.root / key) != row["report"]["files"]:
                    raise ValueError("发布文件校验失败")
                conn.execute(
                    "INSERT INTO switches(target,action,reviewer,reason) VALUES(?,?,?,?)",
                    (key, action, reviewer, reason),
                )
            if action != "rollback":
                conn.execute(
                    "UPDATE candidates SET state=?,reviewer=?,reason=?,reviewed=CURRENT_TIMESTAMP WHERE id=?",
                    ("approved" if action == "approve" else "rejected", reviewer, reason, key),
                )
            return {"action": action, "id": key, "current": current_id(conn)}
