"""Independent admission-cycle and evidence constraints for the deterministic planner."""

import json

import pytest

from kaoyan.agent.guardrails import detect_kaoyan_intent
from kaoyan.agent.planning import execute_plan, plan_complex
from kaoyan.query import KaoyanQuery


@pytest.fixture
def q(kaoyan_store):
    return KaoyanQuery(kaoyan_store)


def _plan(q, goal):
    return plan_complex(goal, detect_kaoyan_intent(goal), q)


def test_no_interception_of_simple_queries_or_private_data(q):
    assert _plan(q, "中大085404在2026年的复试线是多少") is None
    assert _plan(q, "导出中大和华工考408的专业") is None
    assert _plan(q, "中大2025到2026年的考生编号") is None


def test_ambiguous_goal_prompts_before_search(q, monkeypatch):
    plan = _plan(q, "筛选广东和四川近三年复试线低于320分、考408、统招人数超过30人的人工智能专硕，并分析最新政策变化。")
    assert plan["policy"]
    assert plan["filters"] == {
        "max_score": 319,
        "min_public_plan": 31,
        "is_408": True,
        "degree_type": "专硕",
        "name": "人工智能",
    }
    assert len(plan["clarifications"]) == 2
    assert "四川" in "".join(plan["notes"])
    monkeypatch.setattr(q, "find_programs", lambda **_: pytest.fail("must clarify first"))
    assert not execute_plan(plan, q)["matches"]


def test_combined_conditions_are_conjunctive_and_sourced(q):
    plan = _plan(q, "筛选中大和华工2026年学院复试线低于380、考408、统招人数超过30的085404专硕并分析政策")
    result = execute_plan(plan, q)
    json.dumps(result)
    [match] = result["matches"]
    assert match["program_id"] == "sysu-670-085404"
    [year] = match["years"]
    assert year["score"] == 379 and year["public_plan"] == 49
    assert "408" in year["subjects"]
    assert {"score", "subjects", "public_plan"} <= {r["metric"] for r in year["sources"]}
    assert all(r["doc_id"] and r["year"] == 2026 for r in year["sources"])
    [unknown] = result["unknown"]
    assert unknown["school"] == "scut" and unknown["years"][0]["score"] is None
    assert unknown["years"][0]["public_plan"] is None
    assert result["excluded"] == 1


def test_threshold_and_college_scope_are_exact(q):
    goal = "2026年广东学院线不高于379、考408的专硕"
    out = execute_plan(_plan(q, goal), q)
    assert any(p["program_id"] == "sysu-670-085404" for p in out["matches"])
    strict = execute_plan(_plan(q, goal.replace("不高于", "低于")), q)
    assert all(p["program_id"] != "sysu-670-085404" for p in strict["matches"])
    unsupported = execute_plan(_plan(q, goal.replace("广东", "四川")), q)
    assert not unsupported["matches"] and not unsupported["unknown"] and unsupported["notes"]


def test_across_years_missing_or_lower_bound_is_unknown(q):
    plan = _plan(q, "对比中大085404的2025年到2027年学院线")
    assert plan["years"] == [2025, 2026, 2027]
    results = execute_plan(plan, q)
    assert not results["matches"]
    annual = next(p["years"] for p in results["unknown"] if p["program_id"] == "sysu-670-085404")
    assert [r["score"] for r in annual] == [None, 379, None]
    bounds = execute_plan(_plan(q, "筛选暨大085404在2027年统招超过10人的专业"), q)
    assert not bounds["matches"] and "仅有下限" in bounds["unknown"][0]["reasons"][0]


def test_school_line_does_not_use_college_line(q):
    plan = _plan(q, "华工2026年学校基本线低于320分的085404专业")
    assert plan["line_scope"] == "school_baseline"
    [match] = execute_plan(plan, q)["matches"]
    assert match["years"][0]["score"] == 305


def test_comparison_budget_and_pairs(q):
    too_many = _plan(q, "对比中大2020年到2027年学院复试线")
    assert execute_plan(too_many, q)["clarifications"]
    plan = _plan(q, "对比中大085404和华工085405在2025至2026年的学院复试线")
    result = execute_plan(plan, q)
    assert {(p["school"], p["code"]) for p in result["matches"] + result["unknown"]} == {
        ("sysu", "085404"),
        ("scut", "085405"),
    }


def test_policy_only_unknown_region_and_scoped_clarification(q, monkeypatch):
    policy = _plan(q, "中大2025至2026年复试政策有什么变化")
    assert policy["policy_only"] and policy["years"] == [2025, 2026]
    unknown = _plan(q, "对比清华大学085404在2025年和2026年的复试线")
    assert unknown["schools"] == [] and unknown["notes"]
    goal = "筛选广东和四川近三年复试线低于320分、考408、统招人数超过30人的人工智能专硕，再分析这些学校最新的复试政策变化，2025至2027年，按学院线"
    plan = _plan(q, goal)
    assert not plan["policy_only"] and not plan["clarifications"] and not plan["colleges"]
    assert plan["years"] == [2025, 2026, 2027] and plan["line_scope"] == "college"
    monkeypatch.setattr(q, "find_programs", lambda **_: pytest.fail("must not scan"))
    assert not execute_plan(policy, q)["matches"]
    assert not execute_plan(unknown, q)["matches"]
