import json

import pytest

from kaoyan.agent.guardrails import detect_kaoyan_intent
from kaoyan.config import Settings, get_settings
from kaoyan.ingest.chunking import TextChunk
from kaoyan.normalize import find_schools, resolve_school
from kaoyan.rag.query_expand import expand_queries, infer_school
from kaoyan.rag.store import DocumentStore
from kaoyan.render import schools_mentioned
from kaoyan.schools import FOUR_SCHOOLS, school_aliases

FIFTH = {"id": "xdu", "name": "星岛大学", "short": "星大", "aliases": ["星岛大", "XDU"]}


def write_schools(path, schools):
    (path / "sources.json").write_text(json.dumps({"schools": schools}, ensure_ascii=False), encoding="utf-8")


def test_fifth_school_routing_and_reload(tmp_path, monkeypatch):
    current = [{"id": sid, "name": names[0]} for sid, names in school_aliases().items()]
    write_schools(tmp_path, current)
    monkeypatch.setattr(get_settings(), "kaoyan_data_dir", str(tmp_path))
    assert resolve_school("星大") is None
    write_schools(tmp_path, [*current, FIFTH])
    assert resolve_school("星大") == "xdu"
    assert find_schools("中大与XDU的计算机学院") == ["sysu", "xdu"]
    assert find_schools("AXDUX") == []
    assert schools_mentioned("星岛大、华工") == {"xdu", "scut"}
    intent = detect_kaoyan_intent("星岛大计算机学院085404的复试线")
    assert intent["schools"] == ["xdu"] and intent["colleges"] == ["计算机学院"]
    assert intent["is_kaoyan"] and "score_line" in intent["kinds"]
    assert detect_kaoyan_intent("四校085404复试线")["schools"] == list(FOUR_SCHOOLS)
    assert infer_school("星大复试线") == "xdu"
    assert "星岛大学" in expand_queries("星岛大复试线")[1]


def test_explicit_store_uses_its_own_registry(tmp_path):
    write_schools(tmp_path, [FIFTH, {"id": "sysu", "name": "中山大学"}])
    store = DocumentStore(
        Settings(kaoyan_data_dir=str(tmp_path), kaoyan_chroma_dir=str(tmp_path / "index"), embedding_base_url="")
    )
    store.upsert_chunks(
        [
            TextChunk(f"{school}-{i}", "/test", 1, text, f"{school}.txt", school=school)
            for i, (school, text) in enumerate(
                [
                    ("xdu", "复试分数线"),
                    ("sysu", "复试分数线"),
                    ("sysu", "入学指南"),
                    ("sysu", "调剂政策"),
                    ("sysu", "考试科目"),
                ]
            )
        ]
    )
    for hits in [store.search("星大复试线"), store.search("复试分数线", school="星岛大")]:
        assert [h.metadata["school"] for h in hits] == ["xdu"]


def test_ambiguous_alias_rejected(tmp_path):
    write_schools(tmp_path, [FIFTH, {"id": "other", "name": "另一大学", "short": "星大"}])
    with pytest.raises(ValueError, match="别名冲突"):
        school_aliases(tmp_path)


@pytest.mark.parametrize("words", ["哪个学院", "分别是哪个学院", "两个学院", "几个学院", "那个是哪个学院"])
def test_generic_college_not_a_filter(words):
    assert not detect_kaoyan_intent(f"暨大{words}的复试线")["colleges"]


def test_college_conjunction_keeps_both_names():
    assert detect_kaoyan_intent("暨大信息学院和智能学院的统考计划")["colleges"] == ["信息学院", "智能学院"]


def test_export_with_subject_constraint():
    filtered = detect_kaoyan_intent("导出中大和华工考408的专业")
    assert "filter" in filtered["kinds"] and filtered["filters"] == {"is_408": True}
    plain = detect_kaoyan_intent("导出中大和华工的初试科目")
    assert plain["export"] and "filter" not in plain["kinds"]


def test_registered_fifth_school_api(tmp_path, monkeypatch, kaoyan_store):
    from shutil import copyfile

    from fastapi.testclient import TestClient

    from kaoyan.api import create_app
    from kaoyan.api.routes_kaoyan import kaoyan_query
    from kaoyan.db import KaoyanStore
    from kaoyan.query import KaoyanQuery

    current = [{"id": sid, "name": names[0]} for sid, names in school_aliases().items()]
    write_schools(tmp_path, [*current, FIFTH])
    monkeypatch.setattr(get_settings(), "kaoyan_data_dir", str(tmp_path))
    store = KaoyanStore(copyfile(kaoyan_store.db_path, tmp_path / "five.db"))
    with store.transaction() as conn:
        conn.execute("INSERT INTO schools (id, name, short_name) VALUES ('xdu','星岛大学','星大')")
        conn.execute("INSERT INTO colleges (id, school_id, name) VALUES ('xdu-cs','xdu','计算机学院')")
        conn.execute(
            """INSERT INTO programs (id,school_id,college_id,code,name,study_mode)
               VALUES ('xdu-cs-085404','xdu','xdu-cs','085404','计算机技术','全日制')"""
        )
    app = create_app()
    app.dependency_overrides[kaoyan_query] = lambda: KaoyanQuery(store)
    with TestClient(app) as client:
        response = client.get("/v1/programs", params={"school": "星岛大", "code": "085404"})
    assert response.status_code == 200
    assert [p["program_id"] for p in response.json()["programs"]] == ["xdu-cs-085404"]
