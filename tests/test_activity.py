from virt_report import db, report_archive
from virt_report.config import Config
from virt_report.render import render
from virt_report.versions import Document


def test_activity_uses_daily_stats_and_distinguishes_missing_partial_unknown_and_zero():
    conn = db.connect(":memory:")
    for key, data in {
        "2026-12-13": {"stats": {"total_items": 0, "by_project": {}}, "data_coverage": {"status": "complete"}},
        "2026-12-12": {"stats": {"total_items": 7}, "fallback": True},
        "2026-12-11": {"stats": {"total_items": 4}, "published": False},
        "2026-12-10": {"stats": {"total_items": 8}, "data_coverage": {"status": "partial"}},
        "2026-12-09": {"stats": {"total_items": 3, "by_project": {"libvirt": 1, "libvir-list": 2}}},
    }.items():
        db.save_report(conn, "daily", key, data, "Asia/Shanghai")
    days = report_archive.activity_days(conn)
    assert [d["coverage"] for d in days] == ["complete", "missing", "missing", "partial", "unknown"]
    doc = Document(render.render_activity_html(Config(), conn)).root
    rows = doc.find("tbody")[0].find("tr")
    assert rows[0].find("td")[0].text() == "0"
    assert rows[1].find("td")[0].text() == "—" and not rows[1].find("a")
    assert rows[-1].find("td")[-2].text() == "3"
    assert rows[-1].find("a")[0].attrs["href"] == "daily/2026-12-09.html"
    conn.close()
