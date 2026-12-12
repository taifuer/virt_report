"""The shared navigation remains accessible on every content page."""
from pathlib import Path
import shutil
import subprocess

import pytest

from virt_report.config import Config
from virt_report.render import render
from virt_report.versions import Document


def navigation(page):
    document = Document(page).root
    return next(node for node in document.find("nav")
                if node.attrs.get("class") == "main-nav")


def test_navigation_groups_reports_and_exposes_reference_pages():
    page = render.render_index_html(Config(), render.build_home_context([], [], []))
    nav = navigation(page)
    entries = [node for node in nav.children if getattr(node, "tag", "") in {"a", "details"}]
    assert [node.find("summary")[0].text() if node.tag == "details" else node.text()
            for node in entries] == ["首页", "社区报告", "业界动态", "技术研究", "版本演进", "关于", ""]
    menus = {node.attrs["data-nav-menu"]: [(a.text(), a.attrs["href"]) for a in node.find("a")]
             for node in nav.find("details")}
    assert menus == {
        "reports": [("日报", "daily/index.html"), ("周报", "weekly/index.html"),
                    ("月报", "monthly/index.html"), ("专题", "topics.html")],
        "industry": [("概览", "industry/overview.html"), ("周报", "industry/index.html")],
        "research": [("KVM Forum", "kvm-forum.html"), ("学术研究", "academic-conferences.html")],
    }
    main = Document(page).root.find("main")[0]
    assert not {"industry/", "industry/index.html", "academic-conferences.html"}.intersection(
        link.attrs.get("href") for link in main.find("a")
    )
    assert entries[0].attrs["aria-current"] == "page"
    assert 'aria-controls="site-navigation" hidden' in page
    assert 'id="site-navigation" hidden' not in page
    assert 'class="brand-sub">虚拟化动态' in page


def test_mobile_brand_keeps_subtitle_outside_the_home_link():
    page = render.render_index_html(Config(), render.build_home_context([], [], []))
    document = Document(page).root
    lockup = next(node for node in document.find("div")
                  if node.attrs.get("class") == "brand-lockup")
    links = lockup.find("a")
    assert len(links) == 1
    assert links[0].text() == "virt-report"
    assert links[0].attrs["href"] == "index.html"
    assert links[0].find("img")[0].attrs["class"] == "brand-mark"
    assert any(getattr(child, "attrs", {}).get("class") == "brand-sub"
               for child in lockup.children)
    css = (render.ASSETS_DIR / "site.css").read_text(encoding="utf-8")
    assert ".brand-lockup{position:relative;min-width:0;flex:1 1 auto;display:grid;gap:0}" in css
    assert ".brand{width:fit-content;padding-left:37px}" in css


@pytest.mark.parametrize("period", ["daily", "weekly", "monthly"])
def test_report_archive_selects_both_parent_and_period(period):
    page = render.render_archive_html(Config(), period, [])
    nav = navigation(page)
    assert nav.find("summary")[0].attrs["class"] == "on"
    current = [link for link in nav.find("a") if link.attrs.get("aria-current") == "page"]
    assert len(current) == 1
    assert current[0].attrs["href"] == f"../{period}/index.html"
    assert Document(page).root.find("h1")[0].text() == "社区" + current[0].text()


@pytest.mark.parametrize("period,key", [
    ("daily", "2026-10-12"), ("weekly", "2026-W41"), ("monthly", "2026-09"),
])
def test_published_and_pending_reports_share_the_period_selection(period, key):
    published = render.render_report_html(Config(), {
        "period": period, "period_key": key, "label": key, "headline": "",
        "fallback": False, "model": "test", "timezone": "Asia/Shanghai",
        "window": {}, "stats": {}, "overview": [], "watchlist": [], "sections": [],
    })
    pending = render.render_report_pending_html(Config(), {
        "period": period, "period_key": key, "period_label": key,
        "type_name": "报告", "title": "生成中", "description": "稍后查看",
        "status": "running", "active": False,
    })
    for page in (published, pending):
        nav = navigation(page)
        assert nav.find("summary")[0].attrs["class"] == "on"
        current = [link for link in nav.find("a")
                   if link.attrs.get("aria-current") == "page"]
        assert len(current) == 1 and current[0].attrs["href"] == f"../{period}/index.html"


def test_reference_page_marks_its_navigation_destination():
    page = render.render_versions_html(Config(), {
        "releases": [], "projects": {"qemu": "QEMU"}, "years": [],
        "default_year": "", "checked_at": "", "sources": {},
    })
    current = [link for link in navigation(page).find("a")
               if link.attrs.get("aria-current") == "page"]
    assert len(current) == 1 and current[0].attrs["href"] == "versions.html"
    assert 'version-latest-label' not in page
    assert 'aria-label="最新软件版本与协议规范"' in page
    assert '<div class="kicker">' not in page


def test_directory_eyebrows_are_removed_but_context_is_retained():
    for filename in ("conferences.html", "conference_papers.html", "versions.html", "mechanisms.html",
                     "topics.html", "archive.html", "search.html", "metrics.html",
                     "metrics_login.html"):
        template = render._env().loader.get_source(render._env(), filename)[0]
        assert 'class="kicker"' not in template, filename
    for filename in ("report_pending.html", "topic_detail.html"):
        template = render._env().loader.get_source(render._env(), filename)[0]
        assert 'class="kicker"' in template, filename
    report = render._env().loader.get_source(render._env(), "report.html")[0]
    assert 'class="report-title-row"' in report and '{{ period_range.label }}' in report
    assert '{{ report.selected_count }} 条精选' in report
    mechanism = render._env().loader.get_source(render._env(), "mechanism.html")[0]
    assert 'class="mechanism-breadcrumb"' in mechanism


