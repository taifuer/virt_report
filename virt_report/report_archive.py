"""Published report archive queries shared by the server and static export."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from virt_report.config import Config
from virt_report.coverage import report_coverage, utc_iso
from virt_report.report_links import canonical_project
from virt_report.report_projects import REPORT_PROJECTS
from virt_report.summarize import periods

# Keep JSON parsing inside SQLite for archive/navigation queries. CASE guards
# malformed/non-object documents; fallback follows Python's JSON truthiness.
PUBLISHED_REPORT_SQL = """
CASE WHEN json_valid(content_json) THEN
  CASE WHEN json_type(content_json) = 'object' THEN
    CASE json_type(content_json, '$.fallback')
      WHEN 'true' THEN 0
      WHEN 'integer' THEN json_extract(content_json, '$.fallback') = 0
      WHEN 'real' THEN json_extract(content_json, '$.fallback') = 0
      WHEN 'text' THEN length(CAST(json_extract(content_json, '$.fallback') AS BLOB)) = 0
      WHEN 'array' THEN NOT EXISTS (SELECT 1 FROM json_each(content_json, '$.fallback'))
      WHEN 'object' THEN NOT EXISTS (SELECT 1 FROM json_each(content_json, '$.fallback'))
      ELSE 1
    END
  ELSE 0 END
ELSE 0 END
"""


def _collection_days(conn: sqlite3.Connection, config: Config, published: dict) -> None:
    """Count pre-report history and check legacy editions against recorded scans."""
    tz = ZoneInfo(config.timezone)
    # Creation-only history can refer to issues opened years before collection.
    start = conn.execute("""
        SELECT min(stamp) FROM (
          SELECT min(created_at) AS stamp FROM items
            WHERE project IN ('qemu-devel','kvm','libvir-list')
          UNION ALL
          SELECT min(h.activity_at) FROM item_activity_history h JOIN items i ON i.id=h.item_id
            WHERE h.event_kind='snapshot' AND i.project IN ('qemu','libvirt')
        )
    """).fetchone()[0]
    scan = None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_scans'").fetchone():
        scan = conn.execute("""
            SELECT min(requested_start) FROM collection_scans
              WHERE status='complete' AND project IN ('qemu-devel','kvm','libvir-list','qemu','libvirt')
        """).fetchone()[0]
        if scan and (not start or scan < start):
            start = scan
    if not start:
        return
    day = datetime.fromisoformat(start).astimezone(tz).date()
    today = datetime.now(tz).date()
    windows = {}
    while day < today:
        key = day.isoformat()
        left = utc_iso(datetime.combine(day, time.min, tz))
        day += timedelta(days=1)
        right = utc_iso(datetime.combine(day, time.min, tz))
        if key in published and (published[key][1] or not scan or right <= scan):
            continue
        windows[key] = (left, right)
    if not windows:
        return

    # These collector keys are source-specific. Use the covering (project, created_at)
    # index instead of scanning every mail for every day. Bound the GitLab join by
    # observation time before deduplicating snapshots of the same object.
    counts_by_day = {}
    rows = conn.execute("""
        WITH days AS (
            SELECT key AS day, json_extract(value,'$[0]') AS l, json_extract(value,'$[1]') AS r
              FROM json_each(?)
        )
        SELECT day, project, count(*) FROM days CROSS JOIN items
          WHERE project IN ('qemu-devel','kvm','libvir-list')
            AND created_at>=l AND created_at<r GROUP BY day,project
        UNION ALL
        SELECT day, i.project, count(DISTINCT h.item_id)
          FROM days CROSS JOIN item_activity_history h CROSS JOIN items i ON i.id=h.item_id
          WHERE h.activity_at>=l AND h.activity_at<r AND h.event_kind='snapshot'
            AND i.project IN ('qemu','libvirt') GROUP BY day,i.project
    """, (json.dumps(windows),))
    for key, project, count in rows:
        counts_by_day.setdefault(key, {})[project] = count
    for key, (left, right) in windows.items():
        counts = counts_by_day.get(key, {})
        coverage = report_coverage(conn, config, left, right, period="daily")
        if key in published:
            # Later imports may differ from the published edition. Attach evidence
            # for comparison, never replace the published counters or write to SQLite.
            stats, _, _ = published[key]
            for source in coverage["sources"]:
                source["observed_count"] = counts.get(source["project"], 0)
            published[key] = (stats, coverage, True)
        elif counts or any(s["status"] == "complete" for s in coverage["sources"]):
            published[key] = ({"by_project": counts}, coverage, False)


def activity_days(conn: sqlite3.Connection, config: Config | None = None) -> list[dict]:
    """Prefer published counts. Keep unreported collection days unlinked and gaps absent."""
    rows = conn.execute(
        "SELECT period_key, json_extract(content_json, '$.stats') AS stats,"
        " json_extract(content_json, '$.data_coverage') AS coverage FROM reports "
        f"WHERE period='daily' AND ({PUBLISHED_REPORT_SQL}) "
        "AND coalesce(json_extract(content_json, '$.published'),1)=1 "
        "AND period_key GLOB '????-??-??'")
    by_day = {}
    for key, raw, coverage in rows:
        try:
            date.fromisoformat(key)
        except ValueError:
            continue
        stats = json.loads(raw) if isinstance(raw, str) and raw.startswith("{") else {}
        info = json.loads(coverage) if isinstance(coverage, str) and coverage.startswith("{") else {}
        by_day[key] = (stats, info, True)
    _collection_days(conn, config or Config(), by_day)
    return [dict(day=key, weekday="一二三四五六日"[date.fromisoformat(key).weekday()],
                 available=available, stats=stats, coverage=coverage)
            for key, (stats, coverage, available) in sorted(by_day.items(), reverse=True)]


def list_reports(conn, period: str) -> list[dict]:
    rows = conn.execute(
        "SELECT period_key,generated_at,item_count,model,"
        "CASE WHEN json_type(content_json, '$.headline') IS NULL THEN '\"\"' "
        "ELSE json_quote(json_extract(content_json, '$.headline')) END AS headline_json "
        f"FROM reports WHERE period=? AND ({PUBLISHED_REPORT_SQL}) "
        "ORDER BY period_key DESC", (period,),
    ).fetchall()
    result = []
    for row in rows:
        item = {key: row[key] for key in (
            "period_key", "generated_at", "item_count", "model"
        )}
        item["headline"] = json.loads(row["headline_json"])
        result.append(item)
    return result


_PROJECT_NAMES = {key: name for key, name, _ in REPORT_PROJECTS}
# "virtio" at the start of a title often names a QEMU device, not the protocol project.
_NAMED_HEADLINE = re.compile(r"(?<![a-z0-9_])(?:QEMU|KVM|Libvirt)(?![a-z0-9_])", re.I)


def _with_owner(name: str, text: str) -> str:
    return text if re.match(re.escape(name) + r"(?![a-z0-9_])", text, re.I) else f"{name}：{text}"


def _lead_preview(headline: str, leads: list, items: list, sources: list) -> str:
    """Use the published lead's own title and owner, never prefix an unrelated headline."""
    cards = {ref: owner for ref, owner in sources if isinstance(ref, str)}
    lead_order = {ref: index for index, ref in enumerate(leads) if isinstance(ref, str)}
    headline = headline.strip()
    owners = set()
    matches = []
    for ref, title, section in items:
        if not isinstance(title, str) or not title.strip() or (ref is not None and not isinstance(ref, str)):
            owners.add(None)
            continue
        if (lead_order and ref not in lead_order) or (cards and ref not in cards):
            owners.add(None)
            continue
        owner = cards.get(ref, section)  # old editions may only have section ownership
        name = _PROJECT_NAMES.get(canonical_project(owner))
        owners.add(name)
        if not name:
            continue
        title = title.strip()
        if lead_order or title.rstrip("。") == headline.rstrip("。"):
            matches.append((lead_order.get(ref, 0), _with_owner(name, title)))
    if not lead_order and len(owners) == 1 and None not in owners and headline:
        return _with_owner(owners.pop(), headline)
    # Legacy multi-project prose has no implied first project. Never promote an
    # unrelated high-ranked candidate or infer ownership from a device name.
    if not lead_order and len({text for _, text in matches}) > 1:
        return ""
    return min(matches)[-1] if matches else ""


