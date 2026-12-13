"""Offline coverage for official-site search, dated evidence and published corrections."""
import hashlib
import json
from urllib.parse import urlsplit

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
    desk = next(d for d in web.DESKS if d.publisher == "火山引擎")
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

    desks = [d for d in web.DESKS if d.publisher == "火山引擎"]
    statuses, rows = web.discover(EmptyPages(), START, END, desks=desks)
    assert not rows and statuses[0]["fetch_calls"] == 1 and statuses[0]["status"] == "partial"


def test_dated_original_recovery_uses_all_queries_without_trusting_search_metadata():
    aws = next(d for d in web.DESKS if d.publisher == "AWS")
    root = "https://aws.amazon.com/about-aws/whats-new/2026/11/"
    text = "An EC2 hypervisor now supports migration of a VM with attached local NVMe storage."
    published = "Posted on: November 25, 2026\n" + text
    log = []

    class Tools:
        key = "offline"
        calls = 0

        def search(self, query):
            self.calls += 1
            if self.calls == 1:
                return [dict(url=root + slug, title="EC2 migration", content=body,
                             summary=published, snippet=published, date="2026-11-25")
                        for slug, body in (("complete", ""), ("recover", text),
                                           ("outside", "November 10, 2026\n" + text),
                                           ("unverified", text))]
            return [dict(url=root + "complete?utm_source=test", title="EC2 migration", content=published),
                    dict(url="https://aws.amazon.com.example.org/", title="EC2", content=published)]

        def fetch(self, url):
            log.append(url)
            return published if url.endswith("recover/") else text

    checks, found = web.discover(Tools(), START, END, desks=[aws])
    assert log == [root + "recover/", root + "unverified/"]
    assert {industry.source_identity(c["url"]) for c in found} == {root + "complete", root + "recover"}
    assert all(watch.verified_day(c) == "2026-11-25" for c in found)
    metrics = auto.desk_counts({"sources": checks}, {}, {}, {})["AWS"]["search"]
    assert metrics == dict(hits=8, official_hits=6, official_pages=4, unverified_pages=2,
                           fetch_calls=2, fetch_recovered=1, dated_events=2, off_topic=0)


def test_localized_aws_launch_and_global_page_are_one_sourced_event():
    desk = next(d for d in web.DESKS if d.publisher == "AWS")
    path = "/about-aws/whats-new/2026/11/new-nitro-card/"
    url = "https://aws.amazon.com" + path
    translated = "https://aws.amazon.com/cn" + path + "?tag=ref#1"
    assert desk.accepts(translated)
    assert industry.source_identity(translated) == industry.source_identity(url)
    assert not desk.accepts("https://aws.amazon.com/cn/ec2/instance-types/")
    assert not desk.accepts("https://aws.amazon.com.example.org/cn" + path)
    assert not desk.accepts("https://aws.amazon.com/cn" + path + "../other")

    class Client:
        key = "offline"

        def search(self, query):
            original = ("Select your cookie preferences\nPosted on: Nov 25, 2026\n"
                        "Amazon EC2 now supports live migration with a new Nitro network card.")
            return [dict(url=translated, title="New Nitro card", content=original),
                    dict(url=url, title="New Nitro card", content="")]

    checks, rows = web.discover(Client(), START, END, desks=[desk])
    row, = rows
    assert row["url"] == url and watch.verified_day(row) == "2026-11-25"
    assert checks[0]["official_pages"] == 1 and checks[0]["fetch_calls"] == 0
    assert "cookie" not in row["excerpt"]


def test_aws_revision_refetches_only_missing_permalinks_and_reads_exact_local_day():
    url = "https://aws.amazon.com/about-aws/whats-new/2026/11/edge/"
    prior = [dict(publisher="AWS", url=u) for u in (url, url, "https://aws.amazon.com/ec2/")]
    record = dict(week="2026-W49", start="2026-11-30", end="2026-12-06", candidates=[], sources=[])
    fields = dict(headlineUrl=urlsplit(url).path, headline="EC2 VM recovery preview",
                  postBody="<p>Amazon EC2 virtual machines now support automatic recovery after host failure.</p>",
                  postDateTime="2026-11-29T16:00:00Z")
    other = dict(fields, headlineUrl="/unrelated", postDateTime="2026-11-27T11:20:00Z")
    calls = []

    def fetch(src, link):
        calls.append(link)
        data = {"data": {"items": [{"fields": other}, {"fields": fields}]}}
        return f'<script type="application/json">{json.dumps(data)}</script>'.encode()

    watch._recheck_aws(record, prior, [], fetch)
    watch._recheck_aws(record, prior, [], fetch)
    row, = record["candidates"]
    assert calls == [url] and row["date"] == "2026-11-30"
    assert not watch.exclusion(row, "2026-11-30", "2026-12-06")
    assert "原刊链接复核：匹配 1 条" in watch.review_sheet(record)
    assert "检索" not in watch.review_sheet(record)
    assert watch.exclusion(row, "2026-11-23", "2026-11-29")
    record["candidates"].clear()
    fields["postDateTime"] = "2026-11-29T16:00:00"
    watch._recheck_aws(record, prior, [], fetch)
    assert not record["candidates"] and record["sources"][-1]["status"] == "undated"
    assert "原刊链接复核：匹配 0 条" in watch.review_sheet(record)


