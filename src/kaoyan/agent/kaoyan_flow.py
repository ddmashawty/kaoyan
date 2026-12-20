"""考研 path of the agent: deterministic tool plan from the intent, reflection without
LLM, and a final answer whose numbers are checked against the tool evidence."""

from __future__ import annotations

import json
from collections.abc import Callable
from itertools import product
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from kaoyan.agent.guardrails import (
    find_unsupported_numbers,
    infer_export_filename,
    strip_unsupported_numbers,
    tool_call_count,
    wants_excel,
)
from kaoyan.agent.prompts import KAOYAN_FINAL_SYSTEM, KAOYAN_RETRY_PROMPT
from kaoyan.config import get_settings
from kaoyan.query import KaoyanQuery
from kaoyan.render import lookup_template, render_placeholders
from kaoyan.tools import kaoyan as ky

RunTool = Callable[[str, dict[str, Any]], None]

_EVIDENCE_BUDGET = 28000
_RAG_SNIPPETS = 6
PRIVACY_NOTICE = "按隐私规则，不能提供名单中的个人信息（姓名、考生编号、个人成绩），只能给统计数字。"
UNSUPPORTED_NOTE = "（注：部分数字在官方资料证据中找不到，已标为“依据不足”。）"
OUT_OF_SCOPE_REPLY = (
    "我只回答已收录院校的计算机类硕士招生的问题，"
    "比如招生计划、复试线、初试科目、推免人数。请换一个考研相关的问题。"
)
UNAVAILABLE_REPLY = (
    "考研结构化库还没建好，暂时答不了。"
    "请先运行 scripts/seed_kaoyan.py 和 scripts/extract_kaoyan.py 建库。"
)


def direct_reply(intent: dict[str, Any]) -> str:
    """Fixed answer for questions that never reach the tools: off-topic, or the 考研 DB is missing."""
    return UNAVAILABLE_REPLY if intent.get("is_kaoyan") else OUT_OF_SCOPE_REPLY


def plan_steps(intent: dict[str, Any]) -> list[str]:
    kinds = set(intent.get("kinds") or [])
    steps = []
    if intent.get("privacy"):
        steps.append("search_programs 只取统计（名单类不输出个人信息）")
    elif "filter" in kinds:
        steps.append(f"search_programs 按条件筛选 {intent.get('filters')}")
    elif kinds & {"compare"} or intent.get("export"):
        steps.append("compare_programs 并列对比")
    else:
        if "score_line" in kinds:
            steps.append("get_score_lines 查复试线（标口径）")
        if "subjects" in kinds:
            steps.append("get_exam_subjects 查初试科目")
        steps.append("search_programs 取计划/备注/来源")
    if "narrative" in kinds:
        steps.append("rag_search 检索官方原文")
    if intent.get("export"):
        steps.append("export_excel 导出（含年份/口径/来源URL/doc_id）")
    steps.append("按证据作答并校验数字")
    return steps[:4]


def _nonempty(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v not in (None, "", 0)}


