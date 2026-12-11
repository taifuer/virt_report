"""Refresh reviewed report projections and topic pages from a read-only public snapshot.

Requires the original published edition, not a model rerun or an empty local DB.
Unreviewed archival articles retain their original prose and statistics.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from scripts.export_review_topics import capture, export
from scripts.refresh_static_presentation import Document, refresh_report_html
from virt_report import db, rss
from virt_report.config import load_config
from virt_report.industry import write_text
from virt_report.render import public_pages, render
from virt_report.summarize import periods, report


def refresh(cfg, snapshot, catalog):
    reviewed = {('daily', '2026-12-09'), ('daily', '2026-12-10'),
                ('weekly', '2026-W48'), ('weekly', '2026-W49'), ('monthly', '2026-11')}
    present = {p: {f.stem for f in (cfg.output_dir/p).glob('*.html')} - {'index'}
               for p in ('daily', 'weekly', 'monthly')}
    for p, k in reviewed:
        present[p].add(k)
    lists = {p: [r for r in catalog[p] if r['period_key'] in keys] for p, keys in present.items()}
    with closing(db.connect_readonly(snapshot)) as conn, closing(sqlite3.connect(':memory:')) as feed:
        feed.row_factory = sqlite3.Row
        feed.execute('CREATE TABLE reports(period,period_key,generated_at,content_json)')
        for p, entries in lists.items():
            keys = [r['period_key'] for r in entries]
            if set(keys) != present[p]:
                raise ValueError(f'Missing metadata for {p} archive')
            for i, r in enumerate(entries):
                k = r['period_key']
                path = cfg.output_dir/p/(k+'.html')
                feed.execute('INSERT INTO reports VALUES(?,?,?,?)', (p,k,r['generated_at'],json.dumps(r)))
                if (p,k) in reviewed:
                    record = db.get_report(conn,p,k)
                    edition = json.loads(record['content_json'])
                    if edition.get('fallback') or record['generated_at'] != r['generated_at'] or edition.get('headline') != r['headline']:
                        raise ValueError('Not the published edition: '+k)
                    def link(n):
                        return (dict(label=periods.label(p,keys[n]),url=f'{p}/{keys[n]}.html')
                                if 0 <= n < len(keys) else None)
                    render.render_report(cfg,report.enrich_architectures(edition),dict(prev=link(i+1),next=link(i-1)))
                else:
                    old = path.read_text()
                    new, _ = refresh_report_html(old)
                    if old != new:
                        write_text(path,new)
            render.render_archive(cfg,p,entries)
            write_text(cfg.output_dir/p/'feed.xml',rss.report_feed(feed,cfg,p))
        write_text(cfg.output_dir/'feed.xml',rss.report_feed(feed,cfg))
        render.render_index(cfg,render.build_home_context(lists['daily'],lists['weekly'],lists['monthly'],cfg.timezone,conn=conn))
    for folder in lists:
        for path in (cfg.output_dir/folder/'history').glob('*.html'):
            old = path.read_text()
            doc = Document(old)
            if any(n.tag == 'noscript' for n in doc.nodes):
                continue
            from html import escape
            anchors = [(n.attrs['id'], next((doc.text(h) for h in doc.descendants(n) if h.tag=='h2'), '历史条目'))
                       for n in doc.nodes if n.has_class('archived-record') and n.attrs.get('id')]
            if anchors:
                links = ''.join(f'<p><a href="#{escape(k,quote=True)}">{escape(title)}</a></p>' for k,title in anchors)
                pos = next(n.start for n in doc.nodes if n.has_class('archived-record'))
                write_text(path,old[:pos]+'<noscript><nav aria-label="历史稿目录">'+links+'</nav></noscript>'+old[pos:])
    export(cfg,capture(snapshot))
    public_pages.export_discovery(cfg)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('snapshot',type=Path)
    ap.add_argument('catalog',type=Path)
    ap.add_argument('--config',type=Path,default=Path('config.yaml'))
    args = ap.parse_args()
    refresh(load_config(args.config),args.snapshot,json.loads(args.catalog.read_text()))
