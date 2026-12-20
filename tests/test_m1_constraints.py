"""Regression probes at the intent → planner → structured tool → export boundary."""

import json
from shutil import copyfile

import pytest

from kaoyan.agent import kaoyan_flow as flow
from kaoyan.agent.guardrails import detect_kaoyan_intent
from kaoyan.db import KaoyanStore
from kaoyan.query import KaoyanQuery
from kaoyan.tools import kaoyan as tools


@pytest.fixture
def query(kaoyan_store, monkeypatch):
    q = KaoyanQuery(kaoyan_store)
    monkeypatch.setattr(tools, "get_query", lambda: q)
    return q


def _invoke(intent):
    calls = flow.structured_calls(intent)
    assert calls
    return [(name, json.loads(getattr(tools, name).invoke(args))) for name, args in calls]


def _export(goal):
    intent = detect_kaoyan_intent(goal)
    assert intent["export"]
    results = [{"tool": name, "output": json.dumps(data)} for name, data in _invoke(intent)]
    rows = []
    flow.export(
        {"intent": intent, "user_goal": goal}, results, lambda _, args: rows.extend(json.loads(args["rows_json"]))
    )
    return rows


def test_empty_program_ids_are_not_an_omitted_constraint(query):
    assert query.find_programs(program_ids=[]) == []
    assert query.compare(program_ids=[])["count"] == 0
    assert json.loads(tools.compare_programs.invoke({"program_ids": ""}))["count"] == 0
    assert json.loads(tools.compare_programs.invoke({"program_ids": " ,， "}))["count"] == 0
    assert json.loads(tools.compare_programs.invoke({}))["count"] == query.compare(program_ids=None)["count"] > 0
    assert query.find_programs(program_ids=["sysu-670-085404"], school="scut") == []


def test_empty_compare_and_export_do_not_expand_to_all_programs(query):
    for _, data in _invoke(detect_kaoyan_intent("对比中大和华工的085499招生计划")):
        assert data["count"] == 0 and not data["programs"] and not data["rows"]
    rows = _export("导出中大和华工的085499招生计划")
    assert all("专业代码" not in row for row in rows)


def test_408_filter_exact_set_in_two_schools(query):
    results = _invoke(detect_kaoyan_intent("筛选中大和华工考408的专业"))
    matches = [p["program_id"] for _, data in results for p in data["programs"]]
    assert len(matches) == 11
    assert set(matches) == {
        "scut-ft-140500",
        "sysu-670-081200",
        "sysu-670-085404",
        "sysu-670-085411-pt",
        "sysu-724-081200",
        "sysu-724-085410",
        "sysu-725-083500",
        "sysu-725-085405",
        "sysu-757-085412",
        "sysu-771-081200",
        "sysu-771-085404",
    }
    for _, data in results:
        for key in ("unknown", "excluded_programs"):
            assert all(p["school"] in {"sysu", "scut"} for p in data[key])


def test_multiple_codes_intersect_schools_and_filter(query):
    results = _invoke(
        {
            "schools": ["sysu", "scut"],
            "codes": ["085404", "085405"],
            "kinds": ["filter"],
            "filters": {"is_408": True},
        }
    )
    assert sorted(p["program_id"] for _, data in results for p in data["programs"]) == [
        "sysu-670-085404",
        "sysu-725-085405",
        "sysu-771-085404",
    ]


@pytest.mark.parametrize("kind", ["filter", "compare", "subjects"])
def test_invalid_college_is_never_dropped(query, kind):
    results = _invoke({"schools": ["sysu"], "colleges": ["不存在的学院"], "kinds": [kind]})
    assert all(data["count"] == 0 for _, data in results)


def test_missing_historical_subjects_have_no_fallback(query):
    results = _invoke(detect_kaoyan_intent("中大2025年085404初试科目"))
    assert {name for name, _ in results} >= {"get_exam_subjects", "search_programs"}
    for name, data in results:
        for p in data["programs"]:
            assert not p["exam_subjects"]
            assert all(d["year"] == 2025 for d in p.get("directions", []))
            if name == "get_exam_subjects":
                assert p["unknown"]
    result = query.search_programs(school="sysu", code="085404", year=2025, is_408=True)
    assert not result["programs"]
    assert {p["program_id"] for p in result["unknown"]} == {"sysu-670-085404", "sysu-771-085404"}


