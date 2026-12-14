"""Weekly automation admits individual, dated, source-backed updates."""
import json
from copy import deepcopy

import pytest

from virt_report import cli, industry, industry_auto, industry_watch as watch
from virt_report.config import Config, Render, Storage
from virt_report.render import render

WEEK = "2025-W01"
QUOTE = "The VM device now supports live migration in public preview."


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(watch, "SOURCES", (*watch.SOURCES, watch.Source("Cloud", "https://cloud.example/feed")))
    monkeypatch.setattr(industry, "BUNDLED", tmp_path / "bundled")
    c = Config(storage=Storage(db_path=tmp_path / "data/db"), render=Render(output_dir=tmp_path / "site"))
    monkeypatch.setattr(cli, "load_config", lambda _: c)
    return c


def candidate(key="a", **changes):
    return dict(dict(id=key, evidence="原文节选", previously_cited_url=False, publisher="Cloud",
                     excerpt=QUOTE + " Additional context.", title="VM device migration preview",
                     date="2025-01-02", date_basis="发布日期", source_date="2025-01-02",
                     url="https://cloud.example/releases/" + key), **changes)


def materials(monkeypatch, candidates):
    record = dict(week=WEEK, start="2024-12-30", end="2025-01-05", checked_at="2025-01-06",
                  sources=[dict(publisher="Unavailable", status="failed", url="https://offline.example/feed")],
                  candidates=candidates, recent_events=[])
    monkeypatch.setattr(watch, "research", lambda *args: record)


def point(key="a", **changes):
    return dict(dict(event="device-preview-" + key, title="设备热迁移进入公开预览", date="2025-01-02",
                     refs=[key], paragraphs=[dict(text="该设备已开放热迁移预览。",
                                                   evidence=[dict(ref=key, quote=QUOTE)])]), **changes)


def test_unsupported_speedup_is_not_published_with_a_disclaimer():
    fact = "网络带宽最高 600 Gbps。"
    valid = "AWS 称报文处理性能较 C8gn 提升最多 50%。"
    unsupported = "AWS 称报文性能最高提升 50%，但原文未给出该数字的对比基线。"
    assert industry_auto._supported_prose(fact + valid) == fact + valid
    assert industry_auto._supported_prose(fact + unsupported) == fact
    assert industry_auto._supported_prose(fact + "性能提升 2 倍。比较基线不明。") == fact
    assert industry_auto._supported_prose("分配 50％ 的 GPU 时间。" + unsupported) == "分配 50％ 的 GPU 时间。"
    with pytest.raises(ValueError, match="基线不明"):
        industry_auto._supported_prose(unsupported)


def test_first_claim_cannot_spread_to_another_product_or_paragraph():
    first = "These are the first storage optimized instances to offer the isolation engine."
    supported = "The memory optimized instances feature the isolation engine."
    docs = {k: dict(id=k, date="2025-01-02", source_date="2025-01-02", title=k,
                    publisher="AWS", url="https://aws.amazon.com/" + k, excerpt=quote)
            for k, quote in (("disk", first), ("ram", supported))}
    parts = [dict(text="存储优化实例首次提供隔离引擎。", evidence=[dict(ref="disk", quote=first)]),
             dict(text="内存优化实例支持隔离引擎。", evidence=[dict(ref="ram", quote=supported)])]
    p = point(title="两类实例采用隔离引擎", refs=list(docs), paragraphs=parts)
    industry_auto._verified_point(p, docs)
    with pytest.raises(ValueError, match="首发断言"):
        industry_auto._verified_point(dict(p, title="两类实例首发隔离引擎"), docs)
    parts[1]["text"] = "内存优化实例首次采用隔离引擎。"
    with pytest.raises(ValueError, match="首发断言"):
        industry_auto._verified_point(p, docs)


