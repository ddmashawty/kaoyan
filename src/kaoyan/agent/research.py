"""Bounded LangGraph path for cross-cycle comparison and policy evidence."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from itertools import product
from uuid import uuid4

from kaoyan.agent.evidence import policy_answer, policy_prompt, select_evidence
from kaoyan.agent.guardrails import detect_kaoyan_intent
from kaoyan.agent.planning import execute_plan, plan_complex, scoped_schools, scoped_colleges
from kaoyan.config import get_settings
from kaoyan.runtime_options import effective_max_tool_calls
from kaoyan.tools import kaoyan as ky
from kaoyan.tools.export import export_excel, export_markdown
from kaoyan.tools.registry import rag_search

_POLICY = re.compile(
    "政策|学费|学制|奖学金|住宿|同等学力|调剂|报考条件|复试(?:资格|要求|流程|安排|形式|细则|办法|内容)|成绩计算|考核方式|加试"
)
_REPLY = re.compile(
    r"^(?:按|就按|选择|用|改成|改为|看|从|年份|招生年|口径|20\d\d|学院线|院线|学校线|校线|学校基本线|普通学院线)"
)
_LABELS = {"subjects": "科目", "public_plan": "统招", "catalog_total": "目录计划", "score": "学院线"}


def resolve_turn(goal, previous):
    """Only a short clarification may resume an unresolved comparison."""
    pending = (previous or {}).get("pending_goal")
    if pending and len(goal) <= 100 and _REPLY.match(goal.strip()) and not detect_kaoyan_intent(goal)["privacy"]:
        goal = pending + "，" + goal
        return goal, detect_kaoyan_intent(goal)
    intent = detect_kaoyan_intent(goal, previous=previous)
    if re.search(
        r"(?:学院线|院线|校线|学校基本线).{0,8}\d+分|(?:广东|四川|四校|学硕|专硕|研究生).{0,12}(?:学费|学制|住宿|报考条件)",
        goal,
    ):
        intent["is_kaoyan"] = True
    return goal, intent


def make_plan(goal, intent):
    if intent.get("privacy"):
        return None
    q = ky.get_query()
    plan = plan_complex(goal, intent, q)
    if plan is None and (
        "narrative" in intent["kinds"]
        or (_POLICY.search(goal) and not set(intent["kinds"]) & {"score_line", "plan", "subjects"})
    ):
        notes = []
        plan = {
            "schools": scoped_schools(goal, intent, q, notes),
            "colleges": scoped_colleges(intent),
            "years": [intent["year"]] if intent["year"] else [],
            "policy": True,
            "policy_only": True,
            "notes": notes,
            "clarifications": [],
            "steps": ["按院校和年度检索政策", "核对官方来源和原文"],
        }
    if plan is None:
        return None
    if plan.get("policy_only") and plan.get("codes", intent["codes"]) and not plan.get("colleges"):
        codes = plan.get("codes") or intent["codes"]
        programs = [p for code in codes for p in q.find_programs(code=code) if p["school_id"] in plan["schools"]]
        plan["candidate_colleges"] = sorted({p["college_id"] for p in programs})
        plan["schools"] = list(dict.fromkeys(p["school_id"] for p in programs))
    if plan.get("policy_only") and not plan["schools"]:
        plan["clarifications"].append("请指定已收录的院校。")
    if plan["clarifications"] and len(goal) <= 600 and plan["schools"]:
        intent["pending_goal"] = goal
    return {**plan, "goal": goal}


def _questions(goal):
    # Keep policy clauses separate from numeric predicates and from one another.
    parts = re.split(r"[，,。；;？?]|以及|并且|同时|还有|和(?=学费|学制|住宿|调剂|复试|报考)", goal)
    specific = [s.strip() for s in parts if _POLICY.search(s)]
    return list(dict.fromkeys(specific or [goal]))


def _retrieve(plan, schools, budget, q):
    topics = _questions(plan["goal"])
    questions = topics[:3]
    years = plan["years"]
    requests = [
        {"query": question, "school": school or "", "year": year or 0, "top_k": min(10, max(5, get_settings().top_k))}
        for question, year, school in product(questions, sorted(years, reverse=True) or [None], schools or [None])
    ]
    warnings = ["一次最多分析三个政策主题，其余主题请分开提问。"] if len(topics) > 3 else []
    if len(requests) > budget:
        warnings.append(f"检索预算不足，{len(requests) - budget} 个子请求未执行。")
    jobs = requests[:budget]

    def search(args):
        output = rag_search.invoke(args)
        return json.loads(output) if output.startswith("[") else []

    pool = ThreadPoolExecutor(max_workers=3)
    try:
        futures = [pool.submit(copy_context().run, search, args) for args in jobs]
        if futures:
            wait(futures, timeout=min(15, get_settings().request_timeout))
        trace = []
        batches = []
        for args, future in zip(jobs, futures, strict=True):
            status = "ok"
            hits = []
            if not future.done():
                status = "timeout"
            elif future.exception():
                status = "failed"
            else:
                hits = future.result()
            trace.append({"tool": "rag_search", "args": args, "status": status, "output": f"{len(hits)} 条候选"})
            if status != "ok":
                warnings.append(f"{args['school']} {args['year'] or ''} 政策检索未完成。")
            batches.append(hits)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    # Interleave the subqueries before enforcing a shared evidence budget.

    docs = q.docs
    if plan.get("colleges"):
        allowed = {p["college_id"] for college in plan["colleges"] for p in q.find_programs(college=college)}
        docs = {key: doc for key, doc in docs.items() if doc.get("college_id") in allowed}
    if plan.get("candidate_colleges"):
        docs = {
            key: doc
            for key, doc in docs.items()
            if doc.get("college_id") in plan["candidate_colleges"]
            or (not doc.get("college_id") and "校级" in (doc.get("college_text") or ""))
        }
    groups = []
    for args, batch in zip(jobs, batches, strict=True):
        selected = select_evidence(
            batch,
            schools=[args["school"]],
            years=[args["year"]] if args["year"] else [],
            docs=docs,
            question=args["query"],
        )
        groups.append(selected)
        if not selected and len(questions) > 1:
            warnings.append(f"{args['school']} {args['year'] or ''} 未找到与“{args['query'][:50]}”匹配的证据。")
    evidence = []
    seen = set()
    for rank in range(6):
        for group in groups:
            if rank >= len(group) or len(evidence) >= 6:
                continue
            item = group[rank]
            key = item["doc_id"], item["text"]
            item["ref"] = f"E{len(evidence) + 1}"
            if key not in seen and len(policy_prompt([*evidence, item])) <= 3200:
                evidence.append(item)
                seen.add(key)
    for school in schools:
        for year in years or [None]:
            if not any(e["school"] == school and (not year or e["year"] == year) for e in evidence):
                warnings.append(f"{q.schools[school]['name']} {year or ''} 未取得可核实的政策原文。")
    return evidence, trace, warnings


def _table(plan, result):
    labels = {**_LABELS, "score": "学校基本线" if plan["line_scope"] == "school_baseline" else "学院线"}
    citations = {}
    rows = []
    for group in ("matches", "unknown"):
        for program in result[group]:
            for annual in program["years"]:
                row = {
                    "判定": "符合" if group == "matches" else "待核实",
                    "学校": program["school_name"],
                    "学院": program["college"],
                    "专业": program["code"] + " " + program["name"],
                    "学习方式": program["study_mode"],
                    "招生年": annual["year"],
                }
                for metric in plan["metrics"]:
                    value = annual[metric]
                    refs = []
                    for source in annual["sources"]:
                        if source["metric"] != metric:
                            continue
                        key = (source["doc_id"], source.get("page"))
                        if key not in citations:
                            citations[key] = {
                                "ref": f"S{len(citations) + 1}",
                                "doc_id": source["doc_id"],
                                "title": source["title"],
                                "page": source.get("page"),
                                "year": annual["year"],
                                "url": source.get("url"),
                                "source_type": "kaoyan_db",
                                "doc_name": source["title"],
                            }
                        refs.append("[" + citations[key]["ref"] + "]")
                    text = str(value) if value is not None and refs else "未知"
                    if metric == "public_plan" and value is not None:
                        text += f"（{annual['public_plan_basis']}）"
                    row[labels[metric]] = text + "".join(dict.fromkeys(refs))
                row["缺失说明"] = "，".join(annual["reasons"])
                rows.append(row)
    return rows, list(citations.values())


def _source_text(source):
    page = f" 第 {source['page']} 页" if source.get("page") else ""
    return f"[{source['ref']}] {source['title']}{page} · {source['doc_id']} · " + (
        source.get("url") or "未记录官方链接"
    )


def run_research(state):
    plan = state["research_plan"]
    q = ky.get_query()
    budget = max(1, min(10, effective_max_tool_calls()))
    only = plan.get("policy_only")
    result = execute_plan(plan, q)
    parts = list(result["notes"])
    trace = []
    citations = []
    exports = []
    table = []
    validation = {"mode": "structured"}
    if result["clarifications"]:
        parts.extend(result["clarifications"])
        validation["mode"] = "clarify"
    else:
        schools = plan["schools"]
        if not only:
            trace.append(
                {
                    "tool": "compare_years",
                    "args": {"years": plan["years"], "schools": schools, "filters": plan["filters"]},
                    "output": f"{len(result['matches'])} 项符合",
                }
            )
            table, citations = _table(plan, result)
            parts.append(
                f"符合 {len(result['matches'])} 个专业，待核实 {len(result['unknown'])} 个，排除 {result['excluded']} 个。"
            )
            if table:
                parts.append(ky.rows_to_markdown("逐年对比", table))
                if len(plan["years"]) > 1:
                    parts.append("按各招生年度均满足条件判断。未知项不计作符合，也不按零计算。")
                parts.append("\n".join(_source_text(s) for s in citations))
            schools = list(dict.fromkeys(p["school"] for p in result["matches"]))
            ids = {p["program_id"] for p in result["matches"]}
            plan = {**plan, "candidate_colleges": sorted({p["college_id"] for p in q.programs if p["id"] in ids})}
        evidence = []
        if plan["policy"] and schools:
            slots = max(0, budget - len(trace) - int(state["intent"]["export"]))
            evidence, calls, warnings = _retrieve(plan, schools, slots, q)
            trace.extend(calls)
            citations.extend(evidence)
            answer, validation = policy_answer("", evidence)
            parts.extend([answer, *warnings])
            if re.search(r"学费.{0,6}(?:多少|几元|多少钱)", plan["goal"]) and not any(
                re.search(r"\d[\d,.]*\s*(?:万?元|万)", e["text"]) for e in evidence if "学费" in e["text"]
            ):
                parts.append("官方资料中未取得可核实的学费金额，请查看对应专业的收费标准附件。")
            if "变化" in plan["goal"] or "最新" in plan["goal"]:
                parts.append("仅展示已收录年度原文，无法据此确认最新修订或政策变化。")
        elif plan["policy"]:
            parts.append("无已确认匹配的院校，未扩大范围检索政策。")
        if state["intent"]["export"] and len(trace) < budget and (table or citations):
            title = "考研信息对比"
            args = {"title": title, "filename": "comparison_" + uuid4().hex[:10]}
            if "markdown" in plan["goal"].lower():
                tool = export_markdown
                args["content"] = "\n\n".join(parts)
            else:
                tool = export_excel
                if only:
                    table = [
                        {
                            "学校": q.schools[c["school"]]["name"],
                            "招生年": c["year"],
                            "原文": c["text"],
                            "来源": _source_text(c),
                        }
                        for c in evidence
                    ]
                for row in [] if only else table:
                    row["来源对照"] = "\n".join(
                        _source_text(c)
                        for c in citations
                        if c["ref"].startswith("S") and any(f"[{c['ref']}]" in str(v) for v in row.values())
                    )
                if plan["policy"] and not only:
                    for row in table:
                        row["政策原文"] = "\n".join(
                            _source_text(c) + " " + c["text"]
                            for c in evidence
                            if c["year"] == row["招生年"] and q.schools[c["school"]]["name"] == row["学校"]
                        )
                args["rows_json"] = json.dumps(table, ensure_ascii=False)
            try:
                payload = json.loads(tool.invoke(args))
                path = payload["path"]
            except (ValueError, OSError, KeyError):
                trace.append({"tool": tool.name, "args": {"title": title}, "status": "failed", "output": "导出失败"})
                parts.append("导出失败，已保留本次查询结果。")
            else:
                trace.append({"tool": tool.name, "args": {"title": title}, "output": path})
                exports.append(payload)
                parts.append("导出文件 " + path)
        elif state["intent"]["export"]:
            parts.append("无可导出结果或调用预算不足，未生成文件。")
    return {
        "final_answer": "\n\n".join(filter(None, parts)),
        "tool_results": trace,
        "citations": citations,
        "exports": exports,
        "iteration": 1,
        "status": "done",
        "reflection": "等待明确查询条件。"
        if result["clarifications"]
        else "按年度检查结构化来源，政策仅展示可核验原文。",
        "facts": {"validation": validation, "comparison": result, "constraints": plan, "calls_used": len(trace)},
    }
