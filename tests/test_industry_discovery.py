"""Offline coverage for official-site search, dated evidence and published corrections."""
import hashlib
import json

import pytest

from virt_report import industry, industry_auto as auto, industry_discovery as web, industry_watch as watch
from virt_report.config import Config, Storage


START, END = industry.week_dates("2026-W48")
PROOF = "本次调整将于2026年11月26日起分批生效"
BODY = ("发布日期：2026-10-26\n指定 GPU 云服务器的宿主机出现硬件故障后，"
        "客户可以授权立即执行维护或预约维护时间。\n" + PROOF + "。\n通知送达后满 48 小时仍未处理时，平台将自动重新部署。")


def test_official_api_contract_and_no_credential_on_redirect(monkeypatch):
    calls = []

    class Response:
        status_code = 200

        def json(self):
            return {"results": [{"url": "https://docs.example/", "title": "发布"}], "content": "原文"}

    def post(url, **kwargs):
        calls.append((url, kwargs))
        assert kwargs["allow_redirects"] is False
        assert kwargs["headers"]["Authorization"] == "Bearer unit-test"
        return Response()

    monkeypatch.setattr(web.requests, "post", post)
    api = web.WebTools("unit-test")
    assert api.search("关键词")[0]["title"] == "发布"
    assert api.fetch("https://docs.example/") == "原文"
    assert [(u, k["json"]) for u, k in calls] == [
        ("https://api.deepseek.com/v1/tools/search", {"query": "关键词", "count": web.RESULTS_PER_QUERY, "need_content": True}),
        ("https://api.deepseek.com/v1/tools/fetch", {"url": "https://docs.example/"})]
    Response.status_code = 302
    with pytest.raises(web.ToolError, match="302"):
        api.search("关键词")
    assert len(calls) == 3


def test_only_official_originals_prove_the_date_not_index_or_snippet():
    desk = web.DESKS[-1]
    base = "https://" + desk.host + "/docs/ecs/"
    calls = []

    class Client:
        key = "test"

        def search(self, query):
            calls.append(query)
            return [dict(title="GPU 云服务器维护", url=u, snippet=BODY, summary=BODY, content=text,
                         date="2026-11-26T00:00:00Z") for u, text in (
                (base + "change", ""), (base + "manual", "最近更新时间：2026-11-26\n" + "GPU 云服务器配置手册" * 12),
                (base.replace(desk.host, desk.host + ".invalid") + "fake", BODY),
                (base.replace("https://", "https://user@") + "fake", BODY),
                (base.replace("/docs/ecs/", "/community/") + "fake", BODY))]

        def fetch(self, url):
            calls.append(url)
            assert url == base + "change"
            return BODY

    statuses, rows = web.discover(Client(), START, END, desks=(desk,))
    event, = rows
    assert len(statuses[0]["queries"]) == 3 and statuses[0]["fetch_calls"] == 1
    assert any("after:2026-11-22" in q and "before:2026-11-30" in q for q in calls)
    assert any("生效" in q and "after:" not in q for q in calls)
    assert (event["date"], event["date_basis"], event["source_date"]) == ("2026-11-26", "生效日", "2026-10-26")
    assert watch.verified_day(event) == event["date"] and watch.citation(event)["date"] == "2026-10-26"
    p = dict(date=event["date"], title="维护策略", event="gpu-maintenance", refs=["a"],
             paragraphs=[dict(text="维护策略分批生效。", evidence=[dict(ref="a", quote=PROOF)])])
    result, sources, _ = auto._verified_point(p, {"a": event})
    assert result["date"] == "2026-11-26" and sources["a"]["date"] == "2026-10-26"
    assert not watch.verified_day(dict(event, excerpt="日期依据已丢失"))
    assert watch.citation(dict(event, source_date=None))["date_kind"] == "生效日"
    assert not web.originals("GPU 维护", BODY.replace("11月26日", "11月30日"), base, START, END)


def test_failure_budget_and_free_mode(monkeypatch):
    calls = []

    class Denied:
        key = "test"

        def search(self, query):
            calls.append(query)
            raise web.ToolError("search", 402)

    statuses, rows = web.discover(Denied(), START, END)
    assert len(calls) == 1 and not rows and all(s["status"] == "failed" for s in statuses)
    statuses, rows = web.discover(web.WebTools(None), START, END)
    assert not rows and all(not s["queries"] for s in statuses)
    monkeypatch.setattr(web, "FETCH_LIMIT", 1)

    class EmptyPages:
        key = "test"

        def search(self, query):
            return [dict(url=f"https://docs.volcengine.com/docs/ecs/doc{i}", title="GPU 维护",
                         summary=BODY, content="") for i in range(4)]

        def fetch(self, url):
            raise web.ToolError("fetch", 404)

    statuses, rows = web.discover(EmptyPages(), START, END, desks=(web.DESKS[-1],))
    assert not rows and statuses[0]["fetch_calls"] == 1 and statuses[0]["status"] == "partial"


