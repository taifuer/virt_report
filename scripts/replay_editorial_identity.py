"""Run the real writer on a private copy of the same cutoff archive for each period.

Select the implementation with PYTHONPATH; use --write to authorize provider calls.
Never reads a live DB or publishes to the site.
"""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

import virt_report
from virt_report import db
from virt_report.config import load_config
from virt_report.summarize import report


def run(args, key):
    base = args.out / key
    base.mkdir(parents=True, exist_ok=False)
    period = "weekly" if "W" in key else "daily" if len(key) == 10 else "monthly"
    path = base / "replay.db"
    with db.connect_readonly(args.snapshot) as source, sqlite3.connect(path) as target:
        source.backup(target)
    cfg = load_config(args.config)
    cfg.storage.db_path = path
    cfg.render.output_dir = base
    with db.connect(path) as conn:
        pool, selection, _, cutoff = report.candidate_pool(conn, cfg, period, key)
        def emit(name, obj):
            (base / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
        rows = [dict(rank=i, url=r["url"], subject=r["subject"], event=r.get("event_key"),
                     root=r.get("revision_root") or r["thread_key"], target=r.get("software_project", r["project"]),
                     revision=r.get("revision"), score=r["salience_score"], parts=r["engineering"]["parts"])
                for i, r in enumerate(pool, 1)]
        emit("candidates.json", dict(period=key, cutoff=cutoff, implementation=args.version,
              policy=report.engineering.POLICY, budget=report.TOP_N[period] or cfg.llm.daily_top_n,
              output_limit=report.ITEM_LIMIT[period], selection=selection, rows=rows))
        if not args.write:
            return
        if not cfg.llm.api_key:
            raise SystemExit("No writer credential available")
        attempts = []
        validate = report._validated_response
        def observe(draft, cards, **kwargs):
            selected = [i.get("ref") for s in draft.get("sections", []) for i in s.get("items", [])]
            result = validate(draft, cards, **kwargs)
            attempts.append(dict(refs=selected, error=result[1], diagnostics=list(kwargs.get("diagnostics", []))))
            return result
        report._validated_response = observe
        try:
            content = report.generate(conn, cfg, period, key, publish_fallback=False)
        finally:
            report._validated_response = validate
        emit("draft.json", content)
        stored = db.get_report(conn, period, key)
        public = json.loads(stored["content_json"]) if stored else {}
        final = {item["url"]: (s["name"], item) for s in public.get("sections", []) for item in s["items"]}
        proof = content["evidence_validation"]
        emit("publication.json", dict(model=content["model"], status=content["generation_status"],
             published=content["published"], diagnostics=content.get("validation_diagnostics"),
             verification=proof, attempts=attempts, retained_previous=bool(stored and not content["published"]),
             final=[dict(url=url, project=s, title=i["title"], subject=i["original_title"]) for url,(s,i) in final.items()],
             rows=[dict(ref=c["ref"], url=c["url"], subject=c["subject"],
             project=final[c["url"]][0] if c["url"] in final else None,
             title=final[c["url"]][1]["title"] if c["url"] in final else None)
             for c in content["top_threads"]]))
        print(key, content["generation_status"], content["published"], len(final), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("snapshot", type=Path)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--version", required=True)
    ap.add_argument("--source-root", required=True, type=Path)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("periods", nargs="+")
    args = ap.parse_args()
    if Path(virt_report.__file__).resolve().parent.parent != args.source_root.resolve():
        raise SystemExit("Wrong implementation on PYTHONPATH")
    print("input sha256", hashlib.file_digest(args.snapshot.open("rb"), "sha256").hexdigest(), flush=True)
    for key in args.periods:
        run(args, key)
