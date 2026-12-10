"""Offline regression checks for collection, publication, and operations."""
import io
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from virt_report import access, coverage, db, maintenance, scheduler, server
from virt_report.config import Config, Render, Storage
from virt_report.locking import process_lock
from virt_report.render import public_pages


def test_overlapping_complete_scans_close_old_gaps_and_manual_window_is_preserved():
    with closing(db.connect(":memory:")) as conn:
        coverage.ensure_schema(conn)
        def at(day):
            return f"2026-11-{day:02d}T00:00:00Z"

        def scan(key, start, end, status):
            coverage.record_scan(conn, key=key, source="ml", project="a", start=start, end=end,
                                 started_at=start, status=status, page_limit=10)

        def retry(start):
            return coverage.source_retry(conn, "new", "ml", "a", start, 10)

        scan("archived", "2026-05-01T00:00:00Z", "2026-06-01T00:00:00Z", "partial")
        assert retry(at(12)) == (False, at(12), 10)
        scan("unfinished", at(1), at(10), "partial")
        scan("part-one", at(1), at(6), "complete")
        assert retry(at(12))[1] == at(6)
        scan("part-two", at(6), at(10), "complete")
        assert retry(at(12)) == (False, at(12), 10)
        assert retry("2026-01-01T00:00:00Z")[1] == "2026-01-01T00:00:00Z"


def test_scheduler_state_keeps_recent_execution_not_lexicographic_order(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    recent = "backup:today"
    state = dict.fromkeys([*(f"weekly:{i}" for i in range(208)), recent])
    scheduler._save_state(path, state)
    assert len(scheduler._load_state(path)) == 200
    assert list(scheduler._load_state(path)) == [*(f"weekly:{i}" for i in range(9, 208)), recent]
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("rename failed")))
    with pytest.raises(OSError):
        scheduler._save_state(path, {**state, "daily:tomorrow": None})
    assert list(scheduler._load_state(path))[-1] == recent
    sunday = datetime(2026, 11, 29, 0, 2, tzinfo=timezone.utc)
    for weekday in ("0", "7", "6-7", "1,7"):
        assert scheduler.cron_matches("*/5,2 * * * " + weekday, sunday)
    assert not scheduler.cron_matches("*/5,3 * * * *", sunday)