def test_passage_ids_are_source_bound_and_resolve_to_original_text(cfg, monkeypatch):
    from virt_report import industry_auto as auto
    original = "VMs with local NVMe storage now support live migration in public preview (x86-64)."
    a = candidate(excerpt=original + " This change applies to X9g/X9gd.")
    b = candidate("b", excerpt=a["excerpt"])
    materials(monkeypatch, [a, b])

    def propose(config, material, sources, instructions):
        card = watch._prompt(material, [sources["a"]])["candidates"][0]
        passage = next(iter(card["passages"]))
        assert card["passages"][passage] == original
        assert "excerpt" not in card
        good = point()
        good["paragraphs"][0]["evidence"] = [dict(ref="a", passage=passage)]
        wrong = point("b")
        wrong["paragraphs"][0]["evidence"] = [dict(ref="b", passage=passage)]
        with pytest.raises(ValueError, match="片段"):
            auto._verified_point(wrong, sources)
        spoof = deepcopy(good)
        spoof["paragraphs"][0]["evidence"][0]["quote"] = "Generally available"
        with pytest.raises(ValueError, match="片段"):
            auto._verified_point(spoof, sources)
        return dict(points=[wrong, good])

    monkeypatch.setattr(watch, "write_proposal", propose)
    assert auto.publish_week(cfg, WEEK)
    checks = json.loads((watch.desk_path(cfg, WEEK) / "publication-checks.json").read_text())
    assert checks[-1]["evidence"] == [dict(ref="a", quote=original)]
    assert len(industry.get(cfg)["points"]) == 1


def test_shared_official_release_log_end_to_end(cfg, monkeypatch):
    from virt_report import industry_auto as auto
    src = next(s for s in watch.SOURCES if s.kind == "api-history")
    original_research = watch.research
    passages = {
        41: ("2026-11-24", "本次增加云硬盘热迁移进度查询接口，新增字段显示各块设备尚待复制的字节数。"),
        42: ("2026-11-26", "本次增加云网卡多队列配置接口，网络设备可以为各队列设置独立的中断亲和性。"),
        43: ("2026-12-01", "本次增加虚拟机 vCPU 热插拔与热迁移兼容性查询接口，返回目的端可上线的处理器数量。"),
    }
    doc = '<div id="docArticleContent">' + ''.join(
        f'<h2>第 {n} 次发布</h2><p>发布时间：{day} 01:05:30</p><p>{quote}适用于指定实例类型。</p>'
        for n, (day, quote) in passages.items()) + '</div>'
    def research(week, history, web=None, **kwargs):
        return original_research(week, history, sources=[src], fetch=lambda *_: doc.encode())
    monkeypatch.setattr(watch, "research", research)
    def writer(config, material, pool, *args):
        out = []
        for key, row in pool.items():
            n = next(n for n in passages if str(n) in row["title"].split(" · ")[-1])
            day, quote = passages[n]
            out.append(dict(event=f"actual-release-{n}", date=day, title=quote.rstrip("。"), refs=[key],
                       paragraphs=[dict(text=quote, evidence=[dict(ref=key,quote=quote)])]))
        assert len(out) == (2 if material["week"] == "2026-W48" else 1)
        return dict(points=[*out, dict(out[0], event="same-release-another-headline")])
    monkeypatch.setattr(watch, "write_proposal", writer)
    for week, expected in (("2026-W48", {41,42}), ("2026-W49", {43})):
        assert auto.publish_week(cfg, week)
        edition = industry.get(cfg, week)
        assert {p["event"] for p in edition["points"]} == {f"actual-release-{n}" for n in expected}
        assert len(edition["sources"]) == 1
        assert all(p["refs"][0]["number"] == 1 and len(p["source_events"]) == 1 for p in edition["points"])
        html = render.render_industry_html(cfg, week, editions=industry.issues(cfg))
        assert all(f"第 {n} 次发布" in html and passages[n][1] in html for n in expected)
        decisions = json.loads((watch.desk_path(cfg, week)/"publication-checks.json").read_text())
        assert "事件重复" in decisions[-1]["skipped"]


