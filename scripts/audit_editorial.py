"""Compare published evidence pools with the current policy on a read-only local archive."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from contextlib import closing
from pathlib import Path

from virt_report import db
from virt_report.config import load_config
from virt_report.processing import events, rank
from virt_report.summarize.report import candidate_pool


def annotation_hits(labels: dict, old: list[dict], new: list[dict]) -> dict:
    """Count labeled subjects at the cutoff; a cross-post counts once."""
    def normalized(subjects):
        return {" ".join(s.split()).casefold() for s in subjects}
    rankings = [normalized(r["title"] for r in rows) for rows in (old, new)]
    return {group: [len(normalized(subjects) & ranking) for ranking in rankings]
            for group, subjects in labels.items()}


def ranking_delta(old: list[dict], new: list[dict], *, titles: bool) -> dict:
    before = {r["id"]: i for i, r in enumerate(old, 1)}
    after = {r["id"]: i for i, r in enumerate(new, 1)}
    changed = [{**r, "before": before.get(r["id"]), "after": after.get(r["id"])}
               for r in [*new, *(r for r in old if r["id"] not in after)]
               if before.get(r["id"]) != after.get(r["id"])]
    result = dict(old_candidates=len(before), new_candidates=len(after),
                  admitted=len(after.keys() - before.keys()), displaced=len(before.keys() - after.keys()),
                  moved=sum(before[k] != after[k] for k in before.keys() & after.keys()))
    if titles:
        result["changes"] = changed
    return result


def title_replay(directory: Path, budget: int | None = None, *, titles: bool = False) -> dict:
    archive = json.loads((directory / "editorial_dec08_pool.json").read_text())
    labels = json.loads((directory / "editorial_dec08.json").read_text())
    maximum = len(archive["published_candidates"])
    n = maximum if budget is None else budget
    if not 0 < n <= maximum:
        raise ValueError(f"原标题候选仅存前 {maximum} 名")
    rows = []
    for key, project, subject, messages in archive["rows"]:
        row = dict(thread_key=key, url=key, project=project, subject=subject, last_seen=archive["period"],
                   message_count=messages)
        row["engineering"] = rank.evaluate(row, [])
        row["salience_score"] = row["engineering"]["score"]
        rows.append(row)
    pool, _ = events.select(rows, n, {})
    by_id = {r["url"]: r for r in rows}
    def summary(r):
        return dict(id=r["url"], title=r["subject"], project=r["project"])
    old = [summary(by_id[k]) for k in archive["published_candidates"][:n]]
    new = [summary(r) for r in pool]
    return dict(evidence="title-only", period=archive["period"], threads=len(rows), budget=n,
                annotated_classification={k: sum((rank.evaluate({"subject": t}, [])["tier"] >= 2
                   if k == "consider" else rank.evaluate({"subject": t}, [])["tier"] == 0) for t in ts)
                   for k, ts in labels.items()},
                annotated_top_n=annotation_hits(labels, old, new),
                **ranking_delta(old, new, titles=titles))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--db", help="Local archive or backup; opened in SQLite mode=ro")
    parser.add_argument("--period", choices=("daily", "weekly", "monthly"), default="daily")
    parser.add_argument("--through", default="9999", help="Last inclusive period key")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--titles", action="store_true", help="Show newly admitted and displaced titles")
    parser.add_argument("--dec08", action="store_true", help="Replay the bundled 168-title archive without a database")
    parser.add_argument("--budget", type=int, help="Use the same candidate limit for both sides")
    parser.add_argument("--against", type=Path, help="Saved full-archive ranked rows (one period only)")
    parser.add_argument("--save-ranking", type=Path, help="Export the replay's ranking, without raw emails")
    args = parser.parse_args()
    if args.count < 1 or (args.budget is not None and args.budget <= 0):
        parser.error("count and budget must be positive")
    if args.dec08:
        print(json.dumps(title_replay(Path(__file__).resolve().parents[1] / "tests/fixtures", args.budget,
                                      titles=args.titles), ensure_ascii=False))
        return
    if args.count != 1 and (args.against or args.save_ranking):
        parser.error("--against/--save-ranking require --count 1")
    cfg = load_config(args.config)
    with closing(db.connect_readonly(args.db or cfg.db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        saved = conn.execute("SELECT period_key,content_json FROM reports WHERE period=? AND period_key<=? "
                             "ORDER BY period_key DESC LIMIT ?", (args.period, args.through, args.count))
        for record in saved:
            key = record["period_key"]
            old = json.loads(record["content_json"])
            def summary(r):
                return dict(id=hashlib.sha256(r["url"].encode()).hexdigest()[:16],
                            title=r["subject"], project=r["project"])
            before = (json.loads(args.against.read_text()) if args.against else
                      [summary(t) for t in old.get("top_threads", [])])
            budget = args.budget if args.budget is not None else len(before)
            if budget > len(before):
                parser.error("baseline is shorter than the requested comparison budget")
            rows, counts, _, _ = candidate_pool(conn, cfg, args.period, key, budget=budget)
            now = [summary(r) for r in rows]
            if args.save_ranking:
                args.save_ranking.write_text(json.dumps(now, ensure_ascii=False))
            result = dict(period=key, evidence="as-of archive", budget=budget, selection=counts,
                          **ranking_delta(before[:budget], now, titles=args.titles),
                          by_project=dict(Counter(r["project"] for r in rows)),
                          by_impact=dict(Counter(r["engineering"]["reason"] for r in rows)))
            if (args.period, key) == ("daily", "2026-12-08"):
                labels = Path(__file__).resolve().parents[1] / "tests/fixtures/editorial_dec08.json"
                result["annotated_top_n"] = annotation_hits(json.loads(labels.read_text()), before[:budget], now)
            print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
