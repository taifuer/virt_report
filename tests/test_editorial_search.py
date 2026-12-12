import json
import shutil
import subprocess

import pytest

from virt_report import conferences, db, editorial_search, mechanisms, search, versions
from virt_report.config import Config, Render
from virt_report.render import render


def test_catalogue_covers_published_pages_without_redirect_duplicates():
    documents = editorial_search.catalogue()["documents"]
    assert len([item for item in documents if item["kind"] in {"articles", "demos"}]) == len(mechanisms.articles())
    assert len([item for item in documents if item["kind"] == "papers"]) == conferences.load_content()["paper_count"]
    assert {item["kind"] for item in documents} == {"articles", "papers", "forum", "industry"}
    for kind in ("forum", "industry"):
        assert all("#" in item["href"] for item in documents if item["kind"] == kind)
    assert len({item["href"] for item in documents}) == len(documents)
    assert not ({item["slug"] for item in documents} & {item["slug"] for item in mechanisms.redirects()})
    assert not [item for item in documents if item["kind"] == "demos"]


def test_editorial_matches_titles_sections_scenarios_and_multiple_terms():
    result = editorial_search.find("irqfd")
    assert "kvm-vcpu-run" in {item["slug"] for item in result["articles"]}
    assert "interrupt-virtualization" in {item["slug"] for item in result["articles"]}
    for query in ("virtqueue", "ioeventfd", "irqfd"):
        assert {"qemu-virtio-blk", "network-io"} <= {
            item["slug"] for item in editorial_search.find(query)["articles"]}
    result = editorial_search.find("设备与 I/O 虚拟化原理")
    assert result["articles"][0]["slug"] == "device-virtualization"
    assert not result["demos"]  # Embedded demos stay with their parent article.
    assert editorial_search.find("irqfd doesnotexist")["articles"] == []
    assert editorial_search.find("内存")["articles"]
    assert editorial_search.find("<script>alert(1)</script>")["articles"] == []


@pytest.mark.parametrize("query,slug", [
    ("DEVICE_DELETED", "hotplug"), ("pc-dimm", "hotplug"), ("domjobinfo", "libvirt-live-migration"),
    ("KVM_EXIT_MMIO", "kvm-vcpu-run"), ("SIGBUS", "linux-memory"), ("avail.idx", "packed-virtqueue"),
])
def test_principles_are_findable_by_the_operational_term(query, slug):
    assert slug in {entry["slug"] for entry in editorial_search.find(query)["articles"]}


@pytest.mark.parametrize("query", ["SR-IOV", "mdev", "doorbell", "ELSP", "libvirt XML"])
def test_gpu_sharing_demo_is_discoverable_by_assignment_and_access_terms(query):
    result = editorial_search.find(query)
    gpu = next(item for item in result["articles"] if item["slug"] == "gpu-execution")
    assert gpu["title"] == "GPU 命令执行：直通与共享虚拟化"
    assert "SR-IOV + mdev · 实例与作业边界" in gpu["headings"]


@pytest.mark.parametrize("query", ["", "K", "a" * 101, "irqfd", "balloon", "内存", "热迁移",
                                   "QEMU MMIO", "  virtio  GPU ", "<script>bad</script>",
                                   "__proto__", "constructor", "Straße", "ΟΣ", "Orthus",
                                   "Virtio 1.2", "Dune", "QEMU 10.2", "OSR"])
def test_python_and_static_browser_search_agree(query):
    if not shutil.which("node"):
        pytest.skip("Node.js is required for cross-runtime search checks")
    script = """
const {find} = require('./virt_report/render/assets/editorial-search.js');
let input=''; process.stdin.on('data', chunk=>input+=chunk);
process.stdin.on('end', ()=>{const args=JSON.parse(input); console.log(JSON.stringify(find(args.index,args.query)));});
"""
    output = subprocess.run(
        ["node", "-e", script], input=json.dumps({"index": editorial_search.catalogue(), "query": query}),
        text=True, capture_output=True, check=True,
    )
    assert json.loads(output.stdout) == editorial_search.find(query)


def test_editorial_results_work_without_community_index_and_ignore_community_filters(tmp_path):
    with db.connect(tmp_path / "empty.db") as conn:
        result = search.search(conn, "irqfd", project="libvirt", architecture_key="Arm")
    html = render.render_search_html(Config(), result)
    assert 'href="mechanisms/kvm-vcpu-run.html"' in html
    assert 'href="mechanisms/interrupt-virtualization.html"' in html
    assert "搜索索引正在准备" in html
    assert "社区议题筛选" in html
    assert 'data-editorial-results data-preview-count="3" data-static="false">' in html


def test_paper_results_link_to_real_page_anchors():
    papers = editorial_search.find("Dune")["papers"]
    assert papers[0]["href"] == "conference-papers.html#paper-osdi12-dune"
    html = render.render_search_html(Config(), {"query": "Dune"})
    assert 'href="conference-papers.html#paper-osdi12-dune"' in html
    assert html.count('data-editorial-kind=') == 1
    assert 'data-editorial-kind="papers"' in html
    assert "没有找到相关内容" not in html
    assert editorial_search.find("OSR 2008")["papers"][0]["slug"] == "osr08-virtio"


def test_search_export_refreshes_its_browser_assets(tmp_path):
    config = Config(render=Render(output_dir=tmp_path))
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "editorial-search.js").write_text("old browser code")
    out = render.render_search(config, {"query": ""})
    assert 'data-editorial-kind="demos"' not in out.read_text()
    for name in render.SEARCH_ASSET_NAMES:
        assert (assets / name).read_bytes() == (render.ASSETS_DIR / name).read_bytes()


def test_release_catalogue_is_not_part_of_search(monkeypatch):
    def unexpected_load(*args, **kwargs):
        pytest.fail("Search should not load releases or specifications")

    monkeypatch.setattr(versions, "load_content", unexpected_load)
    assert not any(doc["href"].startswith("versions.html") for doc in editorial_search.catalogue()["documents"])
    assert "versions" not in editorial_search.find("QEMU")
    for static in (False, True):
        html = render.render_search_html(Config(), {"query": "QEMU"}, static_mode=static)
        assert 'data-editorial-kind="versions"' not in html
        assert "版本与规范" not in html
        assert 'href="versions.html"' in html


def test_single_column_groups_preview_three_results_and_hide_empty_sections():
    html = render.render_search_html(Config(), {"query": "irqfd", "total": 0})
    assert html.count('data-editorial-kind=') == 1
    assert '<span data-editorial-count>4</span>' in html
    preview, more = html.split('<details class="editorial-more">')
    assert preview.count('<article class="search-result">') == 3
    assert '<summary>其余 1 条结果</summary>' in more
    assert more.count('<article class="search-result">') == 1
    assert 'id="search-results"' not in html
    result = {"query": "nonexistent-query-abc123", "items": [], "total": 0}
    empty = render.render_search_html(Config(), result)
    assert not empty.count('data-editorial-kind=')
    assert empty.count('class="search-empty"') == 1
    filtered = render.render_search_html(Config(), dict(result, project="qemu"))
    assert "没有符合筛选条件的社区议题" in filtered
    assert filtered.count('class="search-empty"') == 1


def test_review_dates_stay_in_metadata():
    for slug in ("qemu-memory-region", "kvm-live-upgrade"):
        assert mechanisms.get_article(slug)["reviewed_on"]
        assert "技术复核" not in render.render_mechanisms_html(Config(), slug)
