"""The industry desk has its own evidence, publication boundary and weekly clock."""
import json
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from virt_report import cli, industry, industry_watch as watch, scheduler, server
from virt_report.config import Config, Render, Storage
from virt_report.render import public_pages, render
from virt_report.versions import Document


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(industry, "BUNDLED", tmp_path / "bundled")
    return Config(storage=Storage(db_path=tmp_path / "data" / "test.db"),
                  render=Render(output_dir=tmp_path / "site"))


def issue(week="2025-W01", event="device-preview"):
    start, end = industry.week_dates(week)
    source = dict(title="Original", url="https://vendor.example/release", date=start.isoformat(),
                  publisher="设备厂商")
    return dict(week=week, published_on=date.fromordinal(end.toordinal()+1).isoformat(),
                lead="本周概括", sources={"a": source},
                points=[dict(event=event, date=end.isoformat(), title="设备预览", refs=["a"],
                             paragraphs=[dict(text="读取 `DMA` 完成时间。<script>bad()</script>", refs=["a"])])])


def test_previous_week_and_monday_schedule_use_beijing_even_with_utc_host():
    assert industry.week_dates("2025-W01") == (date(2024, 12, 30), date(2025, 1, 5))
    assert industry.previous_week(datetime(2025, 1, 5, 15, 59, tzinfo=timezone.utc)) == "2024-W52"
    assert industry.previous_week(datetime(2025, 1, 5, 16, 0, tzinfo=timezone.utc)) == "2025-W01"
    cfg = Config(timezone="UTC")
    monday = datetime(2025, 1, 5, 18, tzinfo=timezone.utc)
    assert "industry" not in dict(scheduler.scheduled_commands(cfg, datetime(2025, 1, 6, 1, tzinfo=timezone.utc)))
    assert ("industry", ["industry-auto-publish", "2025-W01"]) in scheduler.scheduled_commands(cfg, monday)
    cfg.schedule.industry_auto_publish = False
    assert ("industry", ["industry-draft", "2025-W01"]) in scheduler.scheduled_commands(cfg, monday)
    cfg.schedule.industry_draft_ai = True
    assert ("industry", ["industry-draft", "2025-W01", "--ai"]) in scheduler.scheduled_commands(cfg, monday)
    assert "industry" not in scheduler.REPORT_JOBS
    cfg.schedule.industry_cron = ""
    assert not any(k == "industry" for k, _ in scheduler.scheduled_commands(cfg, monday))


@pytest.mark.parametrize("change", [
    lambda r: r.update(week="2025-W54"),
    lambda r: r["points"][0].update(date="2025-01-06"),
    lambda r: r["points"][0].update(refs=[]),
    lambda r: r["points"][0].update(refs=["nonexistent"]),
    lambda r: r["points"][0]["paragraphs"][0].update(refs=["a", "a"]),
    lambda r: r["sources"]["a"].update(url="javascript:wrong"),
    lambda r: r["sources"]["a"].update(date="2025-02-01"),
    lambda r: r.update(published_on="2025-01-05"),
    lambda r: r["sources"].update(unused=r["sources"]["a"]),
    lambda r: r.update(points=r["points"] * 11),
])
def test_publication_rejects_bad_dates_missing_evidence_and_overflow(change):
    raw = issue()
    change(raw)
    with pytest.raises(ValueError):
        industry.prepare(raw)


def test_references_are_first_cited_shared_and_directly_clickable(config):
    raw = issue()
    raw["points"][0]["refs"] = ["b"]
    raw["sources"]["b"] = dict(raw["sources"]["a"], url="https://other.example/source")
    ready = industry.prepare(raw)
    assert [s["url"] for s in ready["sources"]] == ["https://other.example/source", "https://vendor.example/release"]
    page = render.render_industry_html(config, editions=[ready])
    article, = Document(page).root.find("article")
    heading = article.find("h2")[0]
    assert heading.text() == "设备预览"
    assert heading.find("a")[0].attrs["href"] == ready["sources"][0]["url"]
    links = [a for a in article.find("a") if a.attrs.get("class") == "industry-ref"]
    assert [a for p in article.find("p") for a in p.find("a")] == links
    assert [(a.text(), a.attrs["href"]) for a in links] == [(f"[{s['number']}]", s["url"]) for s in ready["sources"]]
    sources, = article.find("section")
    originals = sources.find("a")
    assert [(a.text(), a.attrs["href"]) for a in originals] == [(s["title"], s["url"]) for s in ready["sources"]]
    for link in links + originals:
        assert link.attrs.get("target") == "_blank"
        assert {"noopener", "noreferrer"} <= set(link.attrs["rel"].split())
    assert "<code>DMA</code>" in page and "&lt;script&gt;bad()" in page
    raw["sources"]["b"]["url"] = raw["sources"]["a"]["url"]
    with pytest.raises(ValueError, match="重复"):
        industry.prepare(raw)


