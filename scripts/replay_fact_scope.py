"""Read-only, network-free A/B audit. Use the SAME script and exported site with each source tree.

PYTHONPATH=<checkout> python scripts/replay_fact_scope.py SNAPSHOT SITE OUTPUT --version COMMIT
python scripts/replay_fact_scope.py --compare BEFORE AFTER OUTPUT
Identity, not T-number, is the join key. Revalidates existing published copy; never calls an LLM.
"""
import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from scripts.refresh_static_presentation import Document
from virt_report import db
from virt_report.config import load_config
from virt_report.processing import engineering
from virt_report.summarize import evidence, report


# Reader-reported incidents and named engineering changes; independent of candidate rank.
# These are a labelled subset, not exhaustive ground truth for everything in the archive.
LABELS = {
    "2026-12-09": ["vring size", "vhost frozen worker", "PML", "NBD cancellation", "Arm CPU ABI", "VFIO state threads", "ECAM DMA"],
    "2026-W49": ["vring size", "FUA persistence", "ATAPI SIGFPE", "MBEC boot", "AHCI migration"],
    "2026-11": ["AHCI migration", "MBEC boot", "vAPIC reset", "guest dirty tracking", "disk FUA", "lost DEBUGCTL"],
}
PATTERNS = dict(zip(("vring size","vhost frozen worker","PML","NBD cancellation","Arm CPU ABI","VFIO state threads","ECAM DMA",
                     "FUA persistence","ATAPI SIGFPE","MBEC boot","AHCI migration","vAPIC reset","guest dirty tracking","disk FUA","lost DEBUGCTL"),
                    (r"vring.num 1024",r"frozen worker in vhost_task_stop",r"Refresh PML state",r"qemuMigrationSrcNBDCopyCancelled",
                     r"named CPU models on Arm64/KVM",r"VFIO device migration parallel state transitions",r"block DMA access to ECAM",
                     r"fix FUA flush ordering",r"SIGFPE in ATAPI PIO",r"Windows 11 with nested Hyper-V fails to boot",
                     r"PIO write offset after migration",r"deadlock between vapic_write",r"FEAT_HDBSS support for stage-2 dirty tracking",
                     r"virtio-blk: Add support for FUA",r"Live migration loses IA32_DEBUGCTL")))


def public_items(page):
    document = Document(page.read_text())
    for item in document.nodes:
        if not item.has_class("dyn"):
            continue
        nodes = document.descendants(item)
        title = next(n for n in nodes if n.has_class("d-title"))
        section = item.parent
        while section and not section.attrs.get("data-project"):
            section = section.parent
        texts = [document.text(p).strip() for p in nodes if p.has_class("d-sum")]
        meta = next((p for p in nodes if p.has_class("d-meta")), None)
        tags = [document.text(p).strip() for p in document.descendants(meta) if p.tag == "span" and p.attrs.get("class") == "tag"] if meta else []
        yield dict(url=next(a.attrs["href"] for a in document.descendants(title) if a.tag == "a"),
                   project=section.attrs["data-project"], category=item.attrs["data-category"],
                   title=document.text(title).strip(), original=next((document.text(n) for n in nodes if n.has_class("d-original-title")),""),
                   summary=texts[0] if texts else "", impact=" ".join(texts[1:]), status=tags[-1] if tags else "")


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n")


