"""Offline staging acceptance against three university adapter families."""

import json
import shutil
from pathlib import Path

import httpx
import pytest

from kaoyan.collect.crawler import CrawlOptions, Crawler, get_run, import_manual
from kaoyan.collect.http import HostThrottle, PoliteClient
from kaoyan.collect.sites import load_sites
from kaoyan.collect.versions import register_version
from kaoyan.config import Settings
from kaoyan.db import KaoyanStore
from kaoyan.models import Document


@pytest.fixture()
def stage(tmp_path, kaoyan_store):
    db = KaoyanStore(shutil.copyfile(kaoyan_store.db_path, tmp_path / "stage.db"))
    settings = Settings(_env_file=None, kaoyan_data_dir=str(tmp_path), crawl_cache_dir=str(tmp_path / "cache"))
    return db, settings


@pytest.mark.parametrize(
    ("school", "article"),
    [
        ("jnu", "https://yz.jnu.edu.cn/2027/1101/c32995a990001/page.htm"),
        ("sysu", "https://graduate.sysu.edu.cn/zsw/article/99901"),
        ("scnu", "https://yz.scnu.edu.cn/a/20271101/99901.html"),
    ],
)
def test_revisions_are_immutable_and_can_be_rechecked(stage, school, article):
    store, settings = stage
    site = load_sites()[school]
    body = '<p>2027年招生计划</p><a href="/plan.pdf">招生计划.pdf</a>'
    routes = {
        site.lists[0].url: (200, f'<a href="{article}">2027年招生计划</a>'),
        article: (200, body),
    }

    def respond(request):
        status, data = routes.get(str(request.url), (404, ""))
        if request.url.path == "/plan.pdf":
            status, data = attachment
        return httpx.Response(status, content=data)

    def client():
        return PoliteClient(
            user_agent="offline",
            transport=httpx.MockTransport(respond),
            throttle=HostThrottle(3, clock=lambda: 0, sleep=lambda _: None),
        )

    crawler = Crawler(store, settings, client_factory=client)
    opts = CrawlOptions(schools=[school], mode="full", list_pages=1, dry_run=False)
    attachment = (200, b"%PDF-original")
    initial = crawler.run(opts)
    rep = initial["schools"][school]
    assert get_run(store, initial["run_id"])["stats"]["schools"][school]["source"]["adapter"] == site.adapter
    page = rep["registered"][0]["doc_id"]
    pdf = rep["attachments"][0]["doc_id"]
    n = store.count("documents")
    # HTML validator does not validate the bytes at a stable attachment URL.
    routes[article] = (304, "")
    attachment = (200, b"%PDF-replacement")
    rep = crawler.run(opts)["schools"][school]
    assert rep["changed"][0]["parent_doc_id"] == pdf
    latest = rep["changed"][0]["doc_id"]
    original = store.get_document(pdf)
    assert original["status"] == "superseded"
    assert (settings.kaoyan_data_path / original["local_path"]).read_bytes() == b"%PDF-original"
    assert store.get_document(latest)["local_path"].endswith(".pdf")
    assert not crawler.run(opts)["schools"][school]["changed"]
    assert store.count("documents") == n + 1
    attachment = (410, "")
    routes[article] = (200, body.replace("计划", "计划调整"))
    rep = crawler.run(opts)["schools"][school]
    assert rep["removed"][0]["doc_id"] == latest
    assert store.get_document(latest)["status"] == "removed"
    assert rep["changed"][0]["parent_doc_id"] == page
    assert store.get_document(page)["status"] == "superseded"


def test_manual_revision_duplicate_and_revert(stage, tmp_path):
    store, settings = stage
    path = tmp_path / "manual.pdf"

    def upload(content, school="jnu"):
        path.write_bytes(content)
        return import_manual(
            store,
            path,
            school=school,
            title="2027年专业目录",
            settings=settings,
            url="https://yz.jnu.edu.cn/catalog.pdf#viewer",
        )

    first = upload(b"a")
    assert upload(b"a")["status"] == "duplicate"
    assert upload(b"a", "scut")["status"] == "registered"
    second = upload(b"b")
    third = upload(b"a")
    assert first["doc_id"] != third["doc_id"]
    assert store.get_document(third["doc_id"])["parent_doc_id"] == second["doc_id"]
    assert store.get_document(second["doc_id"])["parent_doc_id"] == first["doc_id"]
    with pytest.raises(ValueError, match="current revision"):
        register_version(store, Document(id="stale", school_id="jnu", title="stale", parent_doc_id=first["doc_id"]))
    assert store.get_document("stale") is None


def test_reject_duplicate_source(tmp_path: Path):
    path = tmp_path / "sites.json"
    path.write_text(json.dumps({"sites": [{"school_id": "jnu"}] * 2}))
    with pytest.raises(ValueError, match="duplicate source"):
        load_sites(path)


def test_webforms_scope_and_recheck(stage):
    from kaoyan.collect.adapters.scnu import DRP_COLLEGE, DRP_MODE, DRP_YEAR, ScnuAdapter
    from kaoyan.collect.base import FetchResult
    from kaoyan.collect.crawler import KnownDocs, SchoolReport, guess_intake_year

    assert guess_intake_year("复试工作方案", "2026-09-01") is None
    store, settings = stage
    adapter = ScnuAdapter(load_sites()["scnu"])
    adapter.site.probe["catalog_colleges"] = ["019"]
    crawler = Crawler(store, settings)
    known = KnownDocs(store.query("select * from documents where school_id='scnu'"), adapter)

    def fetch(content):
        report = SchoolReport(school="scnu")
        adapter.fetch_catalog = lambda *_: [FetchResult(url=adapter.catalog_url, status=200, content=content.encode())]
        crawler._scnu_catalog(None, adapter, known, report)
        return report.catalog_pages[0]

    assert fetch("no scope")["status"] == "unconfirmed_scope"
    form = "".join(
        f'<input name="{name}" value="{value}">'
        for name, value in [(DRP_YEAR, "2026"), (DRP_COLLEGE, "019"), (DRP_MODE, "1")]
    )
    first = fetch(form)["doc_id"]
    assert store.get_document(first)["parent_doc_id"] == "scnu-022"
    assert fetch(form)["doc_id"] == first
    second = fetch(form + "updated")["doc_id"]
    assert store.get_document(second)["parent_doc_id"] == first