def test_partial_copies_of_one_changelog_keep_each_release_once():
    desk = next(d for d in web.DESKS if d.publisher == "腾讯云")
    url = "https://cloud.tencent.com/document/api/213/history"

    class Client:
        key = "offline"
        releases = iter([41, 42, 41])

        def search(self, query):
            n = next(self.releases)
            body = (f"## 第 {n} 次发布\n发布时间：2026-11-26 01:02:30\n"
                    f"镜像预热任务 {n} 支持按实例指定预热目标及有效期，"
                    "优化批量启动场景，支持指定实例类型和并发限制。")
            return [dict(url=url, title="接口变更", content=body)]

        def fetch(self, url):
            pytest.fail("already have the two dated extracts")

    checks, rows = web.discover(Client(), START, END, desks=[desk])
    assert checks[0]["official_pages"] == 1
    assert checks[0]["matched"] == len(rows) == 2
    assert len({watch.publication_identity(row) for row in rows}) == 2
    assert "任务 42" not in rows[0]["excerpt"] and "任务 41" not in rows[1]["excerpt"]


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
    assert len(watch.evidence_pool(rows)) == 26
    result = watch.evidence_pool(rows, limit=24)
    assert len(result) == 24 and "new" in result


def test_search_syntax_stays_within_api_limit_over_new_year_and_has_official_paths():
    for desk in web.DESKS:
        for q in web.queries(desk, *industry.week_dates("2025-W01")):
            assert 1 <= len(q) <= 128
    assert web.DESKS[0].accepts("https://www.aliyun.com/notice/123")
    assert not web.DESKS[1].accepts("https://cloud.tencent.com/developer/article/123")
    assert watch._score("新增地域", "首次支持八卡裸金属实例，节点内保留全互联。")
    assert not watch._score("新增地域", "原有 GPU 实例规格在该地区开通。")


def test_seven_search_desks_and_dated_google_fallback_without_rss():
    weeks = industry.week_dates("2026-W49")
    requests, fetches = [], []
    body = ("## December 02, 2026\nPreview: a high availability controller restarts the VM in a second zone "
            "after an outage and attaches its regional disks.\n## November 25, 2026\nOld unrelated announcement.")
    class Tools:
        key = "test"
        def search(self, query):
            requests.append(query)
            return []
        def fetch(self, url):
            fetches.append(url)
            return body
    statuses, items = web.discover(Tools(), *weeks, need_gce=True)
    assert len(requests) == 21 and fetches == [web.GCE_NOTES]
    assert {s["publisher"] for s in statuses} == {"阿里云", "腾讯云", "华为云", "火山引擎", "AWS", "Azure", "Google Cloud"}
    row, = items
    assert row["url"] == web.GCE_NOTES + "#December_02_2026"
    assert watch.verified_day(row) == "2026-12-02" and "unrelated" not in row["excerpt"]
    for stamp in ("Posted on: Dec 2, 2026", "By a cloud engineer on December 2, 2026", "2 December 2026"):
        assert web.originals("Release", stamp + "\n" + row["excerpt"].split("\n")[1], row["url"], *weeks)
    assert not web.originals("Release", "Last updated December 2, 2026\n" + "Some text. " * 10, row["url"], *weeks)


def test_article_publication_date_wins_even_with_only_rss_text():
    src = next(s for s in watch.SOURCES if s.publisher == "Azure")
    template = ('<rss version="2.0"><channel><item><title>Confidential computing VM</title>'
                '<link>https://techcommunity.microsoft.com/blog/azurecompute/test/1234</link>'
                '<pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate>'
                '<description>A preview of confidential compute deployment on VMs.</description></item></channel></rss>')
    article = ('<script type="application/ld+json">{"@graph":[{"@type":"BlogPosting",'
               '"datePublished":"2026-11-17","dateModified":"2026-12-01"}]}</script>')
    row, = watch.research("2026-W49", [], sources=[src],
                          fetch=lambda _, u: (template if u == src.url else article).encode())["candidates"]
    assert row["evidence"] == "订阅摘要" and row["feed_date"] == "2026-12-01"
    assert watch.verified_day(row) == "2026-11-17" and watch.exclusion(row, "2026-11-30", "2026-12-06")