def test_tencent_changelog_isolates_each_release_from_the_document_update():
    src = next(s for s in watch.SOURCES if s.kind == "api-history")
    doc = """<div id="docArticleContent"><div>最近更新时间：2026-11-30</div>
    <h2>第 42 次发布</h2><p>发布时间：2026-11-30 01:02:30</p><p>另一周的变更。</p>
    <h2>第 41 次发布</h2><div>发布时间：2026-11-26 01:05:30</div>
    <p>修改接口：CreatePreCacheImageTask 增加 IdleTTL，DescribePreCacheImageTask 返回 ExpireTime。</p></div>"""
    item, = watch.research("2026-W48", [], sources=[src], fetch=lambda *_: doc.encode())["candidates"]
    assert item["date"] == item["source_date"] == "2026-11-26"
    assert item["title"].endswith("第 41 次发布") and "另一周" not in item["excerpt"]


def test_only_new_effective_milestone_on_a_previous_url_is_eligible(monkeypatch):
    u = "https://docs.volcengine.com/docs/ecs/notice"
    row, = web.originals("GPU 云服务器维护", BODY, u, START, END)
    row.update(url=u, id="notice", publisher="火山引擎")
    monkeypatch.setattr(web, "discover", lambda *args: ([], [row]))
    def previously(date):
        prior = dict(week="2026-W47", sources=[dict(url=u)],
                     points=[dict(title="公告", event="advance-notice", date=date, refs=[dict(url=u)])])
        result, = watch.research("2026-W48", [prior], web.WebTools(None), sources=[])["candidates"]
        return result["previously_cited_url"]
    assert not previously("2026-10-26")
    assert previously("2026-11-26")


def test_bounded_evidence_pool_keeps_sources_from_both_channels():
    rows = [dict(id=str(i), score=4, publisher="RSS") for i in range(25)]
    rows.append(dict(id="new", score=2, publisher="搜索"))
    result = watch.evidence_pool(rows)
    assert len(result) == 24 and "new" in result


def test_search_syntax_stays_within_api_limit_over_new_year_and_has_official_paths():
    for desk in web.DESKS:
        for q in web.queries(desk, *industry.week_dates("2025-W01")):
            assert 1 <= len(q) <= 128
    assert web.DESKS[0].accepts("https://www.aliyun.com/notice/123")
    assert not web.DESKS[1].accepts("https://cloud.tencent.com/developer/article/123")
    assert watch._score("新增地域", "首次支持八卡裸金属实例，节点内保留全互联。")
    assert not watch._score("新增地域", "原有 GPU 实例规格在该地区开通。")


def test_table_month_is_a_lead_only_verify_linked_rollout_and_date():
    src = watch.Source("火山引擎", "https://docs.volcengine.com/docs/ecs/index", "table")
    url = "https://docs.volcengine.com/docs/ecs/notice"
    index = '<div class="ace-line heading-h2">2026年10月\u200b</div><table><tr><td>1</td><td>指定GPU实例重新部署</td><td><a href="notice">公告</a></td></tr></table>'
    detail = '<title>GPU 云服务器维护</title><div id="doc-viewer-container"><div class="ace-line">' + BODY + '</div></div>'
    item, = watch.research("2026-W48", [], sources=[src], fetch=lambda _, u: (index if u == src.url else detail).encode())["candidates"]
    assert (item["url"], item["date"], item["source_date"]) == (url, "2026-11-26", "2026-10-26")


def test_product_directory_reads_linked_official_articles_not_focused_footer_or_external_links():
    src = watch.Source("阿里云", "https://help.aliyun.com/zh/document_detail/1.html", "notice-directory")
    next_url = src.url.replace("1.html", "2.html")
    pages = {src.url: '<h1>产品动态</h1><a href="https://outside.test/x">下一篇</a><a href="2.html">下一篇：新公告</a>',
             next_url: '<h1>超节点新增裸金属规格</h1><article>联系我们</article><main><p>2026 年 11 月 27 日，新规格正式商用。</p>'
                       '<p>同一节点内的八张卡保留全互联；另外增加更大显存池，支持需要更多加速卡的并行计算任务。</p></main><a href="1.html">上一篇</a>'}
    row, = watch.research("2026-W48", [], sources=[src], fetch=lambda _, u: pages[u].encode())["candidates"]
    assert row["date"] == "2026-11-27" and row["url"] == next_url and "联系我们" not in row["excerpt"]


def test_packaged_correction_only_supersedes_known_original_not_local_edits(tmp_path, monkeypatch):
    monkeypatch.setattr(industry, "BUNDLED", tmp_path / "bundle")
    cfg = Config(storage=Storage(db_path=tmp_path / "data/db"))
    old = dict(week="2026-W48", published_on="2026-11-30", lead="原版", points=[], sources={})
    digest = hashlib.sha256(json.dumps(old, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    revised = dict(old, lead="修订版", supersedes_sha256=digest)
    path = industry.store_dir(cfg) / "published/2026-W48.json"
    industry.write_json(path, old)
    industry.write_json(industry.BUNDLED / path.name, revised)
    assert industry.get(cfg)["lead"] == "修订版" and json.loads(path.read_text()) == old
    industry.write_json(path, dict(old, lead="独立修订"))
    assert industry.get(cfg)["lead"] == "独立修订"
