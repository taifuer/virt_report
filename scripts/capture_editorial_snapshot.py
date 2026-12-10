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


def capture(conn, out):
    start, end = '2026-11-29T16:00:00Z', '2026-12-09T16:00:00Z'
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
                   for table in ('items', 'reports', 'item_activity_history')}
        for line in rows:
            table, row = json.loads(line)
            if table not in allowed or not row or not row.keys() <= allowed[table]:
                raise ValueError("Unknown public input field")
            conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", list(row.values()))
            counts[table] += 1
    print(dict(counts))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=("capture", "restore", "list-published", "corrected-editions"))
    ap.add_argument("db", type=Path)
    ap.add_argument("--source", type=Path)
    args = ap.parse_args()
    if args.mode == "restore":
        if not args.source:
            ap.error("restore requires --source")
        restore(args.db, args.source)
    else:
        with closing(db.connect_readonly(args.db)) as conn:
            conn.execute('BEGIN')
            if args.mode == "corrected-editions":
                rows = conn.execute("""SELECT period_key,content_json FROM reports WHERE
                    (period='daily' AND period_key='2026-12-09') OR (period='weekly' AND period_key='2026-W49')""")
                json.dump({key:json.loads(data) for key,data in rows},sys.stdout,ensure_ascii=False)
            elif args.mode == "list-published":
                print(json.dumps({p: report_archive.list_reports(conn, p) for p in ("daily", "weekly", "monthly")},
                                 ensure_ascii=False))
            else:
                with gzip.GzipFile(fileobj=sys.stdout.buffer, mode='wb', compresslevel=3, mtime=0) as out:
                    capture(conn, out)