def test_draft_and_automatic_writer_receive_identical_sources_and_measure_input(cfg, monkeypatch):
    from collections import Counter
    from virt_report import industry_auto as auto
    rows = [candidate("high", score=10), candidate("low", score=2), candidate("same", url=candidate("high")["url"]),
            candidate("prior", previously_cited_url=True), candidate("thirdparty", url="https://other.test/a"),
            candidate("outdated", source_date="2023-12-31"), candidate("title", excerpt="only title")]
    materials(monkeypatch, rows)
    material = watch.research()
    seen = []
    def writer(config, materials, pool, *args):
        seen.append(list(pool))
        return {"lead": "设备热迁移进入预览。", "points": [point("low")]}
    monkeypatch.setattr(watch, "write_proposal", writer)
    watch._propose(cfg, material, dict(week=WEEK, published_on="2025-01-06"))
    assert auto.publish_week(cfg, WEEK)
    assert seen == [["high", "low"], ["high", "low"]]
    stats = json.loads((watch.desk_path(cfg, WEEK) / "input-budget.json").read_text())
    assert Counter({k: v["eligible"] for k, v in stats.items()}) == {"engineering": 1, "observation": 1}
    assert stats["observation"]["selection_rate"] == 1 and stats["engineering"]["selection_rate"] == 0
    assert stats["observation"]["writer_pick_rate"] == 1 and not stats["engineering"]["displaced_by_observation"]
    assert sum(b["token_share"] for b in stats.values()) == pytest.approx(1, abs=0.0001)
    assert watch.evidence_pool(rows[:2], limit=1).keys() == {"high"}
    from scripts.audit_industry_budget import audit as replay
    snapshot = replay(cfg, watch.desk_path(cfg, WEEK))
    assert snapshot["raw"] == len(rows) and snapshot["week"] == WEEK
    assert sum(b["published"] for b in snapshot["historical"].values()) == 1


def test_auto_only_admits_proven_items_and_recovers_export_without_regeneration(cfg, monkeypatch):
    materials(monkeypatch, [candidate(), candidate("b"), candidate("old", source_date="2023-09-01"),
                            candidate("repeat", previously_cited_url=True), candidate("summary", evidence="订阅摘要"),
                            candidate("list", evidence="公告行")])
    good = point()
    wrong_date = point("b", date="2025-01-03")
    bad_quote = point("b", title="虚构结论")
    bad_quote["paragraphs"][0]["evidence"][0]["quote"] = "This does not appear in the original."
    def propose(config, material, sources, instructions):
        assert set(sources) == {"a", "b"} and '"passage"' in instructions
        return dict(lead="虚构导语", points=[wrong_date, bad_quote, point("unknown"), good, deepcopy(good)])
    monkeypatch.setattr(watch, "write_proposal", propose)
    base = watch.desk_path(cfg, WEEK)
    industry.write_json(base / "brief.json", {"lead": "未刊登的人工草稿"})
    industry.write_json(base / "proposal.json", {"lead": "旧模型草稿"})
    with monkeypatch.context() as m:
        def broken_export(*args):
            raise OSError("disk unavailable")
        m.setattr(render, "render_industry", broken_export)
        assert cli.main(["industry-auto-publish", WEEK]) == 1
    published = industry.get(cfg, WEEK)
    assert len(published["points"]) == 1 and published["sources"][0]["url"] == candidate()["url"]
    assert published["lead"] == good["title"] + "。"
    assert json.loads((base / "brief.json").read_text())["lead"] == "未刊登的人工草稿"
    checks = json.loads((base / "publication-checks.json").read_text())
    assert len([entry for entry in checks if entry.get("skipped")]) == 4
    assert any(entry.get("evidence") == [dict(ref="a", quote=QUOTE)] for entry in checks)
    monkeypatch.setattr(watch, "research", lambda *args: pytest.fail("repeated network request"))
    monkeypatch.setattr(watch, "write_proposal", lambda *args: pytest.fail("repeated model charge"))
    assert cli.main(["industry-auto-publish", WEEK]) == 0
    paths = cfg.output_dir / "industry"
    for name in ("index.html", WEEK + ".html", "archive.html", "feed.xml"):
        assert WEEK in (paths / name).read_text()
    page = (paths / "index.html").read_text()
    assert all(text not in page for text in ("虚构", "未刊登的人工草稿", "旧模型草稿", QUOTE))