def test_only_reviewed_editions_are_exported_and_retry_is_safe(config):
    raw = issue()
    draft = industry.store_dir(config) / "drafts/2025-W02/brief.json"
    industry.write_json(draft, dict(issue("2025-W02"), lead="私有未发布"))
    assert industry.issues(config) == []
    assert industry.publish(config, raw) == industry.publish(config, deepcopy(raw)) == "2025-W01"
    with pytest.raises(ValueError, match="已发布"):
        industry.publish(config, dict(raw, lead="不同的终稿"))
    with pytest.raises(ValueError, match="往期"):
        industry.publish(config, issue("2025-W02"))
    empty = dict(issue("2025-W02"), lead="本周未发现重要进展。", points=[], sources={})
    industry.publish(config, empty)
    paths = render.render_industry(config)
    assert {p.name for p in paths} == {"index.html", "archive.html", "overview.html",
                                       "2025-W01.html", "2025-W02.html"}
    pages = {p.stem: p.read_text() for p in paths}
    assert pages["index"] == pages["2025-W02"] and empty["lead"] in pages["index"]
    assert 'rel="prev" href="2025-W01.html"' in pages["index"] and 'rel="next"' not in pages["index"]
    for page in ("2025-W01", "overview"):
        assert pages[page] == public_pages.document(render.render_industry_html(config, page),
                                                     f"industry/{page}.html", config.render.site_url, offline=True)
    assert pages["archive"].index("2025-W02.html") < pages["archive"].index("2025-W01.html")
    assert all("私有未发布" not in html for html in pages.values())
    assert (config.output_dir / "assets/industry.css").is_file() and not config.db_path.exists()
    assert (config.output_dir / "assets/cloud-tables.js").is_file()
    assert "cloud-tables.js?v=" in pages["overview"]
    assert "cloud-tables.js" not in pages["index"]


def test_issue_navigation_and_legacy_editorial_fields(config):
    raw = issue()
    legacy = dict(raw, follow_up="旧稿的编辑建议")
    path = industry.store_dir(config) / "published" / f"{raw['week']}.json"
    industry.write_json(path, legacy)
    assert industry.prepare(legacy) == industry.prepare(raw)
    assert industry.publish(config, raw) == raw["week"]
    for page, destination, label in [("index", "archive.html", "往期报告"),
                                     (raw["week"], "archive.html", "往期报告"),
                                     ("archive", "index.html", "最新一期")]:
        html = render.render_industry_html(config, page)
        doc = Document(html).root
        article, = doc.find("article")
        header, = article.find("header")
        row, = [div for div in header.find("div") if div.attrs.get("class") == "industry-title-row"]
        title, = row.find("h1")
        assert title.text() == ("往期业界周报" if page == "archive" else "虚拟化业界周报")
        tab, = doc.find("title")
        link, scope = row.find("a")
        assert (link.attrs["href"], link.text()) == (destination, label)
        assert "target" not in link.attrs
        assert not row.find("time")
        assert (scope.text(), scope.attrs.get("href")) == ("业界概览", "overview.html")
        assert "target" not in scope.attrs
        assert bool(header.find("time")) == (page != "archive")
        assert not article.find("footer")
        assert not article.find("nav")  # One published issue has no neighbours.
        assert all(removed not in html for removed in ("北京时间", "值得跟进", "旧稿的编辑建议", "本期固定链接"))
        if page == "archive":
            assert tab.text() == "虚拟化业界周报 · 往期 - virt-report"
            editions, = article.find("ul")
            edition, = editions.find("a")
            assert edition.attrs["href"] == f"{raw['week']}.html" and "target" not in edition.attrs
            stamp, = edition.find("time")
        else:
            stamp, = header.find("time")
            assert tab.text() == f"虚拟化业界周报 · {stamp.text()} - virt-report"
            assert 'class="industry-sources"' in html
        assert (stamp.attrs["datetime"], stamp.text()) == ("2025-W01", "2025 年第 1 周（12.30–1.5）")


