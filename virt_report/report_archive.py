"""Published report archive queries shared by the server and static export."""
from __future__ import annotations

import json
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