@pytest.mark.parametrize("mode", ["no-original", "empty-selection", "bad-proof", "model-error"])
def test_automation_leaves_last_issue_untouched_when_evidence_or_model_fails(cfg, monkeypatch, mode):
    previous = "2024-W52"
    industry.publish(cfg, dict(week=previous, published_on="2024-12-30", lead="上一期", points=[], sources={}))
    render.render_industry(cfg)
    before = (cfg.output_dir / "industry/index.html").read_bytes()
    materials(monkeypatch, [candidate(evidence="订阅摘要")] if mode == "no-original" else [candidate()])
    def proposal(*args):
        if mode == "no-original":
            pytest.fail("should not call a paid model without originals")
        if mode == "model-error":
            raise ValueError("provider unavailable")
        return dict(lead="有新闻", points=[] if mode == "empty-selection" else [point(paragraphs=[dict(text="无引文")])])
    monkeypatch.setattr(watch, "write_proposal", proposal)
    assert cli.main(["industry-auto-publish", WEEK]) == (1 if mode == "model-error" else 3)
    assert industry.get(cfg)["week"] == previous and industry.get(cfg, WEEK) is None
    assert (cfg.output_dir / "industry/index.html").read_bytes() == before
    desk = json.loads((watch.desk_path(cfg, WEEK) / "source-coverage.json").read_text())
    assert desk["Unavailable"]["routes"] == {"failed": 1}
    assert desk["Cloud"]["eligible"] == int(mode != "no-original") and desk["Cloud"]["cited"] == 0


def test_cube_sandbox_ignores_build_manifests_without_discarding_release_notes():
    source = next(s for s in watch.SOURCES if "/TencentCloud/CubeSandbox/" in s.url)
    entry = dict(evidence="发布记录原文", url=source.url.removesuffix(".atom") + "/tag/v1")
    for note in ("Dedicated kernel assets release (BM + PVM guest + PVM host).",
                 "Test release for PR #2575. Not for production."):
        entry["excerpt"] = "版本发布：kernel-release-20261208-1\n" + note
        assert "构建说明" in watch.evidence_problem(entry)
        entry["excerpt"] += "\nAdds incremental sync for cross-node sandbox resume."
        assert not watch.evidence_problem(entry)


def test_raw_github_releases_use_official_permalink_and_retry_only_failed_endpoint():
    gh = next(s for s in watch.SOURCES if s.publisher == "AMD")
    other = watch.Source("Cloud", "https://cloud.example/feed")
    href = gh.url.removesuffix(".atom") + "/tag/v2"
    calls = []
    release = dict(name="MxGPU v2", body=QUOTE, draft=False, prerelease=True, published_at="2025-01-02T12:00:00Z",
                   html_url=href, created_at="2024-01-01T00:00:00Z")
    def fetch(source, url):
        calls.append(url)
        assert source.allows(url)
        if source == other:
            return b'<rss version="2.0"><channel></channel></rss>'
        assert url == gh.releases_api
        return json.dumps([release, dict(release, draft=True),
                           dict(release, html_url="https://github.com/unrelated/repo/releases/tag/v2")]).encode()
    out = watch.research(WEEK, [], sources=[gh, other], fetch=fetch)
    item, = out["candidates"]
    assert (item["evidence"], item["url"], item["source_date"]) == ("发布记录原文", href, "2025-01-02")
    assert "预发布" in item["excerpt"] and QUOTE in item["excerpt"]
    assert calls.count(gh.releases_api) == 1 and gh.url not in calls
    assert not gh.allows("https://api.github.com/repos/other/repo/releases?per_page=100")
    calls.clear()
    def retry(source, url):
        calls.append(url)
        if url == gh.releases_api:
            raise ValueError("timeout")
        return b'<rss version="2.0"><channel></channel></rss>'
    out = watch.research(WEEK, [], sources=[gh, other], fetch=retry)
    assert calls.count(gh.releases_api) == calls.count(gh.url) == calls.count(other.url) == 1
    assert out["sources"][0]["first_error"] == "timeout" and out["sources"][0]["status"] != "failed"


@pytest.mark.parametrize("date,expected", [("2025-01-02", "原文节选"), ("2024-12-01", "公告行")])
def test_dated_table_only_promotes_a_matching_linked_announcement(date, expected):
    source = watch.Source("Cloud", "https://cloud.example/notes", kind="table")
    def fetch(src, url):
        if url == src.url:
            return b'<table><tr><td><a href="/news/123">VFIO migration</a></td><td>2025-01-02</td></tr></table>'
        return (f'<meta property="article:published_time" content="{date}"><main><p>' +
                QUOTE * 3 + '</p></main>').encode()
    record, = watch.research(WEEK, [], sources=[source], fetch=fetch)["candidates"]
    assert record["evidence"] == expected
    assert record["url"] == ("https://cloud.example/news/123" if expected == "原文节选" else source.url)


