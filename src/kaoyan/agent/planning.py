"""Bounded, deterministic comparisons over named admission cycles.

Every predicate is evaluated on one (program, year) record. A missing year or
conflicting source cannot be rescued by a value from another year or school.
"""

from __future__ import annotations

import json
import re
from typing import Any

from kaoyan.config import get_settings
from kaoyan.query import KaoyanQuery
from kaoyan.schools import FOUR_SCHOOLS

Row = dict[str, Any]
_MAX_YEARS = 5
_MAX_ROWS = 200
_YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
_RANGE = re.compile(r"(20\d\d)年?(?:到|至|[-—~～–])(20\d\d)")
_REGIONS = (
    "北京 上海 天津 重庆 河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南 "
    "广东 海南 四川 贵州 云南 陕西 甘肃 青海 台湾 内蒙古 广西 西藏 宁夏 新疆 香港 澳门"
).split()
_BOUNDS = {
    "max": ("不超过|不高于|至多|小于等于|低于等于|≤|<=", "低于|小于|少于|<"),
    "min": ("不少于|不低于|至少|大于等于|高于等于|≥|>=", "高于|大于|超过|多于|>"),
}
_LABEL = {"score": "复试线", "subjects": "初试科目", "public_plan": "统招人数", "catalog_total": "目录计划"}


def _bounds(text: str, metric: str, prefix: str) -> dict:
    result = {}
    for edge, operators in _BOUNDS.items():
        for strict, pattern in enumerate(operators):
            for match in re.finditer(
                f"(?:{prefix})(?:总分|人数|计划|名额|均|都|要|在|为|需|数)*(?:{pattern})([0-9]+)", text
            ):
                key = f"{edge}_{metric}"
                value = int(match[1]) + (strict if edge == "min" else -strict)
                result[key] = (max if edge == "min" else min)(result.get(key, value), value)
    return result


def scoped_schools(text: str, intent: Row, q: KaoyanQuery, notes: list[str]) -> list[str]:
    if not intent.get("schools") and re.search(r"大学|清华|北大|广工|深大|广外|川大", text) and "四校" not in text:
        notes.append("未识别到所指院校，请提供已收录的学校名称。")
        return []
    requested = intent.get("schools") or list(q.schools)
    regions = [r for r in _REGIONS if r in text]
    if not regions:
        return [sid for sid in requested if sid in q.schools]
    # Legacy school records predate province metadata. New records must opt in.
    provinces = {sid: "广东" for sid in FOUR_SCHOOLS}
    path = get_settings().kaoyan_data_path / "sources.json"
    if path.exists():
        for row in json.loads(path.read_text(encoding="utf-8-sig"))["schools"]:
            if row.get("province"):
                provinces[row["id"]] = row["province"].removesuffix("省").removesuffix("市")
    missing = [r for r in regions if not any(provinces.get(sid) == r for sid in q.schools)]
    if missing:
        notes.append("尚未覆盖" + "、".join(missing) + "，仅能比较已收录院校。")
    return [sid for sid in requested if sid in q.schools and provinces.get(sid) in regions]


def scoped_colleges(intent: Row) -> list[str]:
    # “按学院线” expresses a score scope, not a college name.
    colleges = []
    for name in intent.get("colleges") or []:
        core = name.removesuffix("学院")
        for region in _REGIONS:
            core = core.replace(region, "")
        core = re.sub(
            r"^(?:年|省|地区|高校|的|按|普通|对比|筛选|比较|以|仅|看|各|只|均|都|采用|其中|要求|限定|学校)+", "", core
        )
        if core:
            colleges.append(core + "学院")
    return colleges