def test_restore_preserves_original_if_final_rename_fails(tmp_path, monkeypatch):
    path = tmp_path / "db"
    with closing(db.connect(path)) as conn:
        conn.execute("CREATE TABLE original(note)")
    archive, _ = maintenance.backup_database(path, tmp_path / "snapshot.gz")
    # Preserve a genuine WAL-only commit, like an offline DB after a power cut.
    live = tmp_path / "writer.db"
    shutil.copyfile(path, live)
    with closing(db.connect(live)) as conn:
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO original VALUES ('after backup')")
        conn.commit()
        shutil.copyfile(live, path)
        shutil.copyfile(str(live) + "-wal", str(path) + "-wal")
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as main_file:
        assert main_file.execute("SELECT COUNT(*) FROM original").fetchone()[0] == 0
    replace = os.replace

    def fail_final(src, dst):
        if Path(dst) == path:
            raise OSError("simulated filesystem failure")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_final)
    with process_lock(tmp_path / "fetch.lock"), pytest.raises(RuntimeError, match="运行"):
        maintenance.restore_database(path, archive, force=True)
    with pytest.raises(OSError, match="filesystem failure"):
        maintenance.restore_database(path, archive, force=True)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT note FROM original").fetchone()[0] == "after backup"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_schema_runs_once_and_preserves_user_data(tmp_path, monkeypatch):
    path = tmp_path / "schema.db"
    with closing(db.connect(path)) as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    monkeypatch.setattr(db, "_initialize_schema", lambda *_: pytest.fail("repeated schema migration"))
    with closing(db.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    with closing(db.connect_readonly(path)) as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000


@pytest.mark.parametrize("length,expected", [(None, 400), ("-1", 400), ("many", 400), ("4097", 413)])
def test_login_rejects_invalid_framing_without_read(tmp_path, monkeypatch, length, expected):
    monkeypatch.setenv("METRICS_ACCESS_KEY", "test-only")
    handler = object.__new__(server.make_handler(Config(storage=Storage(tmp_path / "unused"))))
    handler.path, handler.headers = "/metrics/login", Message()
    if length is not None:
        handler.headers["Content-Length"] = length
    handler.wfile = io.BytesIO()
    statuses, headers = [], {}
    handler.send_response = statuses.append
    handler.send_header = headers.__setitem__
    handler.end_headers = lambda: None
    handler.do_POST()
    assert statuses == [expected] and headers["Cache-Control"] == "private, no-store"
    assert "ETag" not in headers


def test_login_budget_expires_and_other_clients_are_independent(monkeypatch):
    clock = [10]
    monkeypatch.setattr(access.time, "monotonic", lambda: clock[0])
    budget = access.LoginBudget(limit=2, window=15)
    assert [budget.reserve("one") for _ in range(3)] == [0, 0, 15]
    assert budget.reserve("two") == 0
    clock[0] += 16
    assert budget.reserve("one") == 0
    budget.clear("one")
    assert budget.reserve("one") == 0


def test_protected_api_rejects_over_budget_without_opening_database(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_ACCESS_KEY", "test-only")
    cfg = Config(storage=Storage(tmp_path / "unused"))
    handler = object.__new__(server.make_handler(cfg))
    handler.path = "/api/metrics"
    handler.client_address = ("127.0.0.1", 1000)
    handler.headers = {"Authorization": "Bearer invalid"}
    replies = []
    handler._send = lambda code, _body, _head, _content_type, headers: replies.append((code, headers))
    for _ in range(9):
        handler._dispatch(head_only=True)
    assert [code for code, _ in replies] == [401] * 8 + [429]
    assert int(replies[-1][1]["Retry-After"]) > 0 and not cfg.db_path.exists()


def test_discovery_excludes_operations_redirects_and_unpublished(tmp_path):
    cfg = Config(render=Render(output_dir=tmp_path, site_url="https://example.test"))
    for filename, head in [("mechanisms.html", ""), ("about.html", ""), ("metrics.html", ""),
                           ("daily/2026-11-02.html", '<meta name="robots" content="noindex">')]:
        path = tmp_path / filename
        path.parent.mkdir(exist_ok=True)
        public_pages.write(cfg, path, f"<head><title>A &amp; B</title>{head}</head><main></main>")
    public_pages.export_discovery(cfg)
    assert [e.text for e in ET.parse(tmp_path / "sitemap.xml").iterfind(".//{*}loc")] == [
        "https://example.test/about.html", "https://example.test/mechanisms.html"]
    assert "Sitemap: https://example.test/sitemap.xml" in (tmp_path / "robots.txt").read_text()
    page = (tmp_path / "about.html").read_text()
    assert public_pages.document(page, "about.html", cfg.render.site_url) == page
    assert 'content="A &amp; B"' in page
    cfg.render.site_url = ""
    public_pages.export_discovery(cfg)
    assert not (tmp_path / "sitemap.xml").exists()


def test_partial_http_stream_never_replaces_a_complete_mailbox(tmp_path, monkeypatch):
    from virt_report.collectors import mbox
    path = tmp_path / "2026-11.mbox"
    path.write_bytes(b"old mailbox")
    requests = []

    class Response:
        status_code = 200
        headers = {"Content-Length": "32"}
        def iter_content(self, chunk_size):
            yield b"partial"
        def close(self):
            pass

    def get(_url, **kwargs):
        requests.append(kwargs)
        return Response()

    monkeypatch.setattr(mbox.base, "http_get", get)
    assert mbox._download("https://example.test", "2026-11", path) == (True, False)
    assert path.read_bytes() == b"old mailbox"
    assert len(requests) == 2
    assert all(r["stream"] and r["headers"]["Accept-Encoding"] == "identity" for r in requests)


def test_git_batch_reader_preserves_rfc822_message_boundaries(monkeypatch, tmp_path):
    from virt_report.collectors import lore_git
    commits = [f"{i:040x}" for i in range(19)]
    calls = []

    def fake_git(args, git_dir, data):
        assert args == ["cat-file", "--batch"] and git_dir == tmp_path
        ids = data.decode().splitlines()
        calls.append(len(ids))
        payload = bytearray()
        for ref in ids:
            msg = f"Subject: {ref[:-2]}\n\nShared body\nwith multiple lines".encode()
            payload.extend(f"blob-id blob {len(msg)}\n".encode() + msg + b"\n")
        return bytes(payload)

    monkeypatch.setattr(lore_git, "_run_git", fake_git)
    assert [str(mail["Subject"]) for _, mail in lore_git._messages(tmp_path, commits)] == commits
    assert calls == [16, 3]