def test_conference_pages_express_parent_child_navigation():
    from virt_report import conferences, kvm_forum

    config, content = Config(), conferences.load_content()
    papers = render.render_conference_papers_html(config, content)
    document = Document(papers).root
    article = next(node for node in document.find("article")
                   if node.attrs.get("class") == "conference-page")
    heading_links = article.find("header")[0].find("a")
    assert heading_links == []
    assert 'href="academic-conferences.html" class="on" aria-current="page">学术研究</a>' in papers
    directory_page = render.render_conferences_html(config, content)
    directory = Document(directory_page).root
    directory_article = directory.find("article")[0]
    assert directory_article.find("header")[0].find("nav") == []
    assert any(node.text() == "论文清单" and node.attrs["href"] == "conference-papers.html"
               for node in directory_article.find("a"))
    editions, analysis = kvm_forum.load_content()
    academic = render.render_academic_conferences_html(config, content)
    forum = render.render_kvm_forum_html(config, editions, analysis)
    academic_doc = Document(academic).root
    academic_article = academic_doc.find("article")[0]
    assert academic_article.find("header")[0].find("nav") == []
    assert [(a.text(), a.attrs["href"]) for a in academic_article.find("header")[0].find("a")] == [
        ("论文清单", "conference-papers.html"), ("会议与出版物", "conferences.html"),
    ]
    forum_doc = Document(forum).root
    assert not any(node.attrs.get("aria-label") == "面包屑" for node in forum_doc.find("nav"))
    for page in (directory_page, papers, academic, forum):
        assert [s.text() for s in navigation(page).find("summary")
                if s.attrs.get("class") == "on"] == ["技术研究"]
        current = [link for link in navigation(page).find("a")
                   if link.attrs.get("aria-current") == "page"]
        assert len(current) == 1
        assert current[0].text() == ("KVM Forum" if page == forum else "学术研究")
        assert current[0].attrs["href"] == ("kvm-forum.html" if page == forum else "academic-conferences.html")


def test_research_periods_preserve_annual_records_and_deep_links():
    from virt_report import conferences

    content = conferences.load_content()
    periods = render._research_periods(content["analysis"])
    assert len(periods) < len(content["years"])
    assert [row["year"] for period in periods for row in period["years"]] == content["years"]
    assert {"2026", "2025", "2024"} <= {p["label"] for p in periods}
    assert "2005—2008" in [p["label"] for p in periods]
    page = render.render_academic_conferences_html(Config(), content)
    overview = next(nav for nav in Document(page).root.find("nav")
                    if nav.attrs.get("aria-label") == "按阶段查看研究趋势")
    assert len(overview.find("a")) == len(periods)
    for period, link in zip(periods, overview.find("a"), strict=True):
        assert period["trend"] and period["trend"] in link.text()
        assert period["trend"] not in [year["summary"] for year in period["years"]]
        assert page.count(f'href="#{period["anchor"]}"') == 1
        assert page.count(f'id="{period["anchor"]}"') == 1
        for year in period["years"]:
            assert [p["id"] for p in year["representative_papers"]] == year["representative_ids"]
            assert all(p["year"] == year["year"] for p in year["representative_papers"])
            assert page.count(f'id="year-{year["year"]}"') == 1
            assert f'?scope=all&amp;year={year["year"]}"' in page


def test_research_periods_keep_new_years_and_reject_overlapping_groups():
    analysis = {
        "years": [{"year": year, "headline": str(year)} for year in [2022, 2027, 2023]],
        "periods": [{"start": 2022, "end": 2023, "headline": "沙箱与隔离"}],
    }
    groups = render._research_periods(analysis)
    assert [group["label"] for group in groups] == ["2027", "2022—2023"]
    assert groups[0]["headline"] == "2027"
    analysis["periods"].append({"start": 2023, "end": 2025, "headline": "重复"})
    with pytest.raises(ValueError, match="2023"):
        render._research_periods(analysis)


def test_mobile_menu_has_progressive_disclosure_and_footer_is_compact():
    script = (render.ASSETS_DIR / "site.js").read_text(encoding="utf-8")
    css = (render.ASSETS_DIR / "site.css").read_text(encoding="utf-8")
    assert "siteMenuToggle.hidden=false" in script
    assert "siteHeader.classList.add('menu-ready')" in script
    assert "event.key!=='Escape'" in script
    assert "!siteHeader.contains(event.target)" in script
    assert "mobileNavigation.addEventListener('change'" in script
    assert "currentNav.scrollIntoView" not in script
    assert ".site-head.menu-ready .head-actions:not(.is-open){display:none}" in css
    assert ".site-head:not(.menu-ready){position:static}" in css
    assert "main{flex:1;min-height:0;padding:clamp(" in css
    assert "font-size:14px" in css.split(".site-foot{", 1)[1].split("}", 1)[0]
    assert "place-items:center" in css.split(".foot-row{", 1)[1].split("}", 1)[0]
    assert ".main-nav{order:3" not in css


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is optional for navigation tests")
def test_navigation_pointer_and_keyboard_behavior():
    result = subprocess.run(
        ["node", "--test", str(Path(__file__).with_suffix(".cjs"))],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
