"""Sandbox-related additions preserve conference and evidence boundaries."""

import pytest

from virt_report import conferences, editorial_search
from virt_report.config import Config
from virt_report.render import render


EXPECTED_INSTITUTIONS = {
    "atc22-rund": ["Shanghai Jiao Tong University", "Alibaba Group"],
    "asplos21-reap": [
        "University of Edinburgh", "Microsoft Research", "EPFL",
    ],
}


def paper_block(page: str, paper_id: str) -> str:
    return page.split(f'id="paper-{paper_id}"', 1)[1].split("</article>", 1)[0]


@pytest.mark.parametrize("paper_id", EXPECTED_INSTITUTIONS)
def test_sandbox_additions_have_unique_verified_institutions(paper_id):
    content = conferences.load_content()
    matches = [paper for paper in content["papers"] if paper["id"] == paper_id]
    assert len(matches) == 1
    paper = matches[0]
    assert paper["institutions"] == EXPECTED_INSTITUTIONS[paper_id]
    assert len(paper["institutions"]) == len(set(paper["institutions"]))
    assert paper["affiliation_verified_at"] == "2026-11-02"
    assert paper["affiliation_source_url"].startswith("https://")
    assert paper["evidence_source_url"].startswith("https://")
    assert paper["introduction"] and paper["commentary"]
    assert not paper.get("abstract")

    page = render.render_conference_papers_html(Config(), content)
    block = paper_block(page, paper_id)
    assert 'data-conference-item' in block
    assert f'data-venue="{paper["venue"]}"' in block
    assert f'data-year="{paper["year"]}"' in block
    assert 'class="paper-credit"' in block
    assert "单位元数据来源：" in block
    for institution in paper["institutions"]:
        assert institution in block  # Search also indexes institution text.
    assert paper["institution_label"] in block
    assert not paper["institution_hidden"]


def test_deltabox_is_an_atc_sandbox_paper_with_the_original_stable_id():
    content = conferences.load_content()
    pid = "atc26-deltasandbox"
    [paper] = [p for p in content["papers"] if p.get("doi") == "10.1145/3828523.3857015"]
    assert (paper["id"], paper["venue"], paper["published_on"]) == (pid, "atc", "2026-11-14")
    assert not paper["curated"] and paper["relation"] == "相关机制"
    audit = next(p for p in content["screening"]["papers"] if p["id"] == pid)
    assert (audit["decision"], audit["review_basis"]) == ("keep", "pdf_sections")
    assert audit["source_url"] == paper["evidence_source_url"] and paper["evidence_level"] == "full_text"
    assert all(word in paper["introduction"] for word in ("Firecracker", "OverlayFS", "进程模板", "CRIU"))
    page = render.render_conference_papers_html(Config(), content)
    assert page.count(f'id="paper-{pid}"') == 1
    block = paper_block(page, pid)
    for value in (paper["url"], paper["pdf_url"], paper["code_url"], "SWE-bench",
                  "1.86 ms", "9.29 ms", "最佳论文"):
        assert value in block
    index = editorial_search.catalogue({"releases": []})
    for term in ("DeltaBox", "sandbox", "沙箱"):
        assert pid in {p["slug"] for p in editorial_search.find(term, index)["papers"]}
    for related in ("atc22-rund", "asplos20-catalyzer", pid):
        assert 'data-paper-topic="沙箱"' in paper_block(page, related)


@pytest.mark.parametrize("paper_id", ["asplos21-reap", "atc22-rund"])
def test_serverless_papers_retain_published_abstract_based_identity(paper_id):
    content = conferences.load_content()
    paper = next(p for p in content["papers"] if p["id"] == paper_id)
    assert paper["publication_status"] == "published"
    assert paper["evidence_level"] == "abstract"
    assert paper["relation"] == "直接关联"
    assert "Serverless" in paper["topics"] and "microVM" in paper["topics"]
    assert not any("Agent" in topic for topic in paper["topics"])
    page = render.render_conference_papers_html(Config(), content)
    block = paper_block(page, paper_id)
    assert "已发表" not in block and "已录用" not in block
    assert "作者项目说明" not in block and "待摘要补充" not in block


def test_reap_records_publisher_affiliations_and_primary_abstract():
    content = conferences.load_content()
    paper = next(p for p in content["papers"] if p["id"] == "asplos21-reap")
    assert paper["doi"] == "10.1145/3445814.3446714"
    assert paper["affiliation_source"] == "crossref"
    assert paper["affiliation_source_url"] == (
        "https://api.crossref.org/works/10.1145/3445814.3446714"
    )
    assert paper["publication_source_url"] == paper["affiliation_source_url"]
    assert paper["published_on"] == "2021-04-17"
    assert paper["evidence_source_url"].startswith("https://www.research.ed.ac.uk/")
    assert "Firecracker" in paper["introduction"]
    assert "工作集" in paper["introduction"] and "预取" in paper["introduction"]


@pytest.mark.parametrize("year, name", [(2021, "REAP"), (2022, "RunD"), (2026, "DeltaBox")])
def test_sandbox_additions_are_reflected_in_annual_reviews_and_counts(year, name):
    content = conferences.load_content()
    review = next(item for item in content["analysis"]["years"] if item["year"] == year)
    assert name in review["summary"]
    count = sum(paper["year"] == year for paper in content["papers"])
    assert review["paper_count"] == content["year_counts"][year] == count
    assert set(review["representative_ids"]) <= {p["id"] for p in content["papers"]}


def test_unconfirmed_tide_preprint_is_not_in_conference_archive():
    content = conferences.load_content()
    assert not any(
        "tide: reclaiming phased memory" in paper["title"].lower()
        or paper["id"].endswith("-tide")
        for paper in content["papers"]
    )
