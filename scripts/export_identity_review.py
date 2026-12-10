"""Restore archived notes without rewriting legacy prose; render only reviewed editions.

--metadata is gzip JSONL from capture(): original observations and navigation,
not the live datastore. The working DB must be a copy for the two corrections.
"""
import argparse
import gzip
import json
from pathlib import Path

from virt_report import db, report_archive
from virt_report.config import load_config
from virt_report.render import public_pages, render
from virt_report.report_links import prepare_report_links
from virt_report.summarize.report import enrich_architectures
from virt_report.summarize import periods
from scripts.correct_identity_editions import EXPECTED, apply
from scripts.refresh_static_presentation import Document


def capture(conn, destination):
    conn.execute("BEGIN")
    with gzip.open(destination, "wt", encoding="utf-8") as out:
        for p,k,raw in conn.execute("""SELECT period,period_key,content_json FROM reports WHERE
            (period='daily' AND (period_key BETWEEN '2026-07-01' AND '2026-09-01'
            OR period_key IN ('2026-12-08','2026-12-09'))) OR (period='weekly' AND period_key='2026-W49')
            OR (period='monthly' AND period_key='2026-11') ORDER BY period,period_key"""):
            record = dict(period=p,key=k,nav=report_archive.navigation(conn,p,k))
            if p == "daily" and k < "2026-10":
                doc = json.loads(raw)
                record.update(watchlist=doc.get("watchlist",[]),overview=doc.get("overview",[]))
            out.write(json.dumps(record,ensure_ascii=False)+"\n")


def legacy_html(html, record):
    doc = Document(html)
    parent, = [n for n in doc.nodes if n.tag == "article" and n.has_class("post")]
    notes = render._env().get_template("_original_report_notes.html").render(
        report=prepare_report_links(dict(record, sections=[],period="daily"))).strip()
    if not notes:
        return html
    previous = [n for n in doc.nodes if n.attrs.get("id") == "original-notes" and n.parent is parent]
    if previous:
        node, = previous
        return html[:node.start]+notes+html[node.end:]
    return html[:parent.closing_start]+notes+"\n  "+html[parent.closing_start:]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--metadata", required=True,type=Path)
    ap.add_argument("--db",required=True,type=Path)
    ap.add_argument("--config",required=True,type=Path)
    ap.add_argument("--capture",action="store_true")
    ap.add_argument("--published-index", type=Path, help="Public metadata from capture_editorial_snapshot list-published")
    ap.add_argument("--corrected-editions", type=Path, help="Export exact already-published corrections including revision times")
    args=ap.parse_args()
    cfg=load_config(args.config)
    if args.capture:
        with db.connect_readonly(args.db) as conn:
            capture(conn,args.metadata)
    else:
        catalog = {}
        corrected = json.loads(args.corrected_editions.read_text()) if args.corrected_editions else {}
        if args.corrected_editions:
            for (p,k), digest in EXPECTED.items():
                if (corrected.get(k, {}).get("editorial_correction", {}).get("previous") != digest
                        or corrected[k]["period"] != p or corrected[k]["period_key"] != k):
                    raise ValueError("Published correction does not match the reviewed edition: "+k)
        if args.published_index:
            for p, entries in json.loads(args.published_index.read_text()).items():
                present = {f.stem for f in (cfg.output_dir/p).glob("*.html")} - {"index"}
                present.update(k for period,k in EXPECTED if period==p)
                catalog[p] = [e for e in entries if e["period_key"] in present]
                if present != {e["period_key"] for e in catalog[p]}:
                    raise ValueError(f"Incomplete {p} metadata; refusing a partial archive")
        with db.connect(args.db) as conn, gzip.open(args.metadata,"rt",encoding="utf-8") as rows:
            for row in rows:
                d=json.loads(row)
                period,key=d["period"],d["key"]
                target=cfg.output_dir/period/(key+".html")
                if "watchlist" in d:
                    if target.exists():
                        old=target.read_text()
                        new=legacy_html(old,d)
                        if new!=old:
                            target.write_text(new)
                    continue
                content=corrected.get(key) or (apply(conn,cfg,period,key,True) if (period,key) in EXPECTED else
                         json.loads(db.get_report(conn,period,key)["content_json"]))
                nav = d["nav"]
                if catalog:
                    keys = [v["period_key"] for v in catalog[period]]
                    def neighbor(n):
                        return dict(label=periods.label(period, keys[n]),url=f"{period}/{keys[n]}.html") if 0 <= n < len(keys) else None
                    nav = {"prev":neighbor(keys.index(key)+1), "next":neighbor(keys.index(key)-1)}
                    row = next(v for v in catalog[period] if v["period_key"]==key)
                    row.update(headline=content["headline"], generated_at=content["generated_at"])
                html=render.render_report_html(cfg,enrich_architectures(content),nav)
                public_pages.write(cfg,target,html)
        if catalog:
            render.render_index(cfg,render.build_home_context(catalog["daily"],catalog["weekly"],catalog["monthly"],cfg.timezone,conn=conn))
            for p, entries in catalog.items():
                render.render_archive(cfg,p,entries)
            public_pages.export_discovery(cfg)