def plan_complex(goal: str, intent: Row, q: KaoyanQuery) -> Row | None:
    if intent.get("privacy") or (not intent.get("is_kaoyan", True) and not re.search("学院线|院线|校线", goal)):
        return None
    text = re.sub(r"\s+", "", goal).replace("＜", "<").replace("＞", ">")
    years = sorted({int(y) for y in _YEAR.findall(goal)})
    relative = re.search(r"(?:近|最近|过去)[一二两三四五六七八九十0-9]+[年届]", text)
    policy = bool(
        re.search(
            "政策|复试要求|复试办法|调剂|报考条件|复试细则|学费|学制|加试|住宿|奖学金|复试形式|复试流程|复试内容", text
        )
    )
    kinds = set(intent.get("kinds", []))
    scores = _bounds(text, "score", "复试线|分数线|院线|校线|学院线|基本线|专业线")
    public = _bounds(text, "public_plan", "统招|统考|公开招考")
    has_region = any(region in text for region in _REGIONS)
    if not (
        len(years) > 1
        or relative
        or scores
        or public
        or (policy and kinds & {"filter", "compare", "score_line", "subjects", "plan"})
        or (has_region and ("filter" in kinds or "408" in text))
    ):
        return None

    questions, notes = [], []
    for first, last in _RANGE.findall(text):
        if first > last:
            questions.append("起始招生年晚于结束年，请明确起止年份。")
        years = sorted(set(years).union(range(int(first), int(last) + 1)))
    if not years and intent.get("year") and not relative:
        years = [intent["year"]]
    if not years or (relative and len(years) < 2):
        questions.append("请明确招生年度或起止年份，例如 2025 至 2027 年。")
    if len(years) > _MAX_YEARS:
        questions.append(f"每次最多比较 {_MAX_YEARS} 个招生年度，请缩小范围。")
    college = bool(re.search("学院(?:复试)?(?:分数)?线|院线", text))
    school = bool(re.search("学校(?:复试)?(?:基本)?(?:分数)?线|校线|校级线|学校基本要求", text))
    if "专业线" in text or "国家线" in text or "专项线" in text:
        questions.append("当前比较只支持普通学院线或学校基本线，请确认可用口径。")
    elif (scores and not (college or school)) or (college and school):
        questions.append("请指定复试线口径，选择学院线或学校基本线。")
    elif not school and not college and ("score_line" in kinds or "复试线" in text):
        notes.append("对比表按普通学院线展示，缺失时不借用校线。")
    if len(years) > 1 and re.search("任一|任意|至少一年|其中一年|平均", text):
        questions.append("当前只支持各年均满足条件，请确认是否按此比较。")
    if intent.get("unresolved_target"):
        questions.append("部分比较对象未识别，请核对学校和学院。")

    filters = {**(intent.get("filters") or {}), **scores, **public}
    if "exclude_subject" in filters:
        questions.append("复杂比较目前仅支持按 408 筛选初试科目，请确认条件。")
    if re.search(r"(?<!\d)408(?!\d)", text) and not re.search("考不考|是否考|是否含", text):
        filters["is_408"] = not bool(re.search(r"不(?:用|需要)?(?:考|含)408", text))
    else:
        filters.pop("is_408", None)
    for degree, other in (("学硕", "专硕"), ("专硕", "学硕")):
        if degree in text and other not in text:
            filters["degree_type"] = degree
    if "非全" in text or "全日制" in text:
        filters["study_mode"] = "非全日制" if "非全" in text else "全日制"
    for metric in ("score", "public_plan"):
        if filters.get(f"min_{metric}", 0) > filters.get(f"max_{metric}", float("inf")):
            questions.append(f"{_LABEL[metric]}上下限冲突，请核对范围。")

    schools = scoped_schools(text, intent, q, notes)
    if not schools and not any("覆盖" in n or "未识别" in n for n in notes):
        notes.append("指定院校或地区不在当前覆盖范围。")
    codes = list(dict.fromkeys([*(intent.get("codes") or []), *(intent.get("prefixes") or [])]))
    if not codes:
        for keyword in ("人工智能", "软件工程", "电子信息", "网络空间安全", "计算机技术"):
            if re.search(keyword + "(?!学院)", text):
                filters["name"] = keyword
                break
    colleges = scoped_colleges(intent)
    metrics = []
    if scores or college or school or "score_line" in kinds or "复试线" in text:
        metrics.append("score")
    if "subjects" in kinds or re.search(r"(?<!\d)408(?!\d)", text):
        metrics.append("subjects")
    if public or "统招" in text or "min_public_plan" in filters:
        metrics.append("public_plan")
    if "目录" in text or ("plan" in kinds and "public_plan" not in metrics):
        metrics.append("catalog_total")
    policy_only = policy and not metrics and not filters
    steps = (
        ["核对招生年度"] if policy_only else ["核对招生年度和复试线口径", "按学校和专业限定候选", "逐年检查条件和来源"]
    )
    if policy:
        steps.append("检索候选院校的政策原文")
    return {
        "years": years,
        "schools": schools,
        "codes": codes,
        "colleges": colleges,
        "pairs": intent.get("school_code_pairs") or [],
        "policy": policy,
        "policy_only": policy_only,
        "filters": filters,
        "line_scope": "school_baseline" if school else "college",
        "metrics": [] if policy_only else metrics or list(_LABEL),
        "clarifications": questions,
        "notes": notes,
        "steps": steps,
    }