def test_changed_subject_filters_and_exports_requested_year(kaoyan_store, tmp_path, monkeypatch):
    # Change one subject in an isolated copy. The original seed has only a 2027 row for this program.
    db = tmp_path / "changed.db"
    copyfile(kaoyan_store.db_path, db)
    store = KaoyanStore(db)
    pid = "jnu-010-081201"
    with store.transaction() as conn:
        conn.execute(
            """INSERT INTO exam_subjects (program_id, year, slot, code, name, status, extraction_method)
               SELECT program_id, 2026, slot, CASE WHEN slot = 4 THEN '901' ELSE code END,
                      CASE WHEN slot = 4 THEN '自命题' ELSE name END, status, extraction_method
               FROM exam_subjects WHERE program_id=? AND year=2027""",
            (pid,),
        )
    q = KaoyanQuery(store)
    monkeypatch.setattr(tools, "get_query", lambda: q)
    args = {"school": "jnu", "code": "081201"}
    assert q.search_programs(**args, year=2026, is_408=True)["count"] == 0
    assert q.search_programs(**args, year=2026, is_408=False)["count"] == 1
    assert q.search_programs(**args, year=2027, is_408=True)["count"] == 1
    assert q.search_programs(**args, is_408=True)["count"] == 1
    all_groups = q.get_exam_subjects(**args)["programs"][0]["exam_subjects"]
    assert [g["year"] for g in all_groups] == [2027, 2026]
    rows = _export("导出暨大2026年081201初试科目")
    assert len(rows) == 1
    assert "901" in rows[0]["初试科目"] and "408" not in rows[0]["初试科目"]


@pytest.mark.parametrize("goal", ["筛选中大和华工考408的专业并导出Excel", "导出中大和华工考408的专业"])
def test_multi_school_filtered_export_keeps_all_eligible_rows(query, goal):
    rows = _export(goal)
    assert len(rows) == 11
    assert sum(row["学校"] == "中山大学" for row in rows) == 10
    assert sum(row["学校"] == "华南理工大学" for row in rows) == 1
    assert all("408" in row["初试科目"] for row in rows)


def test_narrative_rag_respects_school_set_and_intake_year(query):
    goal = "中大和华工2025年的复试政策有什么要求？"
    intent = {"schools": ["sysu", "scut"], "kinds": ["narrative"], "year": 2025}
    calls = []
    flow.bootstrap({"intent": intent, "user_goal": goal}, lambda name, args: calls.append((name, args)))
    rag = [args for name, args in calls if name == "rag_search"]
    assert sorted((args["school"], args["year"]) for args in rag) == [("scut", 2025), ("sysu", 2025)]


def test_unregistered_side_does_not_constrain_other_school(query):
    intent = detect_kaoyan_intent("广工计算机学院 085404 的复试线和中大比哪个高？")
    assert intent["unresolved_target"]
    assert not intent["colleges"]
    assert any("不能判断高低" in note for note in flow.gap_notes(intent, []))
    for _, output in _invoke(intent):
        assert {p["program_id"] for p in output["programs"]} == {"sysu-670-085404", "sysu-771-085404"}


def test_distinguish_planned_and_admitted_recommendations(query):
    plans = query.plans("scnu-019-081200", 2026)
    assert {(p["label"], p["value"]) for p in plans if p["kind"] == "tm"} == {
        ("目录计划推免人数", 17), ("已招推免人数", 16),
    }


def test_missing_year_never_returns_the_previous_catalog(query):
    for year in (2027, 2026):
        intent = detect_kaoyan_intent(f"中大 {year} 年 085404 招多少人？")
        [(name, data)] = _invoke(intent)
        assert name == "search_programs"
        program = next(p for p in data["programs"] if p["program_id"] == "sysu-670-085404")
        amounts = {f["kind"]: f["value"] for f in program["plans"]}
        if year == 2027:
            assert not amounts and not program["notes"] and not program["public_plan"]
        else:
            assert (amounts["catalog_total"], amounts["rules_total"], amounts["tm"], amounts["public_exam"]) == (
                210, 214, 165, 49,
            )


def test_explicit_school_code_pairs_do_not_form_a_cross_product(query):
    intent = detect_kaoyan_intent("对比中大085404和华工085405的招生计划")
    [(_, data)] = _invoke(intent)
    assert {(p["school"], p["code"]) for p in data["programs"]} == {("sysu", "085404"), ("scut", "085405")}
    separate_lists = detect_kaoyan_intent("对比中大和华工的085404和085405招生计划")
    [(_, data)] = _invoke(separate_lists)
    assert {(p["school"], p["code"]) for p in data["programs"]} == {
        (school, code) for school in ("sysu", "scut") for code in ("085404", "085405")
    }
