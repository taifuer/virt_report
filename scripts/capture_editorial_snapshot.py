"""Stream a bounded, read-only public-input snapshot or restore it into a new DB.

The review boundary is UTC; pre-window mail in an active archive is retained.
Does not export credentials, model calls, metrics or operational tables.
"""
import argparse
from collections import Counter
from contextlib import closing
import gzip
import json
from pathlib import Path
import sys

from virt_report import db, report_archive


def capture(conn, out, start='2026-11-29T16:00:00Z', end='2026-12-09T16:00:00Z'):
    if not start < end:
        raise ValueError("Invalid snapshot interval")
    def emit(table, rows):
        for row in rows:
            out.write((json.dumps([table, dict(row)], ensure_ascii=False, separators=(',', ':'))+'\n').encode())
    keys = {tuple(r) for r in conn.execute('''SELECT DISTINCT source,project,COALESCE(thread_root,native_id)
        FROM items WHERE source != ? AND created_at>=? AND created_at<?''', ('gitlab', start, end))}
    keys.update(tuple(r) for r in conn.execute('''SELECT DISTINCT i.source,i.project,COALESCE(i.thread_root,i.native_id)
        FROM item_activity_history h JOIN items i ON i.id=h.item_id WHERE h.activity_at>=? AND h.activity_at<?''', (start, end)))
    for src, project, root in sorted(keys):
        rows = conn.execute('''SELECT * FROM items WHERE source=? AND project=?
            AND COALESCE(thread_root,native_id)=? AND created_at<? ORDER BY id''', (src, project, root, end)).fetchall()
        emit('items', rows)
        if src == 'gitlab':
            for row in rows:
                emit('item_activity_history', conn.execute(
                    'SELECT * FROM item_activity_history WHERE item_id=? AND activity_at<? ORDER BY id', (row['id'], end)))
    emit('reports', conn.execute("""SELECT * FROM reports WHERE (period='daily' AND
        (period_key BETWEEN '2026-11-14' AND '2026-12-09' OR period_key='2026-07-15')) OR
        (period='weekly' AND period_key='2026-W49') OR (period='monthly' AND period_key='2026-11')
        ORDER BY period,period_key"""))


def restore(destination, source):
    if destination.exists():
        raise FileExistsError(destination)
    counts = Counter()
    with closing(db.connect(destination)) as conn, conn, gzip.open(source, 'rt', encoding='utf-8') as rows:
        allowed = {table: {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
                   for table in ('items', 'reports', 'item_activity_history', 'threads')}
        for line in rows:
            table, row = json.loads(line)
            if table not in allowed or not row or not row.keys() <= allowed[table]:
                raise ValueError("Unknown public input field")
            conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", list(row.values()))
            counts[table] += 1
    print(dict(counts))


def capture_topic_inputs(conn, out):
    """Current topic index inputs, not a historical ranking snapshot. Omit operational data."""
    def emit(table, row):
        out.write((json.dumps([table, dict(row)], ensure_ascii=False, separators=(',', ':'))+'\n').encode())
    for table in ('items', 'threads', 'item_activity_history', 'reports'):
        query = 'SELECT * FROM '+table
        if table == 'item_activity_history':
            # Topics need the last observation, not a rolling history of GitLab descriptions.
            query += ' WHERE id IN (SELECT MAX(id) FROM item_activity_history GROUP BY item_id,activity_at) AND NOT EXISTS (SELECT 1 FROM item_activity_history later WHERE later.item_id=item_activity_history.item_id AND later.activity_at>item_activity_history.activity_at)'
        for record in conn.execute(query):
            row = dict(record)
            if 'raw_json' in row:
                raw = json.loads(row['raw_json'] or '{}')
                row['raw_json'] = json.dumps({k: raw[k] for k in ('state','merged','official_api','message_hash','thread_hash') if k in raw})
            if table == 'reports':
                content = json.loads(row['content_json'])
                if row['period_key'] not in ('2026-12-09','2026-12-10','2026-W48','2026-W49','2026-11'):
                    content = {k:content[k] for k in ('sections','fallback','period','period_key','editorial_policy','top_threads') if k in content}
                    content['top_threads'] = [{k:c[k] for k in ('ref','url','category','category_policy','subject','excerpt','kind','software_project','project') if k in c} for c in content.get('top_threads',[]) if isinstance(c,dict)]
                row['content_json'] = json.dumps(content,ensure_ascii=False,separators=(',',':'))
            emit(table,row)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=("capture", "topic-inputs", "restore", "list-published", "corrected-editions", "published-edition"))
    ap.add_argument("db", type=Path)
    ap.add_argument("--source", type=Path)
    ap.add_argument("--period", choices=("daily","weekly","monthly"))
    ap.add_argument("--key")
    ap.add_argument("--start", default="2026-11-29T16:00:00Z", help="Inclusive UTC archive boundary")
    ap.add_argument("--end", default="2026-12-09T16:00:00Z", help="Exclusive UTC archive boundary")
    args = ap.parse_args()
    if args.mode == "restore":
        if not args.source:
            ap.error("restore requires --source")
        restore(args.db, args.source)
    else:
        with closing(db.connect_readonly(args.db)) as conn:
            conn.execute('BEGIN')
            if args.mode == "published-edition":
                row = db.get_report(conn, args.period,args.key)
                if not row or json.loads(row['content_json']).get('fallback'):
                    raise ValueError('No published edition')
                print(row['content_json'])
            elif args.mode == "corrected-editions":
                rows = conn.execute("""SELECT period_key,content_json FROM reports WHERE
                    (period='daily' AND period_key='2026-12-09') OR (period='weekly' AND period_key='2026-W49')""")
                json.dump({key:json.loads(data) for key,data in rows},sys.stdout,ensure_ascii=False)
            elif args.mode == "list-published":
                print(json.dumps({p: report_archive.list_reports(conn, p) for p in ("daily", "weekly", "monthly")},
                                 ensure_ascii=False))
            else:
                with gzip.GzipFile(fileobj=sys.stdout.buffer, mode='wb', compresslevel=3, mtime=0) as out:
                    if args.mode == 'topic-inputs':
                        capture_topic_inputs(conn, out)
                    else:
                        capture(conn, out, args.start, args.end)