def _annual(plan: Row, facts: Row, year: int, docs: Row) -> tuple[Row, bool]:
    sources, reasons = [], []
    filters = plan["filters"]
    result = {"year": year, "sources": sources, "reasons": reasons}
    lines = [x for x in facts["score_lines"] if x["scope"] == plan["line_scope"]]
    groups = facts["exam_subjects"]
    subjects = [x for x in groups if x["status"] == "known"]
    totals = [
        x for x in facts["plans"] if x["kind"] == "catalog_total" and not x["pool_scope"] and not x["upper_bound"]
    ]
    public = KaoyanQuery.public_plan_basis(facts["public_plan"])
    exact = [x for x in public if not x["lower_bound"]]
    failed = False
    for metric, rows, field in (
        ("score", lines, "total"),
        ("subjects", subjects, "codes"),
        ("public_plan", exact, "value"),
        ("catalog_total", totals, "value"),
    ):
        values = {r[field] for r in rows if r["year"] == year and r.get(field) is not None}
        valid = len(values) == 1
        for r in rows:
            refs = r["sources"] if metric == "public_plan" else [r["source"]]
            if (
                r["year"] != year
                or not refs
                or any(
                    not src
                    or src.get("year") != year
                    or (doc := docs.get(src.get("doc_id"))) is None
                    or doc["school_id"] != facts["school"]
                    or doc["status"] != "active"
                    or doc.get("contains_personal_data")
                    for src in refs
                )
            ):
                valid = False
                continue
            for src in refs:
                sources.append({**src, "metric": metric, "value": r.get(field)})
        result[metric] = next(iter(values)) if valid else None
        if metric == "public_plan":
            result["public_plan_basis"] = (rows[0]["formula"] or rows[0]["label"]) if valid else None
        if metric not in plan["metrics"]:
            continue
        if not valid:
            reason = "来源冲突" if len(values) > 1 else "缺少可核实的精确值"
            if metric == "public_plan" and public and not exact:
                reason = "仅有下限"
            if metric == "subjects" and any(x["status"] == "no_exam" for x in groups):
                reason = "不设初试"
                failed |= "is_408" in filters
            reasons.append(_LABEL[metric] + reason)
        elif metric == "subjects":
            if "is_408" in filters:
                failed |= ("408" in result[metric].split("/")) != filters["is_408"]
        else:
            failed |= result[metric] < filters.get(f"min_{metric}", 0)
            failed |= result[metric] > filters.get(f"max_{metric}", float("inf"))
    return result, failed


def execute_plan(plan: Row, q: KaoyanQuery) -> Row:
    out = {
        "matches": [],
        "unknown": [],
        "excluded": 0,
        "notes": list(plan["notes"]),
        "clarifications": list(plan["clarifications"]),
    }
    if out["clarifications"] or not plan["schools"] or plan.get("policy_only"):
        return out
    filters = plan["filters"]
    pairs = {tuple(pair) for pair in plan["pairs"]}
    rows = []
    for row in q.find_programs(degree_type=filters.get("degree_type"), study_mode=filters.get("study_mode")):
        if row["school_id"] not in plan["schools"] or filters.get("name", "") not in row["name"]:
            continue
        if pairs and (row["school_id"], row["code"]) not in pairs:
            continue
        if plan["codes"] and not any(row["code"].startswith(code) for code in plan["codes"]):
            continue
        if plan["colleges"] and not any(q._college_matches(row, c) for c in plan["colleges"]):
            continue
        rows.append(row)
    if len(rows) * len(plan["years"]) > _MAX_ROWS:
        out["clarifications"].append("候选过多，请缩小学校、专业或年份范围。")
        return out
    for row in rows:
        program = {**q.brief(row), "years": [], "reasons": []}
        for year in plan["years"]:
            annual, failed = _annual(plan, q.program_facts(row, year), year, q.docs)
            if failed:
                out["excluded"] += 1
                break
            program["years"].append(annual)
            program["reasons"].extend(f"{year} 年{reason}" for reason in annual["reasons"])
        else:
            out["unknown" if program["reasons"] else "matches"].append(program)
    return out
