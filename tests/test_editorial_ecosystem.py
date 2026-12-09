"""Engineering selection for industry sources and persistent topic snapshots."""
from datetime import date, datetime, timezone

from virt_report import industry_auto, industry_discovery, industry_watch
from virt_report.processing import topics


def test_performance_topic_requires_a_path_and_an_engineering_effect():
    assert "performance" not in topics.classify_item({"title": "Improve live migration performance"})
    assert "performance" not in topics.classify_item({"title": "Update benchmark documentation"})
    assert "performance" in topics.classify_item({"title": "virtio-net: restore throughput with multiqueue"})
    archive = {"title": "Update benchmark documentation", "curated_mentions": ["W49"]}
    fault = {"title": "vhost-net: fix queue stall", "daily_mentions": []}
    today = datetime(2026, 12, 8, tzinfo=timezone.utc)
    assert topics._priority(archive, today)[0] < topics._priority(fault, today)[0]
    assert "performance" in topics.classify_item({"title": "Improve live migration performance"}, legacy=True)


def test_industry_budget_prefers_distinct_engineering_news_to_publisher_quotas():
    scores = [industry_watch._score("NVIDIA vGPU adds live migration support", ""),
              industry_watch._score("vGPU release adds guest memory isolation", "GPU driver release"),
              industry_watch._score("VMs now available in a new region", "Compute instance launch")]
    assert min(scores[:2]) >= 8 and scores[2] == 0
    assert industry_watch._score("Register now for our vGPU webinar", "Live migration on GPUs") == 0
    assert industry_watch._score("Amazon EC2 M9i instances enter preview", "Compute instances offer more memory and higher performance.") < 8
    assert industry_watch._score("New VM option", "Enables cross-zone failover for a single instance.") >= 8
    assert any("nvidia.com/blog/tag/vgpu/" in s.url for s in industry_watch.SOURCES)
    pools = [dict(id=str(i), publisher=v, score=s) for i, (v, s) in
             enumerate(zip(("NVIDIA", "NVIDIA", "Elsewhere"), scores))]
    assert list(industry_watch.evidence_pool(pools, limit=2)) == ["0", "1"]
    material = {"sources": [dict(publisher="A", status="失败"), dict(publisher="B", status="完成")]}
    summary = industry_auto.desk_counts(material, {"b": {}}, {}, {"b": dict(publisher="B", reason="入选")})
    assert summary["A"]["routes"] == {"失败": 1} and not summary["A"]["candidates"]
    assert summary["B"]["cited"] == summary["B"]["considered"] == 1
    for desk in industry_discovery.DESKS:
        assert len(industry_discovery.queries(desk, date(2026, 12, 1), date(2026, 12, 7))) == 3
