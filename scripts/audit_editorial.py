"""Compare published evidence pools with the current policy on a read-only local archive."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from contextlib import closing

from virt_report import db
from virt_report.config import load_config
from virt_report.summarize.report import candidate_pool


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--db", help="Local archive or backup; opened in SQLite mode=ro")
    parser.add_argument("--period", choices=("daily", "weekly", "monthly"), default="daily")
    parser.add_argument("--through", default="9999", help="Last inclusive period key")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--titles", action="store_true", help="Show newly admitted and displaced titles")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")
    cfg = load_config(args.config)
    with closing(db.connect_readonly(args.db or cfg.db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        saved = conn.execute("SELECT period_key,content_json FROM reports WHERE period=? AND period_key<=? "
                             "ORDER BY period_key DESC LIMIT ?", (args.period, args.through, args.count))
        for record in saved:
            key = record["period_key"]
            old = json.loads(record["content_json"])
            rows, counts, _, _ = candidate_pool(conn, cfg, args.period, key)
            before = {t["url"]: t["subject"] for t in old.get("top_threads", [])}
            now = {r["url"]: r["subject"] for r in rows}
            added, removed = set(now) - set(before), set(before) - set(now)
            result = dict(period=key, old_candidates=len(before), new_candidates=len(now),
                          admitted=len(added), displaced=len(removed), selection=counts,
                          by_project=dict(Counter(r["project"] for r in rows)),
                          by_impact=dict(Counter(r["engineering"]["reason"] for r in rows)))
            if args.titles:
                result.update(new_titles=[title for url, title in now.items() if url in added],
                              removed_titles=[title for url, title in before.items() if url in removed])
            print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