def test_overview_is_available_without_editions_or_a_database(config, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("The overview must not depend on the issue store")

    for name in ("issues", "edition_page"):
        monkeypatch.setattr(industry, name, unexpected)
    html = render.render_industry_html(config, "overview")
    snapshot = Path(__file__).parents[1] / "site" / "industry" / "overview.html"
    assert snapshot.read_text(encoding="utf-8") == public_pages.document(
        html, "industry/overview.html", "https://virt.taifua.com", offline=True)
    article, = Document(html).root.find("article")
    assert article.find("h1")[0].text() == "虚拟化业界概览"
    header, = article.find("header")
    back, = [a for a in header.find("a") if a.attrs["href"] == "index.html"]
    assert (back.text(), back.attrs["href"]) == ("最新一期", "index.html")
    assert not config.db_path.exists()


def test_industry_directory_separates_providers_products_and_technologies(config):
    article, = Document(render.render_industry_html(config, "overview")).root.find("article")
    headings = ["硬件", "操作系统", "虚拟化组件", "云平台", "产品"]
    sections = [s for s in article.find("section") if s.attrs.get("id") != "cloud-comparison"]
    nav, = article.find("nav")
    assert nav.attrs["aria-label"] == "虚拟化业界分层图，自下而上"
    assert nav.text() == " ".join(headings)  # Only the five layer names are visible.
    intro = article.find("header")[0].find("p")
    assert intro[0].text() == "服务器虚拟化让多台虚拟机共享一台物理服务器的处理器、内存和 I/O 设备。"
    assert "自下而上" in article.text()
    assert [section.find("h2")[0].text() for section in sections] == headings
    assert len(nav.find("a")) == len(sections)
    inventory = {}
    sources = []
    for section, jump in zip(sections, nav.find("a"), strict=True):
        heading, = section.find("h2")
        table, = section.find("table")
        assert jump.attrs["href"] == "#" + heading.attrs["id"]
        name, = jump.find("text")
        assert name.text() == heading.text() and name.attrs["id"] == jump.attrs["aria-labelledby"]
        assert table.attrs["aria-labelledby"] == heading.attrs["id"]
        columns = table.find("thead")[0].find("th")
        assert len(columns) == 4 and all(c.attrs.get("scope") == "col" for c in columns)
        assert columns[0].text() == "类别" and columns[-1].text() == "核心技术与功能"
        groups = table.find("tbody")
        assert len(groups) >= 2
        for group in groups:
            category = group.find("th")[0]
            rows = group.find("tr")
            assert category.attrs["scope"] == "rowgroup"
            assert int(category.attrs["rowspan"]) == len(rows)
            for row in rows:
                item = row.find("th")[-1]
                provider, technology = row.find("td")
                assert item.attrs.get("scope") == "row" and item.find("span")[0].text() not in inventory
                assert all(cell.text().strip() for cell in (item, category, provider, technology))
                inventory[item.find("span")[0].text()] = (heading.text(), provider.text())
                sources.extend(technology.find("a"))
    assert len({a.attrs["href"] for a in nav.find("a")}) == len(sections)
    hardware = sections[0].find("tbody")
    assert [group.find("th")[0].text() for group in hardware] == ["CPU", "GPU", "网卡", "DPU", "IPU"]
    for model in ("至强 6", "9005", "H200", "B200", "MI300X", "MI325X", "MI350X",
                  "V100", "T4", "A10", "L4", "E810", "Pensando", "IPU E2100"):
        assert model in sections[0].text()
    for name in ("Anolis OS", "OpenCloudOS", "Debian", "SUSE Linux Enterprise Server"):
        assert inventory[name][0] == "操作系统"
    assert inventory["Xeon"] == ("硬件", "Intel")
    assert inventory["Windows Server"] == ("操作系统", "Microsoft")
    assert inventory["Hyper-V"] == ("虚拟化组件", "Microsoft")
    assert inventory["AWS Nitro System"] == ("云平台", "Amazon Web Services（AWS）")
    assert inventory["Amazon EC2"] == ("产品", "Amazon Web Services（AWS）")
    assert inventory["云服务器 ECS"] != inventory["弹性云服务器 ECS"]
    assert all(label not in article.text() for label in
               ("周报怎样选题", "周报关注", "一次虚拟磁盘写入", "从服务器硬件到云服务",
                "往往是两个不同的时间点"))
    cloud_count = sum(len(v["sources"]) for v in industry.cloud_platforms())
    expected = [row["url"] for layer in industry.overview_layers()
                for row in layer["rows"] if row.get("url")]
    for number, (link, url) in enumerate(zip(sources, expected, strict=True), start=cloud_count + 1):
        assert link.attrs["class"] == "cloud-ref" and link.text() == f"[{number}]"
        assert link.attrs["href"] == url
        assert link.attrs["aria-label"].startswith(f"来源 {number}：")
    assert sources and all(a.text() and a.attrs["href"].startswith("https://") and a.attrs.get("target") == "_blank"
                           and "noopener" in a.attrs["rel"].split() for a in sources)


def test_overview_links_each_product_to_its_own_official_page(config):
    article, = Document(render.render_industry_html(config, "overview")).root.find("article")
    destinations = {}
    for table in article.find("table"):
        if table.attrs.get("class") != "industry-stack":
            continue
        for row in (row for group in table.find("tbody") for row in group.find("tr")):
            item = row.find("th")[-1]
            providers = row.find("td")[0]
            assert not providers.find("a")
            links = item.find("a")
            assert providers.attrs["class"] == "industry-providers" and links
            products = item.find("span")[0].text().split("、")
            for product, link in zip(products, links, strict=True):
                product = product.strip()
                url = industry.source_url(link.attrs["href"])
                assert urlsplit(url).path.strip("/") not in {"", "cn", "en", "en-us", "zh", "zh-cn", "zh-cn.html"}
                assert link.attrs["title"] == f"{product} 官方介绍"
                assert link.text() in link.attrs["aria-label"]
                assert product in link.attrs["aria-label"]
                assert link.attrs["target"] == "_blank"
                assert {"noopener", "noreferrer"} <= set(link.attrs["rel"].split())
                destinations[product] = url
    assert len(set(destinations.values())) == len(destinations)
    assert destinations["A100"].endswith("/data-center/a100/")
    assert destinations["H100"].endswith("/data-center/h100/")
    assert "/azure-boost/" in destinations["Azure Boost"]
    assert "/products/virtual-machines" in destinations["Azure Virtual Machines"]
    assert "linux-kvm.org/page/UsingVhost" in destinations["vhost-net"]
    assert destinations["vhost-user"].endswith("/interop/vhost-user.html")
    assert destinations["VFIO"].endswith("/vfio.html")
    assert destinations["IOMMUFD"].endswith("/iommufd.html")


def test_industry_pyramid_contains_its_labels_and_closes_at_the_apex(config):
    article, = Document(render.render_industry_html(config, "overview")).root.find("article")
    blocks = [child.tag for child in article.children if not isinstance(child, str)]
    assert blocks[:5] == ["header", "section", "div", "nav", "section"]
    svg, = article.find("nav")[0].find("svg")
    assert not svg.find("line")
    shared_edge = None
    for link, layer in zip(svg.find("a"), industry.overview_layers(), strict=True):
        assert link.attrs["href"] == "#" + layer["id"]
        shape, = link.find("polygon")
        label, = link.find("text")
        assert label.text() == layer["name"]
        corners = [tuple(map(float, xy.split(","))) for xy in shape.attrs["points"].split()]
        top_y, base_y = sorted({y for x, y in corners})
        top = sorted(p for p in corners if p[1] == top_y)
        base = sorted(p for p in corners if p[1] == base_y)
        assert top_y < float(label.attrs["y"]) < base_y
        assert float(label.attrs["x"]) == (base[0][0] + base[-1][0]) / 2
        assert base[0][0] < top[0][0] <= top[-1][0] < base[-1][0]
        if shared_edge is not None:
            assert base == shared_edge
        shared_edge = top
    assert len(shared_edge) == 1  # The fifth band closes at the apex.


def test_empty_industry_export_still_links_to_its_scope(config):
    pages = {p.stem: p.read_text() for p in render.render_industry(config)}
    assert set(pages) == {"index", "archive", "overview"}
    for kind in ("index", "archive"):
        header = Document(pages[kind]).root.find("article")[0].find("header")[0]
        assert not header.find("time")
        assert ("业界概览", "overview.html") in [(a.text(), a.attrs["href"]) for a in header.find("a")]


def test_pager_follows_published_weeks_across_gaps_and_iso_years(config):
    assert 'class="industry-issue-nav"' not in render.render_industry_html(config)
    old, middle, new = "2020-W53", "2021-W02", "2021-W04"
    for key in (new, old, middle):
        industry.publish(config, issue(key, event="update-" + key.lower()))
    industry.write_json(industry.store_dir(config) / "drafts/2021-W03/brief.json", issue("2021-W03"))
    pages = {p.stem: p.read_text() for p in render.render_industry(config)}
    assert 'class="industry-issue-nav"' not in pages["archive"]
    for page, prev, nxt in [("index", middle, None), (new, middle, None),
                            (middle, old, new), (old, None, middle)]:
        html = pages[page]
        assert html == public_pages.document(render.render_industry_html(config, page), f"industry/{page}.html",
                                             config.render.site_url, offline=True)
        assert html.index('class="industry-points"') < html.index('class="industry-issue-nav"') < html.index('class="industry-sources"')
        article, = Document(html).root.find("article")
        nav, = article.find("nav")
        links = nav.find("a")
        assert [(a.attrs["rel"], a.attrs["href"]) for a in links] == [
            (direction, f"{key}.html") for direction, key in (("prev", prev), ("next", nxt)) if key]
        assert all("target" not in a.attrs for a in links)
    assert "2020 年第 53 周（12.28–1.3）" in pages[old]


def test_web_routes_use_only_the_published_store(config):
    industry.publish(config, issue())
    handler = object.__new__(server.make_handler(config))
    handler.headers = {}
    results = []
    handler._send = lambda status, body, *args, **kw: results.append((status, body, kw))
    for path, code in [("/industry", 308), ("/industry/", 200), ("/industry/2025-W01.html", 200),
                       ("/industry/archive.html", 200), ("/industry/overview.html", 200),
                       ("/industry/2025-W06.html", 404), ("/industry/unknown.html", 404),
                       ("/industry/drafts/brief.json", 404), ("/assets/industry.css", 200),
                       ("/assets/cloud-tables.js", 200)]:
        handler.path = path
        handler._dispatch(head_only=False)
        assert results[-1][0] == code, path
    assert results[0][2]["extra_headers"]["Location"] == "/industry/"
    assert results[1][1] == results[2][1] and not config.db_path.exists()


def test_public_navigation_keeps_the_mechanism_directory_in_about():
    cfg = Config()
    for page, current in [(render.render_industry_html(cfg), "周报"),
                          (render.render_industry_html(cfg, "overview"), "概览"),
                          (render.render_industry_html(cfg, "archive"), "周报"),
                          (render.render_about_html(cfg), "关于"),
                          (render.render_mechanisms_html(cfg), None)]:
        nav = next(n for n in Document(page).root.find("nav") if n.attrs.get("class") == "main-nav")
        industry_link, = [a for a in nav.find("a") if a.attrs["href"].endswith("industry/index.html")]
        assert industry_link.attrs["href"] == ("../" if current in {"周报", "概览"} else "") + "industry/index.html"
        assert "原理" not in [a.text() for a in nav.find("a")]
        assert [a.text() for a in nav.find("a") if a.attrs.get("aria-current")] == ([current] if current else [])
    assert 'href="mechanisms.html">虚拟化原理文章</a>' in render.render_about_html(cfg)
    assert "《虚拟化业界周报》" in render.render_about_html(cfg)


def test_feed_filter_respects_midnight_and_records_a_short_feed_or_failure():
    src = watch.Source("Cloud", "https://cloud.example/feed")
    bad = watch.Source("Offline", "https://offline.example/news")
    def fetch(source, url):
        if source == bad:
            raise ValueError("offline")
        if url.endswith("/feed"):
            items = "".join(f"<item><title>{name}</title><link>https://cloud.example/{n}</link>"
                            f"<pubDate>{stamp} GMT</pubDate></item>" for n, (name, stamp) in enumerate([
                                ("VFIO preview", "Sun, 05 Jan 2025 15:59:00"),
                                ("KVM outside", "Sun, 05 Jan 2025 16:00:00"),
                                ("VMs now available in region A", "Fri, 03 Jan 2025 09:30:00")]))
            return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()
        return ("<main><p>" + "Documented device support. " * 10 + "</p></main>").encode()
    out = watch.research("2025-W01", [], sources=[src, bad], fetch=fetch)
    assert [s["status"] for s in out["sources"]] == ["short-window", "failed"]
    assert [(c["title"], c["date"], c["evidence"]) for c in out["candidates"]] == [
        ("VFIO preview", "2025-01-05", "原文节选")]
    assert not src.allows("https://cloud.example.evil.org/")
    assert not src.allows("https://user@cloud.example/") and not src.allows("http://cloud.example/")


def test_month_only_index_does_not_assign_an_event_to_arbitrary_week():
    src = watch.Source("Cloud", "https://cloud.example/news", "table")
    def fetch(source, url):
        return "<h2>2025年01月</h2><table><tr><td>VFIO</td><td>2025-01</td></tr></table>".encode()
    result = watch.research("2025-W01", [], sources=[src], fetch=fetch)
    assert not result["candidates"] and result["sources"][0]["status"] == "undated"
    assert result["sources"][0]["month_only_leads"][0]["title"] == "VFIO"
    assert "待查事件日：2025-01 · VFIO" in watch.review_sheet(result)
    rows, _ = watch._table_entries(src, Document("<table><tr><td>VFIO</td><td>2025-01-03</td></tr></table>").root, set())
    assert rows[0][:4] == (date(2025, 1, 3), "公告日期", "VFIO", src.url)


def test_dated_release_section_and_tencent_product_panel():
    s = watch.Source("Cloud", "https://cloud.example/news", "table")
    rows, pending = watch._table_entries(s, Document(
        "<h4>2025年01月</h4><p>2025年01月03日</p><table><tr><td>1</td><td>VFIO</td></tr></table>"
        "<h4>2024年12月</h4><table><tr><td>QEMU</td></tr></table>").root, {"2024-12"})
    assert [r[0] for r in rows] == [date(2025, 1, 3)]
    assert [r["title"] for r in pending] == ["QEMU"]
    s = watch.Source("Cloud", "https://cloud.example/events", "events")
    src = b'<div class="pr2-product-panel__inner"><h3>VM live migration</h3><div>2025-01-01</div></div>'
    assert watch._entries(s, src)[0][:3] == (date(2025, 1, 1), "公告日期", "VM live migration")


def test_draft_refresh_preserves_editorial_copy_and_requires_explicit_publish(config, monkeypatch):
    material = dict(week="2025-W01", start="2024-12-30", end="2025-01-05", candidates=[], recent_events=[],
                    sources=[dict(status="failed", publisher="Cloud", url="https://cloud.example")])
    monkeypatch.setattr(watch, "research", lambda *args: material)
    base, partial = watch.collect_draft(config, "2025-W01")
    assert partial and json.loads((base / "research.json").read_text()) == material
    assert "访问失败" in (base / "review.txt").read_text()
    with pytest.raises(ValueError):
        industry.prepare(json.loads((base / "brief.json").read_text()))
    raw = issue()
    industry.write_json(base / "brief.json", raw)
    watch.collect_draft(config, "2025-W01")
    assert json.loads((base / "brief.json").read_text()) == raw
    with pytest.raises(SystemExit):
        cli.main(["industry-publish", str(base / "brief.json")])
    assert not industry.issues(config)
    monkeypatch.setattr(cli, "load_config", lambda _: config)
    assert cli.main(["industry-publish", str(base / "brief.json"), "--reviewed"]) == 0
    assert (config.output_dir / "industry/2025-W01.html").exists()


def test_model_proposal_is_bounded_to_originals_and_never_self_publishes(config, monkeypatch):
    from virt_report.summarize import llm_provider
    monkeypatch.setattr(watch, "SOURCES", (*watch.SOURCES, watch.Source("设备厂商", "https://vendor.example/feed")))

    raw = issue()
    material = dict(week=raw["week"], start="2024-12-30", end="2025-01-05", sources=[], recent_events=[],
                    candidates=[dict(raw["sources"]["a"], id="a", evidence="原文节选", excerpt="原始资料：设备支持在虚拟机之间切换。" * 4,
                                     previously_cited_url=False, date_basis="发布日期", source_date=raw["sources"]["a"]["date"])])
    result = deepcopy(raw)
    result["follow_up"] = "旧版生成器的建议"
    result["sources"]["a"]["url"] = "https://made-up.example/news"
    class Provider:
        def complete(self, prompt, **kwargs):
            assert "原始资料" in prompt and kwargs["json_mode"]
            return json.dumps(result)
    monkeypatch.setattr(watch, "research", lambda *args: material)
    monkeypatch.setattr(llm_provider, "get_provider", lambda *_: Provider())
    base, _ = watch.collect_draft(config, raw["week"], ai=True)
    proposal = json.loads((base / "proposal.json").read_text())
    assert proposal["sources"] == raw["sources"] and not industry.issues(config)
    assert "follow_up" not in proposal
    result["points"][0]["refs"] = ["invented"]
    with pytest.raises(ValueError, match="候选之外"):
        watch._propose(config, material, raw)
    # A retry cannot call the model over an existing proposal or edited copy.
    assert watch.collect_draft(config, raw["week"], ai=True)[0] == base


def test_feed_does_not_follow_third_party_redirects(monkeypatch):
    src = watch.Source("Cloud", "https://cloud.example/feed")
    calls = []
    class Response:
        is_redirect = True
        headers = {"Location": "https://other.example/feed"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    def get(url, **kwargs):
        calls.append(url)
        assert not kwargs["allow_redirects"]
        return Response()
    monkeypatch.setattr(watch.requests, "get", get)
    with pytest.raises(ValueError, match="域名"):
        watch.download(src, src.url)
    assert calls == [src.url]


def test_blog_byline_and_feed_date_are_distinct():
    article = Document('<meta property="article:published_time" content="2026-12-07T08:26:01-08:00">'
                       '<meta name="post_date" content="2026-12-11T00:00:00+00:00">'
                       '<meta name="dateline" content="2026-12-11T00:00:00.00Z">').root
    assert watch._publication_date(article, "https://aws.amazon.com/blogs/compute/x") == "2026-12-07"
    assert watch._publication_date(article, "https://www.redhat.com/en/blog/x") == "2026-12-11"
    assert watch._publication_date(article, "https://other.example/article") == "2026-12-08"


def test_singleton_avoids_duplicate_lead_and_keeps_citation_on_supported_paragraph(config):
    raw = issue()
    point = raw["points"][0]
    raw["lead"] = point["title"] + "。"
    point["paragraphs"].insert(0, {"text": "第一段。"})
    prepared = industry.prepare(raw)
    first, second = prepared["points"][0]["paragraphs"]
    assert not first["refs"] and second["refs"] == prepared["points"][0]["refs"]
    html = render.render_industry_html(config, editions=[prepared])
    assert 'class="industry-lead"' not in html
    assert html.count('class="industry-ref"') == 1


def test_recent_update_does_not_make_an_old_article_a_new_release(config, monkeypatch):
    src = watch.Source("Cloud", "https://cloud.example/atom")
    def fetch(source, url):
        if url == src.url:
            return b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>QEMU update</title>
                <link href="https://cloud.example/article"/><updated>2025-01-04T15:00:00Z</updated></entry></feed>'''
        return ('<meta property="article:published_time" content="2024-10-11T23:00:00Z"><article><p>'
                + 'Older results. ' * 15 + '</p></article>').encode()
    material = watch.research("2025-W01", [], sources=[src], fetch=fetch)
    candidate, = material["candidates"]
    assert candidate["date"] == candidate["source_date"] == "2024-10-12"
    assert candidate["feed_date"] == "2025-01-04"
    from virt_report.summarize import llm_provider
    monkeypatch.setattr(llm_provider, "get_provider", lambda *_: object())
    with pytest.raises(ValueError, match="没有已读取原文"):
        watch._propose(config, material, {})


@pytest.mark.parametrize("week", [f"2026-W{n}" for n in range(44, 51)])
def test_bundled_edition_and_static_snapshot_agree(week):
    cfg = Config()
    editions = [industry.prepare(json.loads(p.read_text())) for p in industry.BUNDLED.glob("*.json")]
    ready = next(ed for ed in editions if ed["week"] == week)
    html = render.render_industry_html(cfg, week, editions=editions)
    assert (Path(__file__).parents[1] / "site" / "industry" / f"{week}.html").read_text() == public_pages.document(
        html, f"industry/{week}.html", "https://virt.taifua.com", offline=True)
    links = [a for a in Document(html).root.find("a") if a.attrs.get("class") == "industry-ref"]
    assert {a.attrs["href"] for a in links} == {s["url"] for s in ready["sources"]}
    if week == "2026-W47":
        assert {"cloud-hypervisor-55", "azure-boost-guest-rdma-all-regions-preview"} <= {
            p["event"] for p in ready["points"]}


def test_industry_backfill_covers_four_weeks_without_repeating_events(config, monkeypatch):
    bundled = Path(__file__).parents[1] / "virt_report" / "content" / "industry"
    monkeypatch.setattr(industry, "BUNDLED", bundled)
    weeks = ["2026-W47", "2026-W46", "2026-W45", "2026-W44"]
    editions = [issue for issue in industry.issues(config) if issue["week"] in weeks]
    assert [issue["week"] for issue in editions] == weeks
    events = [p["event"] for issue in editions for p in issue["points"]]
    assert len(set(events)) == len(events)
    archive = Document(render.render_industry_html(config, "archive", editions=editions))
    assert [a.attrs["href"] for a in archive.root.find("a")
            if a.attrs.get("href") in {w + ".html" for w in weeks}] == [w + ".html" for w in weeks]


def test_cloud_comparison_preserves_product_scope_and_per_claim_citations(config):
    page = render.render_industry_html(config, "overview")
    assert page.count('id="cloud-platforms"') == 1
    assert page.count('id="cloud-comparison"') == 1
    assert 'href="#cloud-comparison"' not in page
    assert page.index("主流云厂商虚拟化技术") < page.index("industry-layer-nav")
    assert 'name="cloud-view"' not in page
    assert '<details' not in page.split('id="cloud-comparison"', 1)[1].split('</section>', 1)[0]
    vendors = industry.cloud_platforms()
    assert [vendor["name"] for vendor in vendors] == [
        "阿里云", "腾讯云", "火山引擎", "华为云", "百度智能云", "天翼云", "移动云",
        "Google Cloud", "Microsoft Azure", "AWS", "Oracle Cloud", "IBM Cloud",
    ]
    source_map = {str(s["number"]): s["url"] for v in vendors for s in v["sources"].values()}
    article, = Document(page).root.find("article")
    comparison, = [s for s in article.find("section") if s.attrs.get("id") == "cloud-comparison"]
    architecture, matrix, sandbox = comparison.find("table")
    assert [b.attrs["aria-label"] for b in comparison.find("button")] == [
        "全屏查看主流云厂商虚拟化技术", "全屏查看分产品技术矩阵"
    ]
    note, = comparison.find("p")
    assert matrix.attrs["aria-describedby"] == note.attrs["id"] == "cloud-matrix-note"
    assert note.text().startswith("*") and "不代表厂商采用时间" in note.text()
    assert "产品、代际或场景" in note.text() and "空白不代表未采用" in note.text()
    assert page.index('</table>', page.index('id="technology-matrix"')) < page.index(
        'id="cloud-matrix-note"') < page.index('id="agent-sandbox"')
    assert [vendor["product"] for vendor in vendors] == [
        "ECS", "CVM", "ECS", "ECS", "BCC", "ECS", "云主机",
        "Compute Engine", "Azure VM", "Amazon EC2", "OCI Compute", "Virtual Servers for VPC",
    ]
    assert architecture.find("thead")[0].find("th")[4].text() == "硬件卸载"
    participants = [v for v in vendors if v.get("sandbox")]
    assert [v["name"] for v in participants] == [
        "阿里云", "腾讯云", "火山引擎", "华为云", "百度智能云", "天翼云",
        "Google Cloud", "Microsoft Azure", "AWS", "Oracle Cloud"]
    assert "Cloud Hypervisor" in sandbox.text() and "Firecracker" in sandbox.text()
    milestones = industry.technology_milestones(vendors)
    columns = matrix.find("thead")[0].find("th")[1:]
    for header, (name, item) in zip(columns, milestones.items(), strict=True):
        link, = header.find("a")
        assert header.text().startswith(name)
        assert link.text() == str(item["year"])
        assert link.attrs["href"] == item["url"]
        assert item["event"] in link.attrs["aria-label"]
    assert milestones["KVM"]["year"] == 2007
    assert milestones["vDPA"]["year"] == 2020
    for table in (architecture, matrix, sandbox):
        sandbox_table = table is sandbox
        assert table.find("thead")[0].find("th")[0].text() == (
            "厂商与沙箱产品" if sandbox_table else "厂商与云服务器"
        )
        rows = table.find("tbody")[0].find("tr")
        for row, vendor in zip(rows, participants if table is sandbox else vendors, strict=True):
            heading = row.find("th")[0]
            assert vendor["name"] in heading.text()
            assert heading.find("small")[0].text() == (vendor["sandbox"] if sandbox_table else vendor)["product"]
            for cell in row.find("td"):
                refs = cell.find("a")
                assert bool(refs) == bool(cell.text().strip())
                if table is matrix:
                    assert bool(refs) == (cell.attrs["data-label"] in vendor["technologies"])
                for ref in refs:
                    assert ref.attrs["href"] == source_map[ref.text().strip("[]")]
                    assert ref.attrs["href"] in {s["url"] for s in vendor["sources"].values()}
                    assert ref.attrs["target"] == "_blank"
                    assert "noopener" in ref.attrs["rel"]


def test_cloud_evidence_distinguishes_products_and_published_designs():
    vendors = {v["name"]: v for v in industry.cloud_platforms()}
    ali = vendors["阿里云"]
    assert "ESPRESSO" in ali["technologies"]["SPDK"]["scope"]
    assert "DOPPIO / RISTRETTO" in ali["technologies"]["SR-IOV"]["scope"]
    assert "fast26-yang.pdf" in ali["sources"]["ALI4"]["url"]
    assert "osdi24/presentation/shu" in ali["sources"]["ALI6"]["url"]
    assert ali["technologies"]["QEMU"] == {"scope": "ECS 虚拟机热升级", "refs": ["ALI8"]}
    assert "生产环境" in ali["cells"][1]["ALI8"]
    assert ali["sources"]["ALI8"]["url"] == "https://developer.aliyun.com/article/793850"
    volc = vendors["火山引擎"]["technologies"]
    assert volc["KVM"] == {"scope": "字节跳动云基础设施", "refs": ["VOL7"]}
    assert "字节跳动的云基础设施" in vendors["火山引擎"]["cells"][1]["VOL7"]
    assert "kvm-forum-2026/talk/AWM8WP/" in vendors["火山引擎"]["sources"]["VOL7"]["url"]
    assert volc["SR-IOV"] == {"scope": "ByteVisor 直通迁移", "refs": ["VOL6"]}
    assert "DMA" in vendors["火山引擎"]["cells"][3]["VOL6"]
    assert volc["QEMU"] == {"scope": "ECS 网络", "refs": ["VOL1"]}
    assert volc["vDPA"]["scope"] == "ECS 网络"
    assert vendors["百度智能云"]["technologies"]["SR-IOV"]["scope"] == "第五代 BCC 本地盘"
    for name in ("vDPA", "VFIO", "vhost-user"):
        assert vendors["百度智能云"]["technologies"][name] == {"scope": "太行后端", "refs": ["BD4"]}
    assert vendors["IBM Cloud"]["technologies"]["KVM"]["scope"] == "Intel 虚拟服务器"
    assert vendors["IBM Cloud"]["technologies"]["QEMU"]["scope"] == "VPC 标准镜像建卷"
    assert "vhost-user" not in vendors["腾讯云"]["technologies"]
    assert vendors["腾讯云"]["technologies"]["DPDK"]["refs"] == ["TC7"]
    for name in ("华为云", "百度智能云", "Google Cloud"):
        assert "QEMU" not in vendors[name]["technologies"]
    telecom, mobile = vendors["天翼云"], vendors["移动云"]
    assert telecom["technologies"]["KVM"] == {"scope": "ECS c6.large.2", "refs": ["CT1"]}
    assert telecom["technologies"]["QEMU"] == {"scope": "智算资源池虚拟机", "refs": ["CT7"]}
    assert telecom["technologies"]["libvirt"] == {"scope": "智算资源池虚拟机管理", "refs": ["CT7"]}
    assert "智算资源池" in telecom["cells"][1]["CT7"]
    assert telecom["sources"]["CT7"]["url"].endswith("china-telecom-whitepaper.pdf#page=19")
    assert "TeleCloudOS 4.0" in telecom["cells"][0]["CT5"]
    assert "可替代 OpenStack 核心组件" in telecom["cells"][0]["CT6"]
    assert "紫金 DPU" in telecom["cells"][3]["CT3"]
    assert "OpenStack" in mobile["cells"][0]["CM6"]
    assert "33 个资源池" in mobile["cells"][0]["CM7"]
    assert mobile["technologies"]["vhost-user"] == {"scope": "极速型云盘", "refs": ["CM8"]}
    assert mobile["technologies"]["KVM"]["refs"] == ["CM6"]
    assert "KVM" in mobile["cells"][1]["CM6"]
    assert vendors["移动云"]["technologies"]["vDPA"]["refs"] == ["CM4", "CM5"]
    assert not vendors["移动云"]["cells"][-1]
    assert "仅适用于 gVisor" in vendors["Google Cloud"]["sandbox"]["cells"][1]["GCP8"]
    for vendor, layer, key, author in [
        ("Google Cloud", 2, "GCP6", "dalton"),
        ("Microsoft Azure", 3, "AZ7", "firestone"),
    ]:
        row = vendors[vendor]
        assert "2018" in row["cells"][layer][key]
        assert row["sources"][key]["url"].endswith("/nsdi18/presentation/" + author)


def test_matrix_rejects_unscoped_or_unlinked_claims(tmp_path, monkeypatch):
    row = industry.cloud_platforms()[0]
    monkeypatch.setattr(industry, "OVERVIEW", tmp_path / "overview.json")
    for change in (dict(scope="  "), dict(refs=["AZ1"]), dict(refs=["ALI7"]), dict(refs=["ALI2", "ALI2"])):
        invalid = deepcopy(row)
        invalid["technologies"]["KVM"].update(change)
        (tmp_path / "cloud_platforms.json").write_text(json.dumps([invalid]))
        with pytest.raises(ValueError):
            industry.cloud_platforms()
