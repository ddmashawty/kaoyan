"""Exercise LangGraph and API without a model, vector endpoint or live websites."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from kaoyan.agent import nodes, research
from kaoyan.agent.graph import run_agent
from kaoyan.api import create_app
from kaoyan.config import get_settings
from kaoyan.runtime_options import request_options
from kaoyan.tools import kaoyan as ky


@pytest.fixture(autouse=True)
def offline(monkeypatch, kaoyan_store, tmp_path):
    monkeypatch.setattr(ky, "kaoyan_available", lambda: True)
    monkeypatch.setattr(ky, "get_kaoyan_store", lambda: kaoyan_store)
    monkeypatch.setattr(nodes, "get_chat_model", lambda: pytest.fail("unexpected language model request"))
    monkeypatch.setattr(get_settings(), "llm_api_key", "")

    def search(args):
        assert args["school"] == "sysu"
        return json.dumps(
            [
                {
                    "chunk_id": "sysu-078::p1::c1",
                    "page": 1,
                    "text": "复试形式为现场复试。",
                    "metadata": {
                        "school": "sysu",
                        "year": 2026,
                        "doc_id": "sysu-078",
                        "url": kaoyan_store.get_document("sysu-078")["page_url"],
                    },
                }
            ]
        )

    monkeypatch.setattr(research, "rag_search", SimpleNamespace(invoke=search))


def test_clarify_resume_and_isolate():
    sid = str(uuid4())
    first = run_agent("筛选中大085404复试线低于380分、考408且统招超过30人的专业", session_id=sid, persist=False)
    assert first["facts"]["validation"]["mode"] == "clarify" and first["trace"] == []
    assert "口径" in first["answer"] and "年度" in first["answer"]
    other = run_agent("2026年，按学院线", persist=False)
    assert not other["intent"].get("codes")
    result = run_agent("2026年，按学院线", session_id=sid, persist=False)
    assert result["facts"]["constraints"]["years"] == [2026]
    assert [p["program_id"] for p in result["facts"]["comparison"]["matches"]] == ["sysu-670-085404"]


def test_mixed_plan_filters_before_policy():
    result = run_agent("中大和华工2026年考408且统招超过30人、学院线低于380分的085404专业并分析复试形式", persist=False)
    assert [t["tool"] for t in result["trace"]] == ["compare_years", "rag_search"]
    assert result["trace"][1]["args"]["school"] == "sysu"
    assert "379[S" in result["answer"] and "49（" in result["answer"]
    assert "现场复试" in result["answer"] and "[E1]" in result["answer"]
    assert any(p["school"] == "scut" for p in result["facts"]["comparison"]["unknown"])
    assert not any("/tmp/" in str(c) for c in result["citations"])


def test_no_candidates_never_expand():
    r = run_agent("筛选中大2026年学院线低于1分的085404，并说明复试政策", persist=False)
    assert "符合 0" in r["answer"]
    assert all(t["tool"] != "rag_search" for t in r["trace"])
    r = run_agent("清华大学2026年复试政策", persist=False)
    assert not r["trace"] and not r["citations"]


def test_multi_year_unknown_and_export(tmp_path, monkeypatch):
    from kaoyan.tools import export

    monkeypatch.setattr(export, "get_settings", lambda: SimpleNamespace(root=tmp_path, export_path=tmp_path))
    r = run_agent("对比中大085404 2025年和2026年的学院复试线并导出 Excel", persist=False)
    assert "未知" in r["answer"] and "379[S" in r["answer"]
    assert not r["facts"]["comparison"]["matches"]
    from openpyxl import load_workbook

    ws = load_workbook(tmp_path / r["exports"][0]["path"]).active
    assert ws.max_row == 5 and "来源对照" in [c.value for c in ws[1]]


def test_failure_and_budget_do_not_fabricate(monkeypatch):
    def failed(args):
        raise RuntimeError("private details")

    monkeypatch.setattr(research, "rag_search", SimpleNamespace(invoke=failed))
    with request_options(max_tool_calls=1):
        r = run_agent("中大和华工2026年复试政策", persist=False)
    assert len(r["trace"]) == 1 and r["trace"][0]["status"] == "failed"
    assert "预算" in r["answer"] and "未取得" in r["answer"]
    assert "private details" not in str(r)


def test_api_without_key(monkeypatch):
    from kaoyan.api import routes

    monkeypatch.setattr(routes, "run_agent", lambda message, session_id: run_agent(message, session_id, persist=False))
    with TestClient(create_app()) as client:
        r = client.post("/v1/chat", json={"message": "中大2026年计算机学院的复试形式是什么？"})
        assert r.status_code == 200
        assert "现场复试" in r.json()["answer"]
        assert r.json()["facts"]["validation"]["refs"] == ["E1"]


def test_wrong_college_cannot_support_a_policy_answer():
    r = run_agent("中大2026年电子与通信工程学院复试形式是什么？", persist=False)
    assert not r["citations"] and "未取得" in r["answer"]


def test_mixed_query_export_with_budget_of_one():
    with request_options(max_tool_calls=1):
        r = run_agent("导出中大2026年085404学院线低于380分的专业及复试政策", persist=False)
    assert len(r["trace"]) == 1 and not r["exports"]
    assert "预算不足" in r["answer"] and "379[S" in r["answer"]
