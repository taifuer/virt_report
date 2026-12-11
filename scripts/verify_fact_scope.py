"""Verify frozen input, selected copy and exact links; do not fetch, publish or invoke a model."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
import json
from pathlib import Path

from scripts.replay_fact_scope import public_items
from scripts.refresh_static_presentation import Document
from virt_report import db, industry, industry_auto, industry_watch as watch, search
from virt_report import industry_discovery as discovery
from virt_report.config import load_config
from virt_report.processing import engineering, mail_proof, ownership, revisions, topics
from virt_report.report_links import report_item_anchor


def report_projection(replay, site):
    result = {}
    for key, period in [('2026-12-09','daily'),('2026-W49','weekly'),('2026-11','monthly')]:
        old = {r['url']:r for r in replay['periods'][key]['published']}
        rows = list(public_items(site/period/(key+'.html')))
        if {r['url'] for r in rows} != old.keys() or len(rows) != len(old):
            raise ValueError('Edited selected source set: '+key)
        errors = []
        for r in rows:
            match = old[r['url']]
            for field in ('original','title','summary','impact','project','status'):
                if r[field] != match[field]:
                    errors.append([r['url'],field,'published text changed'])
            for field in ('project','category','status'):
                if r[field] != match['verified_'+field]:
                    errors.append([r['url'],field,match['verified_'+field]])
        result[key] = dict(checked=len(rows),categories=dict(Counter(r['category'] for r in rows)),errors=errors)
    return result


def topic_receipts(conn, cutoff):
    aliases, multi_source = {}, []
    counts = Counter()
    examples = defaultdict(list)
    def record(kind, entry):
        counts[kind] += 1
        if len(examples[kind]) < 3:
            examples[kind].append(entry)
    for key, name, *_ in topics.TOPIC_RULES:
        raw = [dict(r) for r in conn.execute('SELECT * FROM topic_entries WHERE topic_key=?',(key,))]
        groups = ownership.copy_groups(raw)
        aliases[key] = sum(len(g)-1 for g in groups)
        for g in groups:
            if len(g)>1 and len(multi_source)<8:
                multi_source.append(dict(topic=key,title=g[0]['title'],sources=[r['url'] for r in g]))
        for bundle in topics._load_topic_items(conn,key,name,{},datetime.fromisoformat(cutoff).astimezone(timezone.utc)):
            if bundle.get('earlier_revisions'):
                record('scoped_revision_chain',dict(title=bundle['title'],url=bundle['url'],
                       basis=bundle['series_basis'],prior=[v['url'] for v in bundle['earlier_revisions']]))
        for row in raw:
            p=json.loads(row['target_proof'] or '{}')
            if p.get('paths') and any(u!=row['url'] for u in p.get('sources',[])):
                record('child_file_proof',dict(project=p['project'],title=row['title'],url=row['url'],
                                                sources=p['sources'][:3],paths=p['paths'][:3]))
            obj=dict(title=row['title'])
            if key in {'migration','hotplug','lifecycle'} and key not in topics.classify_item(obj):
                record('body_context:'+key,dict(title=row['title'],url=row['url']))
            if row['status'] in {'部分已应用','子补丁已撤销','本地测试树'}:
                record('scoped:'+row['status'],dict(url=row['url'],title=row['title']))
    return dict(exact_copies_collapsed=aliases,copy_examples=multi_source,counts=counts,examples=examples)


def mail_receipts(conn):
    # Count complete submissions, not copies of a post in different topic categories.
    groups=defaultdict(list)
    for row in conn.execute("SELECT * FROM items WHERE source='ml' ORDER BY created_at,id"):
        groups[(row['project'],row['thread_root'] or row['native_id'])].append(dict(row))
    counts, examples = Counter(), defaultdict(list)
    for (_,root),rows in groups.items():
        first=next((r for r in rows if root in (r['native_id'],r['message_id'])),rows[0])
        for head, group in revisions.split(first,rows):
            part=revisions.patch_part(head['subject'])
            if not part or part[1]==0:
                continue
            counts['fragment_roots']+=1
            if proof:=mail_proof.application_status(group,head['native_id']):
                counts[proof['scope']]+=1
                if len(examples[proof['scope']])<3:
                    examples[proof['scope']].append(dict(submission=head['url'],target=proof['target'],
                                                         scope=proof['scope'],reply=proof['url']))
    return dict(counts=counts,examples=examples)


def industry_receipts(cfg, desk):
    material=json.loads(desk.read_text())
    watch.stamp_history(material['candidates'],industry.issues(cfg),material['week'])
    usable,excluded=watch.writer_candidates(cfg,material,industry_auto.EVIDENCE)
    return dict(week=material['week'],discovered=len(material['candidates']),writer_count=len(usable),
                writer_events=[watch.publication_identity(r) for r in usable.values()],excluded=excluded,
                located=sum(bool(r.get('event_locator')) for r in material['candidates']))


def verify_release_record(cfg, path):
    """Held-out original source: do not mix it into the historical candidate pool."""
    source = json.loads(path.read_text())
    url = source['url']
    records = discovery.originals(source['title'], source['body'], url,
                                  date(2026, 11, 23), date(2026, 12, 6))
    rows = [dict(r, id=r['event_locator'], url=url, publisher='腾讯云', score=1) for r in records]
    history = industry.issues(cfg)
    watch.stamp_history(rows, history, '2026-W49')
    material = dict(candidates=rows, start='2026-11-30', end='2026-12-06', recent_events=[])
    eligible, rejected = watch.writer_candidates(cfg, material, industry_auto.EVIDENCE)
    if set(eligible) != {'第 43 次发布'} or rejected.get('第 41 次发布') != '往期已刊登':
        raise ValueError('Official dated sections were lost or repeated')
    return dict(source=url, kind='held-out official sections; not original W49 discovery', rows=[
        dict(heading=r['id'], date=r['date'], page_cited=r['previously_cited_page'],
             event_cited=r['previously_published_event'], identity=watch.publication_identity(r),
             writer_admitted=r['id'] in eligible) for r in rows])


def search_receipts(conn, site):
    receipts = []
    for period, key in (('daily','2026-12-09'), ('weekly','2026-W48')):
        for row in public_items(site/period/(key+'.html')):
            if (row['project'] != 'virtio' and not any(t in row['original'] for t in
                    ('PML state','named CPU models on Arm64','VFIO device migration parallel','DMA access to ECAM'))):
                continue
            items = search.search(conn,row['title'],project=row['project'],category_key=row['category'])['items']
            wanted = f'{period}/{key}.html#'+report_item_anchor(row['project'],row['url'])
            if not any(x['url']==row['url'] and any(r['href']==wanted for r in x['report_refs']) for x in items):
                raise ValueError('Search does not link to its classified original: '+row['url'])
            receipts.append(dict(title=row['title'], project=row['project'], category=row['category'],
                                 source=row['url'], publication=wanted))
    return receipts


def verify(args):
    cfg=load_config(args.config)
    replay=json.loads(args.replay.read_text())
    with closing(db.connect_readonly(args.archive)) as archive, closing(db.connect_readonly(args.raw)) as raw:
        real_topics=topic_receipts(archive,'2026-12-11T00:00:00+00:00')
        searchable=search_receipts(archive,cfg.output_dir) if args.check_search else []
        parts=mail_receipts(raw)
    d=Document((cfg.output_dir/'weekly/2026-W48.html').read_text())
    virtio={}
    for s in d.nodes:
        if s.attrs.get('data-project')!='virtio':
            continue
        for n in d.descendants(s):
            if n.has_class('dyn'):
                a=next(a for t in d.descendants(n) if t.has_class('d-title') for a in d.descendants(t) if a.tag=='a')
                assert n.attrs['id']==report_item_anchor('virtio',a.attrs['href'])
                virtio[a.attrs['href']]=n.attrs['id']
    assert virtio
    failures=Counter()
    for p in replay['periods'].values():
        for c in p['candidates'].values():
            if c.get('fault_kind'):
                failures[c['fault_kind']]+=1
    return dict(policy=engineering.POLICY,snapshot=replay['snapshot'],report=report_projection(replay,cfg.output_dir),
                fault_dispositions=failures,mail=parts,topics=real_topics,weekly_virtio=virtio,
                industry=[industry_receipts(cfg,p) for p in args.desk],search=searchable,
                held_out_official=verify_release_record(cfg,args.official_record) if args.official_record else None)


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    for arg in ('raw','archive','replay','output'):
        ap.add_argument(arg,type=Path)
    ap.add_argument('--desk',type=Path,action='append',default=[])
    ap.add_argument('--official-record',type=Path)
    ap.add_argument('--check-search',action='store_true',help='verify the already rebuilt offline search index')
    ap.add_argument('--config',type=Path,default=Path('config.yaml'))
    args=ap.parse_args()
    data=verify(args)
    args.output.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    if any(r['errors'] for r in data['report'].values()):
        raise SystemExit('Published projection differs from source; see receipts')