def home_card_previews(conn: sqlite3.Connection, cards: dict[str, list]) -> dict[tuple[str, str], str]:
    """Resolve unscoped headlines on visible cards only, without fetching report bodies or past editions."""
    wanted = [(period, row["period_key"], row["generated_at"], row["headline"])
              for period, rows in cards.items() for row in rows
              if row.get("item_count") and isinstance(row.get("headline"), str)
              and not _NAMED_HEADLINE.search(row["headline"])]
    if not wanted:
        return {}
    placeholders = ",".join("(?,?,?,?)" for _ in wanted)
    rows = conn.execute(f"""
        WITH wanted(period,period_key,generated_at,headline) AS (VALUES {placeholders})
        SELECT period, period_key, headline,
          CASE WHEN json_type(content_json,'$.lead_refs')='array'
               THEN json_extract(content_json,'$.lead_refs') ELSE '[]' END AS leads,
          (SELECT json_group_array(json_array(json_extract(i.value,'$.ref'), json_extract(i.value,'$.title'),
                       coalesce(json_extract(s.value,'$.key'), json_extract(s.value,'$.name'))))
             FROM json_each(content_json,'$.sections') s, json_each(s.value,'$.items') i
            WHERE s.type='object' AND i.type='object') AS items,
          (SELECT json_group_array(json_array(json_extract(t.value,'$.ref'),
                       coalesce(nullif(json_extract(t.value,'$.software_project'),''), json_extract(t.value,'$.project'))))
             FROM json_each(content_json,'$.top_threads') t WHERE t.type='object') AS sources
        FROM wanted JOIN reports USING(period, period_key, generated_at)
        WHERE ({PUBLISHED_REPORT_SQL}) AND json_extract(content_json,'$.headline')=wanted.headline
        """, tuple(value for entry in wanted for value in entry))
    previews = {}
    for row in rows:
        preview = _lead_preview(row["headline"], *(json.loads(row[field]) for field in ("leads", "items", "sources")))
        if preview:
            previews[row["period"], row["period_key"]] = preview
    return previews


def navigation(conn, period: str, key: str) -> dict:
    def adjacent(operator: str, direction: str):
        return conn.execute(
            f"SELECT period_key FROM reports WHERE period=? "
            f"AND period_key{operator}? AND ({PUBLISHED_REPORT_SQL}) "
            f"ORDER BY period_key {direction} LIMIT 1",
            (period, key),
        ).fetchone()

    previous = adjacent("<", "DESC")
    following = adjacent(">", "ASC")

    def item(row):
        if not row:
            return None
        period_key = row["period_key"]
        return {"label": periods.label(period, period_key), "url": f"{period}/{period_key}.html"}

    return {"prev": item(previous), "next": item(following)}
