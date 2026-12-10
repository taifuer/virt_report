"""Join old/new writer traces to the actual SQLite publication by source identity."""
import argparse
import hashlib
import json
from pathlib import Path

from virt_report import db


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def outcome(path, snapshot, key):
    read = lambda name: json.loads((path / key / name).read_text())
    pool, attempt, draft = read("candidates.json"), read("publication.json"), read("draft.json")
    def identity(url):
        rows = snapshot.execute("SELECT source, project, native_id, message_id FROM items WHERE url=?", (url,))
        ids = {h("ml:" + mid.strip("<>") if src == "ml" and mid else f"{src}:{project}:{nid}")
               for src, project, nid, mid in rows}
        if len(ids) > 1:
            raise ValueError(f"Ambiguous source URL: {url}")
        return next(iter(ids), h("url:" + url))
    with db.connect_readonly(path / key / "replay.db") as conn:
        record = db.get_report(conn,draft["period"],key)
        actual = json.loads(record["content_json"]) if record else {}
    final = [dict(id=identity(i["url"]), ref=i["ref"], project=s["key"], url=i["url"], title=i["title"],
                  status=i["status"], category=i["category"])
             for s in actual.get("sections",[]) for i in s["items"]]
    final_ids = {i["id"] for i in final}
    rounds = [dict(refs=a["refs"], error=a["error"], rejected=[dict(ref=d.get("ref"), reason=d["error"])
                 for d in a["diagnostics"]]) for a in attempt["attempts"]]
    picked = {r for a in rounds for r in a["refs"]}
    priority = draft.get("publication_trace", {}).get("priority_decisions", {})
    rows, source_rows = [], {identity(r["url"]): r for r in pool["rows"]}
    for c in draft["top_threads"]:
        uid = identity(c["url"])
        rank = source_rows[uid]
        decision = ("retained previous" if not draft["published"] and uid in final_ids else
                    "edition rejected" if not draft["published"] and c["ref"] in picked else
                    "published" if draft["published"] and uid in final_ids else
                    "not selected by writer" if c["ref"] not in picked else "removed in validation/limit")
        rows.append(dict(id=uid,ref=c["ref"], rank=rank["rank"], subject=c["subject"],url=c["url"],
                    event=c.get("event_key"),revision=c.get("series_version"), project=c.get("software_project") or c["project"],
                    parts=rank["parts"], outcome=decision, writer_picked=c["ref"] in picked,
                    **({"editorial_disposition": priority[c["ref"]]} if c["ref"] in priority else {})))
    return dict(policy=pool["policy"], input_limit=pool["budget"], output_limit=pool["output_limit"],
                requested_model=draft["llm_requested_model"], status=draft["generation_status"],
                published=draft["published"], counts=pool["selection"], candidates=rows, rounds=rounds, final=final)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("snapshot","before","after","output"):
        p.add_argument(name,type=Path)
    p.add_argument("--code", required=True)
    args=p.parse_args()
    with db.connect_readonly(args.snapshot) as c:
        result=dict(baseline="25296a69e15b1bd783818b49e371fc6065d0d555", implementation=args.code,
                    snapshot_sha256=hashlib.file_digest(args.snapshot.open("rb"), "sha256").hexdigest(), periods={})
        for key in ("2026-12-05","2026-12-08","2026-12-09","2026-W49"):
            sides=[outcome(path,c,key) for path in (args.before,args.after)]
            a,b = sides
            assert (a["input_limit"],a["output_limit"],a["requested_model"]) == (b["input_limit"],b["output_limit"],b["requested_model"])
            common=lambda name:len({r["id"] for r in a[name]} & {r["id"] for r in b[name]})
            result["periods"][key]=dict(before=a,after=b, common_candidates=common("candidates"),common_final=common("final"))
            print(key,*(f"{s['status']}: {len(s['candidates'])}/{len(s['final'])}" for s in sides),common("candidates"),common("final"))
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=1)+'\n')