def structured_calls(intent: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Structured tool calls for iteration 0, derived from the intent only."""
    q = ky.get_query()
    schools = intent.get("schools") or [None]
    codes = (intent.get("codes") or []) + (intent.get("prefixes") or [])
    colleges = intent.get("colleges") or [None]
    targets = intent.get("school_code_pairs") or product(schools, codes or [None])
    scopes = [
        _nonempty(school=school, college=college, code=code)
        for school, code in targets for college in colleges
    ]
    kinds = set(intent.get("kinds") or [])
    year = intent.get("year")
    period = _nonempty(year=year)
    filters = intent.get("filters") or {}
    grouped = intent.get("privacy") or intent.get("export") or kinds & {"filter", "compare"}
    if grouped:
        # One candidate set for the entire filter/comparison, including an explicit empty set.
        if len(scopes) == 1:
            scope = scopes[0]
        else:
            ids = dict.fromkeys(row["id"] for item in scopes for row in q.find_programs(**item))
            scope = {"program_ids": ",".join(ids)}
        if intent.get("privacy"):
            return [("search_programs", {**scope, **period})]
        if "filter" in kinds or filters:
            args = {**scope, **filters, **period}
            if intent.get("export") or "compare" in kinds:
                args["detail"] = True
            return [("search_programs", args)]
        fields: list[str] = []
        if not intent.get("export"):
            if "score_line" in kinds:
                fields.append("score_lines")
            if "plan" in kinds:
                fields += ["plans", "public_plan"]
            if "subjects" in kinds:
                fields.append("subjects")
        return [("compare_programs", {**scope, **period, **_nonempty(fields=",".join(fields))})]

    calls: list[tuple[str, dict[str, Any]]] = []
    for scope in scopes:
        if not scope:
            continue
        args = {**scope, **period}
        if "score_line" in kinds:
            calls.append(("get_score_lines", {**scope, "year": q.resolve_year(year, "score_lines") or 0}))
        if "subjects" in kinds:
            calls.append(("get_exam_subjects", args))
        calls.append(("search_programs", args))
    if intent.get("name_kw"):
        for scope in scopes:
            calls.append(("search_programs", {**scope, **period, "name_kw": intent["name_kw"]}))
    return calls


def needs_rag(intent: dict[str, Any], calls: list[tuple[str, dict[str, Any]]]) -> bool:
    if intent.get("privacy"):
        return False
    return not calls or "narrative" in (intent.get("kinds") or [])


def rag_args(intent: dict[str, Any], goal: str) -> dict[str, Any]:
    schools = intent.get("schools") or []
    return {
        "query": goal,
        "top_k": get_settings().top_k,
        "profile": "kaoyan",
        **_nonempty(year=intent.get("year")),
        **({"school": schools[0]} if len(schools) == 1 else {}),
    }


def _loads(output: Any) -> Any:
    try:
        return json.loads(str(output))
    except json.JSONDecodeError:
        return None


def structured_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in results if r.get("tool") in ky.KAOYAN_TOOL_NAMES]


def has_structured_evidence(results: list[dict[str, Any]]) -> bool:
    for r in structured_results(results):
        data = _loads(r["output"])
        if isinstance(data, dict) and (data.get("programs") or data.get("unknown") or data.get("rows")
                                       or data.get("documents") or data.get("doc_id")):
            return True
    return False


_KIND_METRICS = {
    "score_line": ("score_line",),
    "plan": ("plan", "catalog"),
    "subjects": ("subjects",),
    "compare": ("plan", "catalog", "score_line", "subjects"),
    "filter": ("plan", "catalog", "subjects"),
}


def gap_notes(intent: dict[str, Any], results: list[dict[str, Any]]) -> list[str]:
    notes: list[str] = []
    if intent.get("unresolved_target"):
        notes.append("比较对象中有院校或学院未能识别，仅列已识别学校的数据，不能判断高低。")
    outs = structured_results(results)
    want = intent.get("year")
    if want and outs:
        # The year echoed by a filter is not evidence for that year.
        keys = {"plan": ("plans",), "score_line": ("score_lines", "lines"),
                "subjects": ("exam_subjects", "subjects")}
        programs = [p for r in outs for p in (_loads(r["output"]) or {}).get("programs", [])]
        for kind, columns in keys.items():
            if kind in intent.get("kinds", []) and not any(p.get(c) for p in programs for c in columns):
                label = {"plan": "招生计划", "score_line": "复试线", "subjects": "初试科目"}[kind]
                notes.append(f"结构化库中没有 {want} 年的{label}，请注明未取得，不能用其他年份补齐。")
    if outs and not has_structured_evidence(results):
        notes.append("结构化库中没有匹配的专业。")
    if intent.get("privacy"):
        notes.append("用户在查名单中的个人：" + PRIVACY_NOTICE)
    kinds = set(intent.get("kinds") or [])
    metrics = list(dict.fromkeys(m for k in kinds for m in _KIND_METRICS.get(k, ())))
    try:
        gaps = ky.get_query().data_gaps(
            schools=intent.get("schools") or None,
            codes=intent.get("codes") or None,
            prefixes=intent.get("prefixes") or None,
            year=want,
            metrics=metrics or None,
        )
    except Exception:
        gaps = []
    seen: set[str] = set()
    for gap in gaps:
        text = KaoyanQuery.format_gap(gap)
        if text in seen:
            continue
        seen.add(text)
        notes.append(text)
        if len(notes) >= 10:
            break
    return notes


def _retrieve(intent: dict[str, Any], goal: str, run: RunTool) -> None:
    for school in intent.get("schools") or [None]:
        run("rag_search", rag_args({**intent, "schools": [school] if school else []}, goal))


def bootstrap(state: dict[str, Any], run: RunTool) -> None:
    """Iteration 0: structured tools by intent, rag for narrative questions, export when asked."""
    intent = state["intent"]
    goal = state["user_goal"]
    calls = structured_calls(intent)
    for name, args in calls:
        run(name, args)
    if needs_rag(intent, calls):
        _retrieve(intent, goal, run)


def export(state: dict[str, Any], results: list[dict[str, Any]], run: RunTool) -> None:
    goal = state["user_goal"]
    src = next(
        (r for r in reversed(results) if r["tool"] in {"compare_programs", "search_programs", "get_score_lines"}), None
    )
    rows = ky.export_rows(src["output"]) if src else []
    if src and src["tool"] == "get_score_lines":
        rows = []
    if not rows:
        rows = [{"说明": "官方资料中未取得可导出的结构化数据"}]
    filename = infer_export_filename(goal)
    if filename in {"export_table", "export_report"}:
        codes = (state["intent"].get("codes") or []) + (state["intent"].get("prefixes") or [])
        filename = "kaoyan_" + ("_".join(codes[:3]) if codes else "programs")
    title = f"考研数据导出 {filename}"
    if wants_excel(goal) or "markdown" not in goal.lower():
        run("export_excel", {"title": title, "rows_json": json.dumps(rows, ensure_ascii=False), "filename": filename})
    else:
        run("export_markdown", {"title": title, "content": ky.rows_to_markdown(title, rows), "filename": filename})


def continue_act(state: dict[str, Any], results: list[dict[str, Any]], exports: list[dict[str, Any]], run: RunTool) -> None:
    """Later iterations: export if still missing, otherwise one rag_search fallback."""
    intent = state["intent"]
    if intent.get("export") and not exports:
        export(state, results, run)
    elif tool_call_count(results, "rag_search") == 0:
        _retrieve(intent, state["user_goal"], run)


def _empty_selection(results: list[dict[str, Any]]) -> bool:
    """A valid empty result must not trigger unconstrained document fallback."""
    outputs = [_loads(r["output"]) for r in structured_results(results)]
    return bool(outputs) and all(
        isinstance(out, dict) and out.get("count") == 0 and not out.get("unknown") for out in outputs
    )


def reflect(state: dict[str, Any]) -> dict[str, Any]:
    intent = state.get("intent") or {}
    results = state.get("tool_results") or []
    exports = state.get("exports") or []
    notes = gap_notes(intent, results)
    facts = {**(state.get("facts") or {}), "notes": notes}
    if intent.get("export") and not exports:
        return {"reflection": "要求导出但尚未生成文件。", "should_retry": True,
                "retry_hint": "export_excel", "facts": facts, "status": "reflected"}
    if _empty_selection(results):
        return {"reflection": "约束内没有匹配的专业。", "should_retry": False,
                "retry_hint": "", "facts": facts, "status": "reflected"}
    if has_structured_evidence(results):
        return {"reflection": "已有结构化证据（含 unknown 说明），结束工具循环。", "should_retry": False,
                "retry_hint": "", "facts": facts, "status": "reflected"}
    if tool_call_count(results, "rag_search") == 0 and not intent.get("privacy"):
        hint = "结构化库没有匹配，调用 rag_search 检索官方原文"
        if intent.get("numeric"):
            hint += "；数字题请带学校/专业代码再问，或用 search_programs / get_score_lines 查询"
        return {"reflection": "数字题缺少结构化证据。", "should_retry": True, "retry_hint": hint,
                "facts": facts, "status": "reflected"}
    return {"reflection": "证据已尽，按现有证据作答（缺失处写官方资料中未取得）。", "should_retry": False,
            "retry_hint": "", "facts": facts, "status": "reflected"}


def _evidence_blocks(state: dict[str, Any]) -> tuple[str, str, dict[str, dict[str, Any]]]:
    """(text shown to the model, raw text numbers are validated against, Fk → fact)."""
    results = state.get("tool_results") or []
    outs = structured_results(results)
    per_tool = _EVIDENCE_BUDGET // max(1, len(outs))
    parts = ["【结构化证据】"]
    fact_map: dict[str, dict[str, Any]] = {}
    for r in outs:
        args = json.dumps(r.get("args") or {}, ensure_ascii=False)
        view, _ = ky.llm_view_and_facts(r["tool"], r["output"], per_tool, mapping=fact_map)
        parts.append(f"- {r['tool']}({args}):\n{view}")
    if len(outs) == 0:
        parts.append("（无）")
    rag = [c for c in state.get("citations") or [] if c.get("source_type") != "kaoyan_db"][:_RAG_SNIPPETS]
    if rag:
        parts.append("【检索片段】")
        for c in rag:
            text = (c.get("text") or "").replace("\n", " ")[:500]
            parts.append(f"- ({c.get('doc_name')} p.{c.get('page')}) {text}")
    notes = (state.get("facts") or {}).get("notes") or []
    if notes:
        parts.append("【提示】\n" + "\n".join(f"- {n}" for n in notes))
    exports = state.get("exports") or []
    if exports:
        parts.append("【导出文件】\n" + "\n".join(f"- {e.get('path')}（{e.get('rows', '')} 行）" for e in exports))
    shown = "\n".join(parts)
    raw = "\n".join(
        [state["user_goal"], *(str(r["output"]) for r in outs), *((c.get("text") or "") for c in rag), *notes,
         *(json.dumps(e, ensure_ascii=False) for e in exports)]
    )
    return shown, raw, fact_map


def _retry_problems(validation: dict[str, Any]) -> str:
    bits: list[str] = []
    if validation.get("unsupported"):
        bits.append("证据中没有的数字：" + "、".join(validation["unsupported"]))
    if validation.get("missing"):
        bits.append("不存在的编号：" + "、".join(validation["missing"]))
    if validation.get("misattributed"):
        bits.append("写到别的学校或专业名下的编号：" + "、".join(validation["misattributed"]))
    return "；".join(bits)


def _bind_answer(answer: str, raw: str, fact_map: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    rendered, attr = render_placeholders(answer, fact_map)
    unsupported = find_unsupported_numbers(rendered, raw)
    return rendered, {**attr, "unsupported": unsupported}


def finalize(state: dict[str, Any], llm: Any = None, *, llm_factory: Callable | None = None) -> tuple[str, dict[str, Any]]:
    shown, raw, fact_map = _evidence_blocks(state)
    intent = state.get("intent") or {}
    templated = lookup_template(intent, fact_map)
    empty = {"unsupported": [], "regenerated": False, "stripped": [], "missing": [], "misattributed": []}
    if (_empty_selection(state.get("tool_results") or []) and not intent.get("privacy")
            and not intent.get("export") and "narrative" not in intent.get("kinds", [])):
        return "当前数据范围内没有符合这些条件的专业。", {**empty, "template": True, "fact_map": {}}
    if templated and not intent.get("unresolved_target"):
        validation = {**empty, "template": True, "fact_map": {k: v["fact_id"] for k, v in fact_map.items()}}
        return templated, validation

    if llm is None and llm_factory:
        llm = llm_factory()
    messages = [
        SystemMessage(content=KAOYAN_FINAL_SYSTEM),
        HumanMessage(content=f"用户问题：{state['user_goal']}\n\n{shown}"),
    ]
    answer = str(llm.invoke(messages).content).strip()
    bound, checks = _bind_answer(answer, raw, fact_map)
    validation: dict[str, Any] = {
        **empty,
        **checks,
        "template": False,
        "fact_map": {k: v["fact_id"] for k, v in fact_map.items()},
    }
    problems = validation["unsupported"] or validation["missing"] or validation["misattributed"]
    if problems:
        retry = messages + [
            AIMessage(content=answer),
            HumanMessage(content=KAOYAN_RETRY_PROMPT.format(problems=_retry_problems(validation))),
        ]
        answer = str(llm.invoke(retry).content).strip()
        bound, retry_checks = _bind_answer(answer, raw, fact_map)
        validation["regenerated"] = True
        still = retry_checks["unsupported"] or retry_checks["missing"] or retry_checks["misattributed"]
        if still:
            if retry_checks["unsupported"]:
                validation["stripped"] = list(retry_checks["unsupported"])
                bound = strip_unsupported_numbers(bound, raw).rstrip()
            bound = bound.rstrip() + "\n\n" + UNSUPPORTED_NOTE
    if intent.get("privacy") and "个人信息" not in bound:
        bound = PRIVACY_NOTICE + "\n\n" + bound
    return bound, validation
