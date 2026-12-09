"""Rendering and anchors across the editorial policy boundary."""
from virt_report import report_links
from virt_report.processing import engineering
from virt_report.config import Config
from virt_report.render import render


def test_model_leads_cannot_escape_selected_evidence_or_pad_to_three():
    cards = [dict(ref=f"T00{i}", project="kvm", subject=f"Subject {i}", url=f"https://example.org/{i}",
                  engineering={"tier": 3}, rank=i) for i in range(1, 4)]
    items = [dict(ref=c["ref"], title=c["subject"], url=c["url"]) for c in cards[:2]]
    content = dict(editorial_policy=engineering.POLICY, lead_refs=["T002"], top_threads=cards,
                   sections=[dict(key="kvm", name="KVM", items=items)])
    h = report_links.prepare_report_links(content)["highlights"]
    assert len(h) == 1 and h[0]["title"] == "Subject 2" and h[0]["url"].startswith("#")
    assert "highlights" not in report_links.prepare_report_links({**content, "editorial_policy": ""})


def test_archival_anchors_above_new_limit_remain_visible():
    cards = [dict(ref=f"T{i:03d}", project="kvm", subject=f"Patch {i}", url=f"https://example.org/{i}")
             for i in range(1, 24)]
    items = [dict(title=c["subject"], ref=c["ref"], url=c["url"]) for c in cards]
    content = dict(period="daily", top_threads=cards, sections=[dict(key="kvm", name="KVM", items=items)])
    anchors = report_links.visible_report_anchors(content)
    assert len(anchors) == 23 and report_links.report_item_anchor("kvm", cards[-1]["url"]) in anchors
    assert len(report_links.visible_report_anchors(dict(content, editorial_policy=engineering.POLICY))) == 12


def test_one_new_item_opens_directly_on_the_story_without_repeated_headings_or_filters():
    entry = dict(ref="T001", url="https://example.org/disk", title="virtio-blk 修正写入顺序")
    data = dict(period="daily", period_key="2026-12-08", editorial_policy=engineering.POLICY,
                lead_refs=["T001"], top_threads=[dict(entry, project="qemu", subject="block: fix flush ordering")],
                sections=[dict(key="qemu", name="QEMU", items=[entry])], stats={"total_threads": 1})
    html = render.render_report_html(Config(), data)
    assert 'id="highlights"' not in html and 'id="overview"' not in html
    assert "data-item-filter=" not in html and html.index(entry["title"]) < html.index('id="stats"')