def test_weekly_dedup_recognizes_alternate_official_urls_but_keeps_new_milestones():
    host = "https://techcommunity.microsoft.com"
    assert watch.source_identity(host + "/blog/AzureCompute/guest-rdma/4573027") == watch.source_identity(
        host + "/t5/azure-compute-blog/guest-rdma/ba-p/4573027?utm_source=rss")
    assert watch.source_identity("https://cloud.example/release/2/?utm_medium=feed") == "https://cloud.example/release/2"
    assert watch.source_identity("https://cloud.example/notes#new") != watch.source_identity("https://cloud.example/notes#old")


def test_official_rss_can_publish_a_brief_without_readable_article(cfg, monkeypatch):
    source = next(s for s in watch.SOURCES if s.publisher == "AWS")
    url = "https://aws.amazon.com/about-aws/whats-new/2025/01/device-preview/"
    summary = candidate(evidence="订阅摘要", publisher=source.publisher, url=url, feed_url=source.url)
    for bad in (dict(url=source.url), dict(url="https://elsewhere.test/notice"), dict(feed_url=None),
                dict(excerpt=summary["title"]), dict(date_basis="更新时间"), dict(source_date=None)):
        assert watch.exclusion(dict(summary, **bad), "2024-12-30", "2025-01-05")
    materials(monkeypatch, [summary, candidate("b")])
    monkeypatch.setattr(watch, "write_proposal", lambda *a: dict(points=[point()],
                        omitted=[dict(ref="b", reason="例行地域扩展")]))
    assert cli.main(["industry-auto-publish", WEEK]) == 0
    story = industry.get(cfg, WEEK)
    assert story["sources"][0]["url"] == url and len(story["points"][0]["paragraphs"]) == 1
    audit = json.loads((watch.desk_path(cfg, WEEK) / "selection.json").read_text())
    assert audit["a"]["reason"] == "入选" and audit["b"]["reason"] == "例行地域扩展"


@pytest.mark.parametrize("reason,budgets", [("length", [16384, 32768]), ("stop", [16384, 16384])])
def test_industry_writer_retries_once_with_same_evidence(cfg, monkeypatch, reason, budgets):
    from virt_report.summarize import llm_provider
    prompts, calls = [], []
    class Writer:
        def complete(self, prompt, **options):
            prompts.append(prompt)
            calls.append(options)
            self.last_finish_reason = reason if len(calls) == 1 else "stop"
            return '{"points":[]}' if reason == "length" or len(calls) == 2 else " "
    monkeypatch.setattr(llm_provider, "get_provider", lambda *_: Writer())
    material = dict(start="2024-12-30", end="2025-01-05", recent_events=[])
    assert watch.write_proposal(cfg, material, {"a": candidate()}) == {"points": []}
    assert prompts[1].startswith(prompts[0])
    assert [opts["max_tokens"] for opts in calls] == budgets
    assert all(opts["json_mode"] and opts["reasoning_effort"] == "high" for opts in calls)


def test_writer_checkpoint_reused_then_explicit_revision_preserves_original(cfg, monkeypatch):
    from virt_report import industry_auto as auto
    materials(monkeypatch, [candidate()])
    base = watch.desk_path(cfg, WEEK)
    with monkeypatch.context() as m:
        def unavailable(*a):
            raise ValueError("unavailable")
        m.setattr(watch, "write_proposal", unavailable)
        with pytest.raises(ValueError, match="unavailable"):
            auto.publish_week(cfg, WEEK)
    with monkeypatch.context() as m:
        m.setattr(watch, "research", lambda *a: pytest.fail("unnecessary repeat search"))
        m.setattr(watch, "write_proposal", lambda *a: dict(points=[point()]))
        assert auto.publish_week(cfg, WEEK) and not (base / "writer-input.json").exists()
    before = (industry.store_dir(cfg) / "published" / (WEEK + ".json")).read_bytes()
    def revision(config, material, *args):
        assert material["revision_topics"] == [point()["title"]]
        return dict(points=[point(title="修订后的标题")])
    monkeypatch.setattr(watch, "write_proposal", revision)
    assert cli.main(["industry-auto-publish", WEEK, "--stage-revision"]) == 0
    revised = json.loads((base / "revision/edition.json").read_text())
    assert revised["supersedes_sha256"] == industry.fingerprint(json.loads(before))
    assert revised["published_on"] == json.loads(before)["published_on"]
    assert industry.get(cfg, WEEK)["points"][0]["title"] == point()["title"]
