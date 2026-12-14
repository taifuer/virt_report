"""Published report archive queries shared by the server and static export."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta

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


def activity_days(conn: sqlite3.Connection) -> list[dict]:
    """Read only published daily counters, never historical text or today's live totals."""
    rows = conn.execute(
        "SELECT period_key, json_extract(content_json, '$.stats') AS stats,"
        " json_extract(content_json, '$.data_coverage.status') AS coverage FROM reports "
        f"WHERE period='daily' AND ({PUBLISHED_REPORT_SQL}) "
        "AND coalesce(json_extract(content_json, '$.published'),1)=1 "
        "AND period_key GLOB '????-??-??' ORDER BY period_key DESC LIMIT 90")
    by_day = {}
    for key, raw, coverage in rows:
        try:
            day = date.fromisoformat(key)
        except ValueError:
            continue
        stats = json.loads(raw) if isinstance(raw, str) and raw.startswith("{") else {}
        by_day[day] = (stats, coverage)
    if not by_day:
        return []
    last = max(by_day)
    result = []
    for offset in range(min(90, (last - min(by_day)).days + 1)):
        day = last - timedelta(days=offset)
        stats, coverage = by_day.get(day, ({}, "missing"))
        result.append(dict(day=day.isoformat(), weekday="一二三四五六日"[day.weekday()],
                           available=day in by_day, stats=stats,
                           coverage=coverage if coverage in ("partial", "complete", "missing") else "unknown"))
    return result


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