def test_azure_official_post_time_overrides_rss_republication_and_checks_message_id():
    source = next(s for s in watch.SOURCES if s.publisher == "Azure")
    article = "https://techcommunity.microsoft.com/blog/azurecompute/test/1234"
    calls = []
    def fetch(_, url):
        calls.append(url)
        if url == source.url:
            return (f'<rss version="2.0"><channel><item><title>Confidential VM preview</title><link>{article}</link>'
                    '<description>Preview confidential computing on a new VM generation.</description>'
                    '<pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>').encode()
        if url == article:
            return b"<html><main></main></html>"
        return (b'<response status="success"><message href="/messages/id/1234">'
                b'<post_time>2026-11-17T17:05:41+00:00</post_time></message></response>')
    row, = watch.research("2026-W49", [], sources=[source], fetch=fetch)["candidates"]
    assert calls == [source.url, article, "https://techcommunity.microsoft.com/restapi/vc/messages/id/1234"]
    assert row["source_date"] == "2026-11-17" and watch.exclusion(row, "2026-11-30", "2026-12-06")
    assert watch._azure_post_date(source, article.replace("1234", "4321"), fetch) is None


@pytest.mark.parametrize("blocked", [None, b"<html><p>Sign in</p></html>"])
def test_google_official_mirror_recovers_primary_failure_without_search(blocked):
    source = next(s for s in watch.SOURCES if s.kind == "dated-notes")
    calls = []
    def fetch(src, url):
        calls.append(url)
        assert src.allows(url)
        if url == source.url:
            if blocked:
                return blocked
            raise OSError("timeout")
        return (b"<article><h2>December 02, 2026</h2><p>Preview of Compute Engine VM failover using a controller "
                b"to reattach regional disks in a secondary zone.</p><h2>November 25, 2026</h2><p>Other</p></article>")
    research = watch.research("2026-W49", [], sources=[source], fetch=fetch)
    assert calls == [web.GCE_NOTES, web.GCE_REGIONAL_NOTES]
    row, = research["candidates"]
    assert row["url"] == web.GCE_NOTES + "#December_02_2026"
    assert watch.verified_day(row) == "2026-12-02" and "Other" not in row["excerpt"]
    assert research["sources"][0]["mirror_url"] == web.GCE_REGIONAL_NOTES


def test_azure_product_rss_uses_dated_summary_not_updates_shell_or_blog_api():
    source = next(s for s in watch.SOURCES if s.url == watch.AZURE_UPDATES)
    article = "https://azure.microsoft.com/updates?id=582171"
    calls = []

    def fetch(src, url):
        calls.append(url)
        links = [article, article.replace("582171", "582172"),
                 "https://azure.microsoft.com/updates", article + "&id=1", "https://www.microsoft.com/"]
        items = "".join(f"<item><link>{link.replace('&', '&amp;')}</link>"
                        "<title>Azure Site Recovery for virtual machines</title>"
                        "<description>Virtual machines now support zonal disaster recovery for Ultra disks.</description>"
                        "<pubDate>Tue, 24 Nov 2026 17:48:22 Z</pubDate></item>" for link in links)
        return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()

    result = watch.research("2026-W48", [], sources=[source], fetch=fetch, web=web.WebTools(None))
    assert calls == [source.url]
    assert len(result["candidates"]) == 2
    for row in result["candidates"]:
        assert row["evidence"] == "订阅摘要"
        assert not watch.exclusion(row, result["start"], result["end"])
    assert source.allows(article)


def test_oci_compute_uses_release_permalink_and_rejects_stale_window():
    source = next(s for s in watch.SOURCES if s.publisher == "Oracle Cloud")
    link = "https://docs.oracle.com/iaas/releasenotes/compute/migration.htm"
    payload = (f'<rss version="2.0"><channel><item><title>VM migration</title><link>{link}</link>'
               '<pubDate>Thu, 26 Nov 2026 12:00:00 +0000</pubDate>'
               '<description>Dedicated VM hosts now support live migration and recovery.</description>'
               '</item></channel></rss>').encode()

    def fetch(src, url):
        if url == link:
            raise OSError("no article")
        return payload

    row, = watch.research("2026-W48", [], sources=[source], fetch=fetch)["candidates"]
    assert row["url"] == link and not watch.exclusion(row, START.isoformat(), END.isoformat())
    stale = watch.research("2026-W49", [], sources=[source], fetch=fetch)
    assert not stale["candidates"] and stale["sources"][0]["status"] == "stale"


def test_context_overflow_preserves_date_proof_and_limits_total_input():
    rows = [dict(id=str(n), publisher="Cloud " + str(n % 2), date="2026-12-01", url=f"https://example.org/{n}",
                 title=str(n), excerpt="x" * 1400 + "December 1, 2026" + "y" * 1600,
                 date_proof="December 1, 2026") for n in range(40)]
    pool = watch.evidence_pool(rows, soft=1, hard=4000, overhead=200)
    assert 2 < len(pool) < 40 and {c["publisher"] for c in pool.values()} == {"Cloud 0", "Cloud 1"}
    assert all(len(c["excerpt"]) <= 900 and c["date_proof"] in c["excerpt"] for c in pool.values())
    assert sum(watch._input_size(watch._json(watch._card(c))) + 1 for c in pool.values()) + 200 <= 4000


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
