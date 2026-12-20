"""从仓库根目录运行，参数为要检查的 SQLite 库。只读数据并输出汇总。"""

import hashlib
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from kaoyan.agent.guardrails import detect_kaoyan_intent
from kaoyan.agent.kaoyan_flow import structured_calls
from kaoyan.db import KaoyanStore
from kaoyan.query import KaoyanQuery
from kaoyan.tools import kaoyan as tools

db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
facts = ("directions", "exam_subjects", "plans", "score_lines", "admission_stats")
tables = ("schools", "colleges", "programs", "documents", "data_gaps", *facts)
result = {
    "quick_check": db.execute("pragma quick_check").fetchone()[0],
    "fk_errors": len(db.execute("pragma foreign_key_check").fetchall()),
    "rows": {t: db.execute(f"select count(*) from {t}").fetchone()[0] for t in tables},
    "coverage": [],
    "probes": [],
}
for school, n in db.execute("select school_id,count(*) from programs group by school_id order by 1"):
    for year in (2025, 2026, 2027):
        row = {"school": school, "programs": n, "year": year}
        for key, table, cond in (
            ("subjects", "exam_subjects", "status='known'"),
            ("catalog", "plans", "kind='catalog_total'"),
            ("public_exam", "plans", "kind='public_exam'"),
            ("college_line", "score_lines", "scope='college'"),
        ):
            row[key] = db.execute(
                f"select count(distinct f.program_id) from {table} f join programs p "
                f"on f.program_id=p.id where p.school_id=? and f.year=? and {cond}",
                (school, year),
            ).fetchone()[0]
        result["coverage"].append(row)
result["evidence"] = {}
for table in facts:
    result["evidence"][table] = dict(
        zip(
            ("missing_doc", "no_url", "wrong_year"),
            db.execute(f"""select sum(d.id is null),
            sum(coalesce(nullif(d.page_url,''),nullif(d.attachment_url,'')) is null),
            sum(case when f.year<>d.intake_year then 1 else 0 end)
            from {table} f left join documents d on f.source_doc_id=d.id""").fetchone(),
            strict=True,
        )
    )

# 按列名固定顺序，避免旧库追加列与新建库列顺序不同。排除自增主键。
result["fact_sha256"] = {}
for table in facts:
    columns = sorted(r[1] for r in db.execute(f"pragma table_info({table})") if r[1] != "id")
    rows = db.execute(f"select {','.join(columns)} from {table}")
    encoded = sorted(json.dumps(row, ensure_ascii=False) for row in rows)
    result["fact_sha256"][table] = hashlib.sha256("\n".join(encoded).encode()).hexdigest()


class ReadStore(KaoyanStore):
    def init_schema(self):
        pass

    def _connect(self):
        conn = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn


store = ReadStore(Path(sys.argv[1]).resolve())
with patch.object(tools, "get_query", return_value=KaoyanQuery(store)):
    for question in ("对比中大和华工的085499招生计划", "筛选中大和华工考408的专业", "中大2025年085404初试科目"):
        for name, args in structured_calls(detect_kaoyan_intent(question)):
            data = json.loads(getattr(tools, name).invoke(args))
            programs = data["programs"]
            result["probes"].append(
                {
                    "question": question,
                    "tool": name,
                    "args": args,
                    "count": data["count"],
                    "schools": dict(Counter(p["school"] for p in programs)),
                    "subject_years": sorted(
                        {
                            g["year"]
                            for p in programs
                            for g in p.get("exam_subjects", [])
                            if isinstance(g, dict) and g.get("year")
                        }
                    ),
                }
            )
print(json.dumps(result, ensure_ascii=False, indent=2))
