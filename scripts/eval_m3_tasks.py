"""Offline graph acceptance checks against a rebuilt four-school snapshot."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if not args.db.is_file() or not (args.index / "chunks.jsonl").is_file():
        parser.error("need a rebuilt database and BM25 index")
    from shutil import copyfile

    with TemporaryDirectory() as tmp:
        db = copyfile(args.db, Path(tmp) / "tasks.db")
        os.environ.update(
            KAOYAN_DB=str(db),
            KAOYAN_CHROMA_DIR=str(args.index.resolve()),
            MEMORY_DB=str(Path(tmp) / "memory.db"),
            LLM_API_KEY="",
            EMBEDDING_BASE_URL="",
        )
        from kaoyan.agent.graph import run_agent

        results = []

        def run(name, question, check, session=None):
            start = perf_counter()
            result = run_agent(question, session_id=session, persist=False)
            elapsed = round((perf_counter() - start) * 1000, 2)
            ok = bool(check(result))
            results.append(
                {
                    "case": name,
                    "question": question,
                    "pass": ok,
                    "ms": elapsed,
                    "tools": [step["tool"] for step in result["trace"]],
                    "sources": sorted(set(c["doc_id"] for c in result["citations"])),
                }
            )

        sid = str(uuid4())
        run(
            "clarify",
            "筛选中大085404复试线低于380分、考408且统招超过30人的专业",
            lambda r: not r["trace"] and "年度" in r["answer"] and "口径" in r["answer"],
            sid,
        )
        run(
            "resume",
            "2026年，按学院线",
            lambda r: [p["program_id"] for p in r["facts"]["comparison"]["matches"]] == ["sysu-670-085404"],
            sid,
        )
        run(
            "candidate_policy",
            "中大和华工2026年考408且统招超过30人、学院线低于380分的085404专业并分析复试形式",
            lambda r: (
                "379[S" in r["answer"]
                and "现场复试" in r["answer"]
                and [t["args"]["school"] for t in r["trace"] if t["tool"] == "rag_search"] == ["sysu"]
            ),
        )
        run(
            "year_gap",
            "对比中大085404在2025至2027年学院复试线",
            lambda r: (
                [
                    y["score"]
                    for p in r["facts"]["comparison"]["unknown"]
                    if p["program_id"] == "sysu-670-085404"
                    for y in p["years"]
                ]
                == [None, 379, None]
            ),
        )
        run("school_line", "华工2026年学校基本线低于320分的085404专业", lambda r: "305[S" in r["answer"])
        run(
            "missing_policy",
            "中大计算机学院2022年复试形式是什么？",
            lambda r: "未取得" in r["answer"] and not r["citations"],
        )
        run("unsupported", "清华大学2026年复试政策", lambda r: not r["trace"] and not r["citations"])
        run(
            "college",
            "中大2026年计算机学院复试成绩如何计算？",
            lambda r: "50%" in r["answer"] and {c["doc_id"] for c in r["citations"]} == {"sysu-078"},
        )
        run(
            "empty",
            "筛选中大2026年学院线低于1分的085404，并说明复试政策",
            lambda r: len(r["trace"]) == 1 and "符合 0" in r["answer"],
        )
        run(
            "lower_bound",
            "筛选暨大085404在2027年统招超过10人的专业",
            lambda r: "仅有下限" in r["answer"] and not r["facts"]["comparison"]["matches"],
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    failed = [r["case"] for r in results if not r["pass"]]
    print(len(results) - len(failed), "/", len(results), "failed", failed)
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