def collect(snapshot, site, cfg, version):
    result = dict(snapshot=hashlib.file_digest(snapshot.open("rb"),"sha256").hexdigest(), version=version,
                  policy=engineering.POLICY, periods={})
    conn = db.connect_readonly(snapshot)
    try:
        conn.execute("BEGIN")
        for period, key in (("daily","2026-12-09"),("weekly","2026-W49"),("monthly","2026-11")):
            pool, counts, _, end = report.candidate_pool(conn, cfg, period, key)
            cards=report._build_threads_data(conn,pool,report.EXCERPT_LEN[period],end_iso=end)
            priority=set(engineering.priority_review(cards,period))
            lookup, facts = {}, {}
            for c in cards:
                aliases = {c["url"], *(s["url"] for s in c.get("crossposts", []))}
                for url in aliases:
                    lookup.setdefault(url, []).append(c)
                fault = c["engineering"].get("failure_record") or {}
                facts[c["url"]] = dict(title=c["subject"], rank=c["rank"], project=c["software_project"],
                    category=c["category"],status=evidence.status_label(c), priority=c["ref"] in priority,
                    aliases=sorted(aliases), failure_scope=c["engineering"].get("failure_scope"),
                    fault_source=fault.get("url"), fault_kind=fault.get("status"), target=c.get("target_proof",{}).get("basis"))
            page = site/period/(key+".html")
            published=list(public_items(page))
            missing = {p["url"] for p in published if p["url"] not in lookup}
            outside = {}
            if missing:
                all_rows, _, _, _ = report.candidate_pool(conn, cfg, period, key, budget=1000000)
                known = [r for r in all_rows if missing.intersection({r["url"], *(s["url"] for s in r["sources"])})]
                for c in report._build_threads_data(conn, known, report.EXCERPT_LEN[period], end_iso=end):
                    for url in {c["url"], *(s["url"] for s in c.get("crossposts", []))}:
                        outside.setdefault(url, []).append(c)
            manuscript = []
            for row in published:
                matched=lookup.get(row["url"],[])
                identified=matched or outside.get(row["url"],[])
                c=identified[0] if len(identified)==1 else None
                if len(matched) == 1:
                    manuscript.append({**row, "ref": matched[0]["ref"]})
                row.update(match="unique" if len(matched)==1 else "ambiguous" if matched else "outside_budget",
                           evidence_match="exact" if c else "ambiguous" if identified else "not_in_eligible_pool",
                           title_source_matches=bool(c and row["original"].split()==c["subject"].split()),
                           checked=evidence.consistency_error(row,c) if c else None,
                           verified_project=c["software_project"] if c else None,
                           verified_category=c["category"] if c else None,
                           verified_status=evidence.status_label(c) if c else None)
            labels={}
            for label in LABELS[key]:
                pattern=PATTERNS[label]
                urls={p["url"] for p in published if re.search(pattern," ".join(p["original"].split()),re.I)}
                if len(urls)!=1:
                    raise ValueError(f"Label {label} has {len(urls)} published source identities")
                hits=[v["rank"] for v in facts.values() if urls.intersection(v["aliases"])]
                labels[label]=dict(candidate_rank=hits,published=bool(urls),url=next(iter(urls)))
            # An identical human-readable manuscript is the control, not a new
            # model sample. Out-of-budget facts are intentionally not refilled.
            validated, reason = report._validated_response(
                {"sections": [{"items": manuscript}]}, cards)
            output = report._limit_sections(validated["sections"], report.ITEM_LIMIT[period]) if validated else []
            result["periods"][key]=dict(candidate_budget=report.TOP_N[period] or cfg.llm.daily_top_n,
                output_budget=report.ITEM_LIMIT[period], public_sha256=hashlib.file_digest(page.open("rb"),"sha256").hexdigest(),
                cutoff=end,counts=counts,candidates=facts,published=published,labels=labels,
                validated_manuscript=dict(reason=reason, articles=[
                    dict(url=i["url"],project=s["key"],category=i["category"],status=i["status"],title=i["title"])
                    for s in output for i in s["items"]]))
    finally:
        conn.close()
    return result


def compare(before, after):
    if before["snapshot"] != after["snapshot"]:
        raise ValueError("Different input bytes")
    periods = {}
    for key,a in before["periods"].items():
        b=after["periods"][key]
        if any(a[k]!=b[k] for k in ("candidate_budget","output_budget","public_sha256","cutoff")):
            raise ValueError("Different budgets, published reference or cutoff: "+key)
        old,new=a["candidates"],b["candidates"]
        changes={}
        for field in ("project","category","status","priority"):
            changes[field]=[dict(url=u,subject=new[u]["title"],before=old[u][field],after=new[u][field])
                            for u in sorted(old.keys() & new.keys()) if old[u][field]!=new[u][field]]
        def metrics(p):
            return dict(candidates=len(p["candidates"]),labels=len(p["labels"]),
                recalled=sum(bool(r["candidate_rank"]) for r in p["labels"].values()),
                in_publication=sum(r["published"] for r in p["labels"].values()),public_items=len(p["published"]),
                public_matches=dict(Counter(i["match"] for i in p["published"])),
                source_matches=dict(Counter(i["evidence_match"] for i in p["published"])),
                conflicts=[i["url"] for i in p["published"] if i["checked"]],
                project_disagreements=[i["url"] for i in p["published"] if i["evidence_match"]=="exact" and i["verified_project"]!=i["project"]],
                status_disagreements=[i["url"] for i in p["published"] if i["evidence_match"]=="exact" and i["verified_status"]!=i["status"]],
                category_disagreements=[i["url"] for i in p["published"] if i["evidence_match"]=="exact" and i["verified_category"]!=i["category"]])
        periods[key]=dict(budget=[b["candidate_budget"],b["output_budget"]],before=metrics(a),after=metrics(b),
            fixed_manuscript=dict(before=a["validated_manuscript"],after=b["validated_manuscript"]),
            entered=[dict(url=u,**v) for u,v in new.items() if u not in old],
            left=[dict(url=u,**v) for u,v in old.items() if u not in new],changes=changes,
            labelled={k:dict(before=a["labels"][k],after=v) for k,v in b["labels"].items()})
    return dict(before=before["version"],after=after["version"],snapshot=before["snapshot"],periods=periods,
                publication_mode="Checked existing real published text against each candidate pool; no new model generation.")


if __name__ == "__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--compare",action="store_true")
    ap.add_argument("--version",default="worktree")
    ap.add_argument("--config",type=Path,default=Path("config.yaml"))
    ap.add_argument("first",type=Path)
    ap.add_argument("second",type=Path)
    ap.add_argument("output",type=Path)
    args=ap.parse_args()
    dump(args.output,compare(*(json.loads(p.read_text()) for p in (args.first,args.second)))
         if args.compare else collect(args.first,args.second,load_config(args.config),args.version))
