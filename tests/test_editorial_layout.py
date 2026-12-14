"""Rendering and anchors across the editorial policy boundary."""
from copy import deepcopy

import pytest

from virt_report import report_links
from virt_report.processing import engineering
from virt_report.config import Config
from virt_report.render import render
from virt_report.versions import Document


@pytest.mark.parametrize("period,key,has_protocol", [
    ("daily", "2026-12-08", False), ("weekly", "2026-W49", True), ("monthly", "2026-11", True),
])
def test_reading_order_is_shared_by_toc_filters_and_body_not_by_highlights(period, key, has_protocol):
    projects = [("kvm", "KVM"), ("libvirt", "Libvirt"), ("qemu", "QEMU")]
    if has_protocol:
        projects.insert(0, ("virtio", "Virtio"))
    cards, sections = [], []
    for project, name in projects:
        group = dict(key=project, name=name, items=[])
        for index in range(2 if project == "qemu" else 1):
            ref = f"T{len(cards) + 1:03d}"
            card = dict(ref=ref, project=project, subject=f"{name} story {index}",
                        url=f"https://example.org/{project}/{index}")
            cards.append(card)
            group["items"].append(dict(ref=ref, title=card["subject"], url=card["url"]))
        sections.append(group)
    leads = [next(c for c in cards if c["project"] == p) for p in ("libvirt", "kvm", "qemu")]
    data = dict(period=period, period_key=key, editorial_policy=engineering.POLICY,
                top_threads=cards, sections=sections, stats={}, lead_refs=[c["ref"] for c in leads])
    original = deepcopy(data)
    page = Document(render.render_report_html(Config(), data)).root
    keys = ["qemu", "kvm", "libvirt"] + (["virtio"] if has_protocol else [])
    toc = next(n for n in page.find("nav") if "data-report-toc" in n.attrs)
    expected = ["#" + p for p in keys]
    if period == "daily":
        expected = ["#stats", "#overview", *expected]
        assert [n.text() for n in page.find("h3")] == ["QEMU", "KVM", "Libvirt"]
    else:
        expected.append("#stats")
        expected.insert(0, "#overview")
        assert [n.text() for n in page.find("h3") if n.text() in {"QEMU", "KVM", "Libvirt"}] == [
            "QEMU", "KVM", "Libvirt"]
    assert [a.attrs["href"] for a in toc.find("a")] == expected
    assert [b.attrs["data-project-filter"] for b in page.find("button") if "data-project-filter" in b.attrs] == ["all", *keys]
    assert [s.attrs["data-project"] for s in page.find("section") if "data-project" in s.attrs] == keys
    assert data == original
    highlights = next((s for s in page.find("section") if s.attrs.get("id") == "highlights"), None)
    assert highlights is None
    assert not any(a.attrs.get("class") == "highlight-link" for a in page.find("a"))
    assert all(a.attrs["href"][1:] in {s.attrs.get("id") for s in page.find("section")}
               for a in toc.find("a"))


def test_archival_anchors_above_new_limit_remain_visible():
    cards = [dict(ref=f"T{i:03d}", project="kvm", subject=f"Patch {i}", url=f"https://example.org/{i}")
             for i in range(1, 24)]
    items = [dict(title=c["subject"], ref=c["ref"], url=c["url"]) for c in cards]
    content = dict(period="daily", top_threads=cards, sections=[dict(key="kvm", name="KVM", items=items)])
    anchors = report_links.visible_report_anchors(content)
    assert len(anchors) == 23 and report_links.report_item_anchor("kvm", cards[-1]["url"]) in anchors
    assert len(report_links.visible_report_anchors(dict(content, editorial_policy=engineering.POLICY))) == 12


def test_one_new_item_keeps_statistics_and_overview_but_no_filters():
    entry = dict(ref="T001", url="https://example.org/disk", title="virtio-blk 修正写入顺序")
    data = dict(period="daily", period_key="2026-12-08", editorial_policy=engineering.POLICY,
                lead_refs=["T001"], top_threads=[dict(entry, project="qemu", subject="block: fix flush ordering")],
                sections=[dict(key="qemu", name="QEMU", items=[entry])], stats={"total_threads": 1})
    html = render.render_report_html(Config(), data)
    assert 'id="highlights"' not in html and 'id="overview"' in html
    assert "data-item-filter=" not in html
    assert html.index('id="stats"') < html.index('id="overview"') < html.index('id="qemu"')
