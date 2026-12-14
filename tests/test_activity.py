from datetime import date, timedelta

from virt_report import coverage, db, report_archive
from virt_report.config import Config, MailingListSource, Sources
from virt_report.render import render
from virt_report.versions import Document


def test_activity_uses_separate_channels_and_keeps_missing_distinct_from_zero():
    conn = db.connect(":memory:")
    for key, data in {
        "2026-12-13": {"stats": {"total_items": 0, "by_project": {}}, "data_coverage": {"status": "complete"}},
        "2026-12-12": {"stats": {"total_items": 7}, "fallback": True},
        "2026-12-11": {"stats": {"total_items": 4}, "published": False},
        "2026-12-10": {"stats": {"by_project": {"kvm": 8}}, "data_coverage": {"status": "partial"}},
        "2026-12-09": {"stats": {"total_items": 3, "by_project": {"libvirt": 1, "libvir-list": 2}}},
    }.items():
        db.save_report(conn, "daily", key, data, "Asia/Shanghai")
    days = report_archive.activity_days(conn)
    assert [d["day"] for d in days] == ["2026-12-13", "2026-12-10", "2026-12-09"]
    html = render.render_activity_html(Config(), conn)
    doc = Document(html).root
    assert [n.attrs["data-channel"] for n in doc.find("section") if "data-channel" in n.attrs] == [
        "qemu", "kvm", "libvirt"]
    tables = doc.find("tbody")
    assert len(tables) == 3
    assert tables[1].find("tr")[1].find("td")[0].text() == "8"
    rows = tables[2].find("tr")
    assert [c.text() for c in rows[0].find("td")] == ["0", "0"]
    assert [c.text() for c in rows[1].find("td")] == ["—", "—"]
    assert [c.text() for c in rows[-1].find("td")] == ["2", "1"]
    assert rows[-1].find("a")[0].attrs["href"] == "daily/2026-12-09.html"
    assert 'data-range="7"' not in html and "活跃线程" not in html
    assert [b.attrs["data-range"] for b in doc.find("button") if "data-range" in b.attrs] == [
        "week", "month", "3", "6", "12", "all"]
    assert [b.attrs["data-unit"] for b in doc.find("button") if "data-unit" in b.attrs] == [
        "day", "week", "month"]
    assert 'id="activity-unit"' not in html
    assert doc.find("h1")[0].text() == "社区活动趋势"
    heading = next(h for h in doc.find("header") if h.find("h1"))
    assert heading.find("a")[0].attrs["href"] == "daily/index.html"
    assert html.count("data-detail-controls") == 3
    assert html.count("data-detail-size") == 3
    assert "覆盖未知" in html and "未核验" not in html
    conn.close()


def test_historical_activity_checks_source_counts_before_using_later_scans():
    conn = db.connect(":memory:")
    cfg = Config(sources=Sources(mailing_lists=[
        MailingListSource(project, "mbox", "https://example.test/")
        for project in ("qemu-devel", "kvm", "libvir-list")
    ]))
    coverage.ensure_schema(conn)
    for project in ("qemu-devel", "kvm", "libvir-list"):
        coverage.record_scan(conn, key="scan", source="ml", project=project,
                             start="2025-09-01T16:00:00Z", end="2025-09-02T16:00:00Z",
                             started_at="2025-09-03T00:00:00Z", status="complete", page_limit=8)
    stamp = "2025-09-02T01:00:00Z"
    db.upsert_item(conn, dict(source="ml", project="kvm", native_id="one", kind="patch",
                              created_at=stamp, updated_at=stamp, activity_at=stamp, subject="example"))
    for key in ("2025-09-01", "2025-09-02"):
        db.save_report(conn, "daily", key, {"stats": {"by_project": {"kvm": 1, "qemu-devel": 2}}},
                       cfg.timezone)
    conn.execute("PRAGMA query_only = ON")
    days = report_archive.activity_days(conn, cfg)

    def states(day):
        return {item["collector_project"]: (item["count"], item["coverage"])
                for item in render.daily_sources(day["stats"], day["coverage"])}

    current, older = map(states, days)
    assert current["kvm"] == (1, "complete")
    assert current["qemu-devel"] == (2, "unknown")
    assert current["libvir-list"] == (0, "complete")
    assert older["kvm"] == (1, "unknown")
    assert older["libvir-list"] == (None, "missing")
    conn.close()


def test_all_includes_more_than_a_year_of_published_stats():
    conn = db.connect(":memory:")
    for i in range(370):
        key = (date(2025, 12, 28) + timedelta(days=i)).isoformat()
        db.save_report(conn, "daily", key, {"stats": {"by_project": {"kvm": 2}}}, "Asia/Shanghai")
    days = report_archive.activity_days(conn)
    assert len(days) == 370 and days[-1]["day"] == "2025-12-28"
    conn.close()


def test_collected_history_uses_local_day_and_gitlab_observations_not_creation_dates():
    conn = db.connect(":memory:")
    for source, project, stamp in [
        ("ml", "libvir-list", "2025-12-31T16:00:00Z"),
        ("gitlab", "libvirt", "2026-01-01T01:00:00Z"),
        ("gitlab", "libvirt", "2026-01-01T02:00:00Z"),
    ]:
        db.upsert_item(conn, dict(source=source, project=project, native_id="issue:1",
                                  kind="issue" if source == "gitlab" else "patch",
                                  created_at="2020-01-02T01:00:00Z" if source == "gitlab" else stamp,
                                  subject="Do not render", updated_at=stamp, activity_at=stamp))
    days = report_archive.activity_days(conn)
    assert len(days) == 1 and days[0]["day"] == "2026-01-01" and not days[0]["available"]
    assert days[0]["stats"]["by_project"] == {"libvirt": 1, "libvir-list": 1}
    html = render.render_activity_html(Config(), conn)
    assert "Do not render" not in html and "daily/2026-01-01.html" not in html
    db.save_report(conn, "daily", "2026-01-01", {"stats": {"by_project": {"libvir-list": 4}}}, "Asia/Shanghai")
    assert report_archive.activity_days(conn)[0]["stats"]["by_project"] == {"libvir-list": 4}
    conn.close()
