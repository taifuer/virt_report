"""SQLite 存储层。

所有时间戳以 UTC ISO8601 字符串存储。表设计:

- items: 归一化后的所有条目 (邮件/issue/MR/note)，UNIQUE(source, native_id) 去重
- threads: 线程/issue 聚合视图 (处理层物化)
- reports: 已生成报告 (period + period_key 唯一)
- fetch_state: 每个源的增量游标
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,          -- ml | gitlab
    project       TEXT NOT NULL,          -- qemu-devel | libvirt | ...
    native_id     TEXT NOT NULL,          -- ML: message_id; GL: 'issue:891' etc.
    message_id    TEXT,                   -- ML message-id (GL 为空)
    in_reply_to   TEXT,                   -- ML in-reply-to
    thread_root   TEXT,                   -- 线程根 message-id (处理层填)
    author        TEXT,
    subject       TEXT,
    kind          TEXT,                   -- patch|rfc|discussion|issue|mr|note|bug
    created_at    TEXT NOT NULL,          -- UTC ISO8601
    updated_at    TEXT NOT NULL,          -- UTC ISO8601
    activity_at   TEXT NOT NULL,          -- ML=created_at; GitLab=最近活动时间
    url           TEXT,
    labels        TEXT,                   -- JSON array
    body_excerpt  TEXT,
    body_text     TEXT,
    raw_json      TEXT,
    first_fetched_at TEXT NOT NULL,
    UNIQUE(source, project, native_id)
);

CREATE TABLE IF NOT EXISTS threads (
    thread_key        TEXT PRIMARY KEY,   -- source:project:root_id
    subject           TEXT,
    source            TEXT NOT NULL,
    project           TEXT NOT NULL,
    kind              TEXT,
    message_count     INTEGER DEFAULT 0,
    participant_count INTEGER DEFAULT 0,
    patch_count       INTEGER DEFAULT 0,
    first_seen        TEXT,
    last_seen         TEXT,
    salience_score    REAL DEFAULT 0,
    topic_tag         TEXT,
    summary_cached    TEXT,
    url               TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    period        TEXT NOT NULL,          -- daily | weekly | monthly
    period_key    TEXT NOT NULL,          -- 2026-07-12 | 2026-W28 | 2026-07
    tz            TEXT,
    generated_at  TEXT NOT NULL,
    content_json  TEXT NOT NULL,
    html_path     TEXT,
    item_count    INTEGER DEFAULT 0,
    model         TEXT,
    PRIMARY KEY (period, period_key)
);

CREATE TABLE IF NOT EXISTS report_generation_state (
    period        TEXT NOT NULL,          -- daily | weekly | monthly
    period_key    TEXT NOT NULL,
    status        TEXT NOT NULL,          -- running | retry_wait | failed
    attempt       INTEGER NOT NULL DEFAULT 1,
    scheduled_at  TEXT,
    updated_at    TEXT NOT NULL,
    retry_at      TEXT,
    error         TEXT,
    PRIMARY KEY (period, period_key)
);

CREATE TABLE IF NOT EXISTS fetch_state (
    source        TEXT NOT NULL,
    project       TEXT NOT NULL,
    last_fetch_at TEXT,
    last_seen_id  TEXT,
    PRIMARY KEY (source, project)
);

CREATE TABLE IF NOT EXISTS fetch_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    project       TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT NOT NULL,
    success       INTEGER NOT NULL,
    complete      INTEGER NOT NULL DEFAULT 0,
    new_count     INTEGER NOT NULL DEFAULT 0,
    requested_since TEXT,
    coverage_start TEXT,
    coverage_end   TEXT,
    error         TEXT
);
CREATE INDEX IF NOT EXISTS idx_fetch_runs_source
    ON fetch_runs(source, project, finished_at);

CREATE TABLE IF NOT EXISTS topic_indexed_threads (
    thread_key        TEXT PRIMARY KEY,
    indexed_last_seen TEXT,
    rule_version      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS topic_entries (
    topic_key       TEXT NOT NULL,
    thread_key      TEXT NOT NULL,
    project         TEXT NOT NULL,
    source          TEXT NOT NULL,
    title           TEXT NOT NULL,
    url             TEXT,
    summary         TEXT,
    activity_at     TEXT,
    category        TEXT,
    architectures   TEXT,
    cve_ids         TEXT,
    security_type   TEXT,
    status          TEXT,
    PRIMARY KEY (topic_key, thread_key)
);
CREATE INDEX IF NOT EXISTS idx_topic_entries_activity
    ON topic_entries(topic_key, activity_at DESC);

CREATE TABLE IF NOT EXISTS topic_snapshots (
    topic_key       TEXT PRIMARY KEY,
    rule_version    INTEGER NOT NULL,
    generated_at    TEXT NOT NULL,
    content_json    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduler_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    identity      TEXT NOT NULL,
    job_name      TEXT NOT NULL,
    scheduled_at  TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,
    attempt       INTEGER NOT NULL DEFAULT 1,
    exit_code     INTEGER,
    error         TEXT
);
CREATE INDEX IF NOT EXISTS idx_scheduler_runs_identity
    ON scheduler_runs(identity, started_at DESC);

CREATE TABLE IF NOT EXISTS conference_editions (
    venue         TEXT NOT NULL,
    year          INTEGER NOT NULL,
    source_url    TEXT,
    fetched_at    TEXT NOT NULL,
    source_status TEXT NOT NULL DEFAULT 'ok',
    paper_count   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (venue, year)
);

CREATE TABLE IF NOT EXISTS conference_papers (
    paper_id      TEXT PRIMARY KEY,
    venue         TEXT NOT NULL,
    year          INTEGER NOT NULL,
    title         TEXT NOT NULL,
    authors_json  TEXT NOT NULL DEFAULT '[]',
    affiliations_json TEXT NOT NULL DEFAULT '[]',
    institutions_json TEXT NOT NULL DEFAULT '[]',
    affiliation_source TEXT,
    affiliation_source_url TEXT,
    affiliation_verified_at TEXT,
    abstract      TEXT,
    abstract_checked_at TEXT,
    abstract_status TEXT,
    doi           TEXT,
    official_url  TEXT,
    source_url    TEXT,
    fetched_at    TEXT NOT NULL,
    raw_json      TEXT
);
CREATE INDEX IF NOT EXISTS idx_conference_papers_year
    ON conference_papers(year DESC, venue);

CREATE TABLE IF NOT EXISTS conference_reviews (
    paper_id           TEXT PRIMARY KEY,
    relevance          TEXT NOT NULL,
    relevance_reason   TEXT,
    relation           TEXT,
    topics_json        TEXT NOT NULL DEFAULT '[]',
    architectures_json TEXT NOT NULL DEFAULT '[]',
    introduction_zh    TEXT,
    commentary         TEXT,
    representative     INTEGER NOT NULL DEFAULT 0,
    reviewed_at        TEXT NOT NULL,
    FOREIGN KEY (paper_id) REFERENCES conference_papers(paper_id)
        ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_conference_reviews_relevance
    ON conference_reviews(relevance, representative);

CREATE TABLE IF NOT EXISTS search_documents (
    document_key   TEXT PRIMARY KEY,
    thread_key     TEXT,
    project        TEXT NOT NULL,
    project_label  TEXT NOT NULL,
    source         TEXT NOT NULL,
    source_label   TEXT NOT NULL,
    kind           TEXT,
    category       TEXT NOT NULL DEFAULT 'other',
    architectures  TEXT NOT NULL DEFAULT '[]',
    topics         TEXT NOT NULL DEFAULT '[]',
    original_title TEXT NOT NULL,
    title_zh       TEXT,
    summary         TEXT,
    impact          TEXT,
    search_text     TEXT NOT NULL,
    first_seen      TEXT,
    last_seen       TEXT,
    url             TEXT,
    curated         INTEGER NOT NULL DEFAULT 0,
    salience_score  REAL NOT NULL DEFAULT 0,
    report_refs     TEXT NOT NULL DEFAULT '[]',
    indexed_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_search_documents_filters
    ON search_documents(curated, project, category, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_search_documents_architectures
    ON search_documents(architectures);

CREATE VIRTUAL TABLE IF NOT EXISTS search_documents_fts USING fts5(
    document_key UNINDEXED,
    title_zh,
    original_title,
    summary,
    impact,
    tags,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS search_index_state (
    singleton      INTEGER PRIMARY KEY CHECK (singleton = 1),
    refreshed_at   TEXT NOT NULL,
    document_count INTEGER NOT NULL,
    curated_count  INTEGER NOT NULL
);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    from virt_report.locking import process_lock
    lock = (nullcontext() if version == SCHEMA_VERSION or str(db_path) == ":memory:" else
            process_lock(Path(str(db_path) + ".schema.lock"), blocking=True))
    try:
        with lock:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"数据库版本 {version} 高于当前程序支持的版本")
            conn.execute("PRAGMA journal_mode=WAL;")
            if version == 0:
                _initialize_schema(conn)
            if version < 2:
                with transaction(conn):
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("""CREATE TABLE IF NOT EXISTS report_revisions (
                        period TEXT, period_key TEXT, digest TEXT, generated_at TEXT NOT NULL,
                        replaced_at TEXT NOT NULL, content_json TEXT NOT NULL,
                        PRIMARY KEY(period,period_key,digest))""")
                    fields = {r[1] for r in conn.execute("PRAGMA table_info(topic_entries)")}
                    for field in ("author", "archive_key"):
                        if field not in fields:
                            conn.execute(f"ALTER TABLE topic_entries ADD COLUMN {field} TEXT")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_topic_archive ON topic_entries(archive_key)")
                    conn.execute("PRAGMA user_version=2")
            if version < 3:
                with transaction(conn):
                    conn.execute("BEGIN IMMEDIATE")
                    fields = {r[1] for r in conn.execute("PRAGMA table_info(topic_entries)")}
                    for field in ("crosspost_key", "target_proof"):
                        if field not in fields:
                            conn.execute(f"ALTER TABLE topic_entries ADD COLUMN {field} TEXT")
                    conn.execute("PRAGMA user_version=3")
    except BaseException:
        conn.close()
        raise
    return conn


def _initialize_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate_items_v2(conn)
    if "body_text" not in {row[1] for row in conn.execute("PRAGMA table_info(items)")}:
        conn.execute("ALTER TABLE items ADD COLUMN body_text TEXT")
    _migrate_activity_history(conn)
    _migrate_conference_metadata(conn)
    conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_items_created ON items(created_at);
        CREATE INDEX IF NOT EXISTS idx_items_activity ON items(activity_at);
        CREATE INDEX IF NOT EXISTS idx_items_source_project_activity ON items(source, project, activity_at);
        CREATE INDEX IF NOT EXISTS idx_items_thread  ON items(thread_root);
        CREATE INDEX IF NOT EXISTS idx_items_project ON items(project);
        CREATE INDEX IF NOT EXISTS idx_items_thread_context
            ON items(source, project, COALESCE(thread_root,native_id), created_at);
        CREATE INDEX IF NOT EXISTS idx_items_project_created
            ON items(project, created_at);
        CREATE TABLE IF NOT EXISTS llm_call_logs (
            call_id TEXT PRIMARY KEY, scope TEXT NOT NULL, period_key TEXT NOT NULL,
            snapshot_json TEXT NOT NULL
        );
        PRAGMA user_version=1;
    """)


def connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing database without schema work or a write transaction.

    Server startup initializes the schema through ``connect``. Request readers
    use a fresh connection so commits from the collector remain immediately
    visible, while WAL permits reads during an unrelated write transaction.
    """
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _migrate_activity_history(conn: sqlite3.Connection) -> None:
    """Keep GitLab observations without inventing the missing historical state.

    Legacy ``updated_at`` and ``created_at`` prove activity, not what the title,
    description or issue state used to be. Their initial migration records are
    explicitly untrusted for historical content. Future collector observations
    are immutable snapshots at the source's last-update timestamp.
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS item_activity_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            activity_at TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            event_kind TEXT NOT NULL,
            provenance TEXT NOT NULL,
            snapshot_known INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            UNIQUE(item_id, activity_at, event_kind, fingerprint)
        );
        CREATE INDEX IF NOT EXISTS idx_item_activity_window
            ON item_activity_history(activity_at, item_id);
        CREATE INDEX IF NOT EXISTS idx_item_activity_object
            ON item_activity_history(item_id, activity_at, id);
    """)
    missing = conn.execute(
        "SELECT * FROM items WHERE source='gitlab' AND NOT EXISTS "
        "(SELECT 1 FROM item_activity_history h WHERE h.item_id=items.id)"
    ).fetchall()
    if missing:
        with transaction(conn):
            for row in missing:
                _record_item_activity(conn, dict(row), known=False,
                                      provenance="legacy")


def _record_item_activity(conn: sqlite3.Connection, item: dict[str, Any], *,
                          known: bool, provenance: str) -> None:
    """Append idempotent observations inside the caller's item transaction."""
    payload = json.dumps(item, ensure_ascii=False, sort_keys=True)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    observed_at = now_utc_iso()
    conn.execute(
        "INSERT OR IGNORE INTO item_activity_history "
        "(item_id,activity_at,observed_at,event_kind,provenance,snapshot_known,"
        "payload_json,fingerprint) VALUES (?,?,?,?,?,?,?,?)",
        (item["id"], item["activity_at"], observed_at, "snapshot", provenance,
         int(known), payload, fingerprint + (":known" if known else ":unknown")),
    )
    # Creation is an independently known event, but a later description/state
    # cannot be attributed to creation. One such fact per object suffices.
    if item["created_at"] < item["activity_at"]:
        conn.execute(
            "INSERT OR IGNORE INTO item_activity_history "
            "(item_id,activity_at,observed_at,event_kind,provenance,snapshot_known,"
            "payload_json,fingerprint) VALUES (?,?,?,?,?,?,?,?)",
            (item["id"], item["created_at"], observed_at, "creation", provenance,
             0, payload, "creation"),
        )


def _activity_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    """Decode a saved observation; strip mutable content when history is unknown."""
    item = json.loads(row["payload_json"])
    # Some genuine pre-body-text GitLab observations have an excerpt only.
    # Never fill an old observation from today's mutable description.
    item.setdefault("body_text", "")
    item["activity_at"] = row["activity_at"]
    item["history_known"] = bool(row["snapshot_known"])
    item["history_note"] = ""
    item["history_provenance"] = row["provenance"]
    if not item["history_known"]:
        item.update({
            "subject": f"GitLab {item['native_id']}（历史内容未保存）",
            "kind": "mr" if item["native_id"].startswith("mr:") else "issue",
            "body_excerpt": "", "body_text": "", "raw_json": "{}", "labels": "[]", "author": None,
            "updated_at": row["activity_at"],
            "history_note": "该时间点仅有活动时间记录，历史标题、正文和状态未保存。",
        })
    return item


def _migrate_conference_metadata(conn: sqlite3.Connection) -> None:
    """Add provenance and discovery checkpoints without rewriting old records."""
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(conference_papers)"
    )}
    additions = {
        "affiliations_json": "TEXT NOT NULL DEFAULT '[]'",
        "institutions_json": "TEXT NOT NULL DEFAULT '[]'",
        "affiliation_source": "TEXT",
        "affiliation_source_url": "TEXT",
        "affiliation_verified_at": "TEXT",
        "abstract_checked_at": "TEXT",
        "abstract_status": "TEXT",
    }
    missing = [(name, declaration) for name, declaration in additions.items()
               if name not in columns]
    if not missing:
        return
    with transaction(conn):
        for name, declaration in missing:
            conn.execute(
                f"ALTER TABLE conference_papers ADD COLUMN {name} {declaration}"
            )


def _migrate_items_v2(conn: sqlite3.Connection) -> None:
    """迁移旧 items 表：项目级唯一键，并补齐统一活动时间。

    SQLite 不能直接修改 UNIQUE 约束，所以仅在检测到旧表时原子重建。
    线程表是物化数据，后续 fetch/报告流程会全量重建，无需在此迁移。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    table_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='items'"
    ).fetchone()
    table_sql = (table_sql_row[0] if table_sql_row else "").lower().replace(" ", "")
    has_project_unique = "unique(source,project,native_id)" in table_sql
    if "activity_at" in cols and has_project_unique:
        return

    with transaction(conn):
        conn.execute("ALTER TABLE items RENAME TO items_legacy")
        conn.execute("""
            CREATE TABLE items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                project TEXT NOT NULL,
                native_id TEXT NOT NULL,
                message_id TEXT,
                in_reply_to TEXT,
                thread_root TEXT,
                author TEXT,
                subject TEXT,
                kind TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                activity_at TEXT NOT NULL,
                url TEXT,
                labels TEXT,
                body_excerpt TEXT,
                raw_json TEXT,
                first_fetched_at TEXT NOT NULL,
                UNIQUE(source, project, native_id)
            )
        """)
        activity_expr = (
            "COALESCE(activity_at, CASE WHEN source='gitlab' THEN updated_at ELSE created_at END)"
            if "activity_at" in cols else
            "CASE WHEN source='gitlab' THEN updated_at ELSE created_at END"
        )
        conn.execute(f"""
            INSERT INTO items (
                id, source, project, native_id, message_id, in_reply_to, thread_root,
                author, subject, kind, created_at, updated_at, activity_at, url,
                labels, body_excerpt, raw_json, first_fetched_at
            )
            SELECT id, source, project, native_id, message_id, in_reply_to, thread_root,
                   author, subject, kind, created_at, updated_at, {activity_expr}, url,
                   labels, body_excerpt, raw_json, first_fetched_at
            FROM items_legacy
        """)
        conn.execute("DROP TABLE items_legacy")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def start_scheduler_run(conn: sqlite3.Connection, *, identity: str, job_name: str,
                        scheduled_at: str, attempt: int) -> int:
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO scheduler_runs "
            "(identity,job_name,scheduled_at,started_at,status,attempt) "
            "VALUES (?,?,?,?,?,?)",
            (identity, job_name, scheduled_at, now_utc_iso(), "running", attempt),
        )
    return int(cursor.lastrowid)


def finish_scheduler_run(conn: sqlite3.Connection, run_id: int, *, status: str,
                         exit_code: int | None = None, error: str | None = None) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE scheduler_runs SET finished_at=?,status=?,exit_code=?,error=? "
            "WHERE id=?", (now_utc_iso(), status, exit_code, error, run_id),
        )


def interrupt_stale_scheduler_runs(conn: sqlite3.Connection) -> int:
    """Close runs left active when the previous scheduler process stopped."""
    with transaction(conn):
        cursor = conn.execute(
            "UPDATE scheduler_runs SET finished_at=?,status='interrupted',"
            "exit_code=NULL,error=? WHERE status='running' AND finished_at IS NULL",
            (now_utc_iso(), "调度进程重启，原任务未完成"),
        )
    return int(cursor.rowcount)


def set_report_generation_state(
    conn: sqlite3.Connection,
    period: str,
    period_key: str,
    *,
    status: str,
    attempt: int = 1,
    scheduled_at: str | None = None,
    retry_at: str | None = None,
    error: str | None = None,
) -> None:
    """记录尚未正式发布的周期报告生成状态。"""
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO report_generation_state (
                period,period_key,status,attempt,scheduled_at,updated_at,retry_at,error
            ) VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(period,period_key) DO UPDATE SET
                status=excluded.status,
                attempt=excluded.attempt,
                scheduled_at=COALESCE(excluded.scheduled_at,
                                      report_generation_state.scheduled_at),
                updated_at=excluded.updated_at,
                retry_at=excluded.retry_at,
                error=excluded.error
            """,
            (period, period_key, status, attempt, scheduled_at, now_utc_iso(),
             retry_at, error),
        )


def get_report_generation_state(
    conn: sqlite3.Connection, period: str, period_key: str,
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM report_generation_state WHERE period=? AND period_key=?",
        (period, period_key),
    ).fetchone()


def list_report_generation_states(
    conn: sqlite3.Connection, period: str | None = None,
) -> list[sqlite3.Row]:
    if period:
        return conn.execute(
            "SELECT * FROM report_generation_state WHERE period=? "
            "ORDER BY period_key DESC", (period,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM report_generation_state "
        "ORDER BY period,period_key DESC"
    ).fetchall()


def clear_report_generation_state(
    conn: sqlite3.Connection, period: str, period_key: str,
) -> None:
    with transaction(conn):
        conn.execute(
            "DELETE FROM report_generation_state WHERE period=? AND period_key=?",
            (period, period_key),
        )


def upsert_item(conn: sqlite3.Connection, item: dict[str, Any]) -> bool:
    """插入或更新一条 item。返回 True 表示新增，False 表示已存在(仅更新)。"""
    with transaction(conn):
        return _upsert_item(conn, item)


def upsert_items(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> int:
    """Commit one bounded batch, keeping each GitLab observation with its item."""
    with transaction(conn):
        return sum(_upsert_item(conn, item) for item in items)


def _upsert_item(conn: sqlite3.Connection, item: dict[str, Any]) -> bool:
    existed = item_exists(conn, item["source"], item["project"], item["native_id"])
    labels = item.get("labels") or []
    raw = item.get("raw_json")
    params = {
        "source": item["source"],
        "project": item["project"],
        "native_id": item["native_id"],
        "message_id": item.get("message_id"),
        "in_reply_to": item.get("in_reply_to"),
        "thread_root": item.get("thread_root"),
        "author": item.get("author"),
        "subject": item.get("subject"),
        "kind": item.get("kind"),
        "created_at": item["created_at"],
        "updated_at": item["updated_at"],
        "activity_at": item.get("activity_at") or (
            item["updated_at"] if item["source"] == "gitlab" else item["created_at"]
        ),
        "url": item.get("url"),
        "labels": json.dumps(labels, ensure_ascii=False),
        "body_excerpt": item.get("body_excerpt"),
        "body_text": item.get("body_text"),
        "raw_json": json.dumps(raw, ensure_ascii=False) if raw is not None else None,
        "first_fetched_at": item.get("first_fetched_at") or now_utc_iso(),
    }
    conn.execute(
        """
        INSERT INTO items (
            source, project, native_id, message_id, in_reply_to, thread_root,
            author, subject, kind, created_at, updated_at, activity_at, url, labels,
            body_excerpt, body_text, raw_json, first_fetched_at
        ) VALUES (
            :source, :project, :native_id, :message_id, :in_reply_to, :thread_root,
            :author, :subject, :kind, :created_at, :updated_at, :activity_at, :url, :labels,
            :body_excerpt, :body_text, :raw_json, :first_fetched_at
        )
        ON CONFLICT(source, project, native_id) DO UPDATE SET
            updated_at = excluded.updated_at,
            activity_at = excluded.activity_at,
            subject = COALESCE(NULLIF(excluded.subject, ''), items.subject),
            author = COALESCE(NULLIF(excluded.author, ''), items.author),
            kind = COALESCE(NULLIF(excluded.kind, ''), items.kind),
            url = COALESCE(NULLIF(excluded.url, ''), items.url),
            body_excerpt = COALESCE(NULLIF(excluded.body_excerpt, ''), items.body_excerpt),
            body_text = COALESCE(NULLIF(excluded.body_text, ''), items.body_text),
            raw_json = COALESCE(excluded.raw_json, items.raw_json),
            labels = excluded.labels
        WHERE items.source != 'gitlab' OR excluded.activity_at >= items.activity_at
        """,
        params,
    )
    if params["source"] == "gitlab":
        stored = conn.execute(
            "SELECT * FROM items WHERE source=? AND project=? AND native_id=?",
            (params["source"], params["project"], params["native_id"]),
        ).fetchone()
        # Archive the observation itself, not a COALESCE-merged current
        # object: a cleared description is meaningful, and older fetches
        # must never inherit newer labels/body/state.
        snapshot = {
            **params, "id": stored["id"],
            "first_fetched_at": stored["first_fetched_at"],
            "thread_root": params["thread_root"] or params["native_id"],
        }
        _record_item_activity(conn, snapshot, known=True, provenance="collector")
    return not existed


def item_exists(conn: sqlite3.Connection, source: str, project: str, native_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM items WHERE source=? AND project=? AND native_id=? LIMIT 1",
        (source, project, native_id),
    ).fetchone()
    return row is not None


def get_items_in_window(
    conn: sqlite3.Connection,
    start_utc: str,
    end_utc: str,
    source: str | None = None,
    kinds: list[str] | None = None,
) -> list[sqlite3.Row]:
    """取 [start, end) UTC 时间窗内的 items (按 created_at)。"""
    sql = "SELECT * FROM items WHERE created_at >= ? AND created_at < ?"
    params: list[Any] = [start_utc, end_utc]
    if source:
        sql += " AND source = ?"
        params.append(source)
    if kinds:
        placeholders = ",".join("?" * len(kinds))
        sql += f" AND kind IN ({placeholders})"
        params.extend(kinds)
    sql += " ORDER BY created_at ASC"
    return conn.execute(sql, params).fetchall()


def get_activity_items_in_window(
    conn: sqlite3.Connection,
    start_utc: str,
    end_utc: str,
) -> list[dict[str, Any]]:
    """Return distinct active objects in [start, end), never their future state.

    Mail is immutable and selected by send time. GitLab updates are observations,
    not individual comments: each issue/MR counts once per window, using its
    latest recorded snapshot within that window. Missing legacy history remains
    explicitly unknown instead of borrowing the current object's state.
    """
    return _activity_items_in_window(conn, start_utc, end_utc)


def _activity_items_in_window(
    conn: sqlite3.Connection, start_utc: str, end_utc: str,
    projects: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    project_sql = ""
    params: list[Any] = [start_utc, end_utc]
    if projects is not None:
        if not projects:
            return []
        project_sql = " AND i.project IN (" + ",".join("?" for _ in projects) + ")"
        params.extend(projects)
    rows = conn.execute(
        "SELECT i.* FROM items i WHERE i.source!='gitlab' "
        "AND i.created_at>=? AND i.created_at<?" + project_sql,
        params,
    ).fetchall()
    items = [{**dict(row), "activity_at": row["created_at"],
              "history_known": True, "history_note": ""} for row in rows]
    snapshots = conn.execute(
        "SELECT h.* FROM item_activity_history h JOIN items i ON i.id=h.item_id "
        "WHERE h.activity_at>=? AND h.activity_at<?" + project_sql +
        " ORDER BY h.activity_at,h.snapshot_known,h.id", params,
    ).fetchall()
    latest = {row["item_id"]: row for row in snapshots}
    items.extend(_activity_snapshot(row) for row in latest.values())
    return sorted(items, key=lambda item: (item["activity_at"], item["id"]))


def get_thread_items_as_of(
    conn: sqlite3.Connection, row: Any, end_utc: str,
) -> list[dict[str, Any]]:
    """Read root/background and replies strictly before a report's end.

    The root may predate the reporting period. GitLab returns the latest saved
    state as of that end, including an explicit unknown-history marker for a
    legacy/creation-only observation. It never falls back to the current object.
    """
    archive_key = dict(row).get("archive_thread_key") or row["thread_key"]
    root = archive_key.split(":", 2)[-1]
    if row["source"] != "gitlab":
        messages = [
            {**dict(item), "history_known": True, "history_note": ""}
            for item in conn.execute(
                "SELECT * FROM items WHERE source=? AND project=? "
                "AND COALESCE(thread_root,native_id)=? AND created_at<? "
                "ORDER BY created_at,id",
                (row["source"], row["project"], root, end_utc),
            )
        ]
        if revision := dict(row).get("revision_root"):
            from .processing.revisions import split
            if messages:
                first = next((m for m in messages if root in (m["native_id"], m.get("message_id"))), messages[0])
                return next((group for head, group in split(first, messages) if head["native_id"] == revision), [])
        return messages
    snapshots = conn.execute(
        "SELECT h.* FROM item_activity_history h JOIN items i ON i.id=h.item_id "
        "WHERE i.source=? AND i.project=? AND COALESCE(i.thread_root,i.native_id)=? "
        "AND h.activity_at<? ORDER BY h.activity_at,h.snapshot_known,h.id",
        (row["source"], row["project"], root, end_utc),
    ).fetchall()
    latest = {item["item_id"]: item for item in snapshots}
    return sorted((_activity_snapshot(item) for item in latest.values()),
                  key=lambda item: (item["activity_at"], item["id"]))


def upsert_thread(conn: sqlite3.Connection, t: dict[str, Any]) -> None:
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO threads (
                thread_key, subject, source, project, kind, message_count,
                participant_count, patch_count, first_seen, last_seen,
                salience_score, topic_tag, summary_cached, url
            ) VALUES (
                :thread_key, :subject, :source, :project, :kind, :message_count,
                :participant_count, :patch_count, :first_seen, :last_seen,
                :salience_score, :topic_tag, :summary_cached, :url
            )
            ON CONFLICT(thread_key) DO UPDATE SET
                subject = COALESCE(excluded.subject, threads.subject),
                kind = COALESCE(excluded.kind, threads.kind),
                message_count = excluded.message_count,
                participant_count = excluded.participant_count,
                patch_count = excluded.patch_count,
                first_seen = excluded.first_seen,
                last_seen = excluded.last_seen,
                salience_score = excluded.salience_score,
                topic_tag = COALESCE(excluded.topic_tag, threads.topic_tag),
                url = COALESCE(excluded.url, threads.url)
            """,
            {
                "thread_key": t["thread_key"],
                "subject": t.get("subject"),
                "source": t["source"],
                "project": t.get("project"),
                "kind": t.get("kind"),
                "message_count": t.get("message_count", 0),
                "participant_count": t.get("participant_count", 0),
                "patch_count": t.get("patch_count", 0),
                "first_seen": t.get("first_seen"),
                "last_seen": t.get("last_seen"),
                "salience_score": t.get("salience_score", 0.0),
                "topic_tag": t.get("topic_tag"),
                "summary_cached": t.get("summary_cached"),
                "url": t.get("url"),
            },
        )


def get_top_threads(
    conn: sqlite3.Connection,
    start_utc: str,
    end_utc: str,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Rank threads with activity in the window using only window-local signals."""
    return _top_threads_in_window(conn, start_utc, end_utc, None, limit)


def get_top_threads_for_projects(
    conn: sqlite3.Connection, start_utc: str, end_utc: str,
    projects: tuple[str, ...], limit: int,
) -> list[dict[str, Any]]:
    """Rank the supplied sources together; a negative limit returns every eligible thread."""
    return _top_threads_in_window(conn, start_utc, end_utc, projects, limit)


def _top_threads_in_window(
    conn: sqlite3.Connection, start_utc: str, end_utc: str,
    projects: tuple[str, ...] | None, limit: int,
) -> list[dict[str, Any]]:
    # Local import keeps the storage/processing module dependency acyclic.
    from .collectors.base import norm_utc_iso
    from .processing import classify, events, mail_proof, ownership, rank, review_context, revisions

    if limit == 0:
        return []
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in _activity_items_in_window(conn, start_utc, end_utc, projects):
        if item["source"] == "gitlab" and not item.get("history_known", True):
            # Retain timestamp facts for statistics, but do not spend scarce
            # report candidate slots on objects without historical evidence.
            continue
        key = (item["source"], item["project"], item["thread_root"] or item["native_id"])
        grouped.setdefault(key, []).append(item)
    def submissions():
        for (source, project, archive), window in grouped.items():
            archive_key = f"{source}:{project}:{archive}"
            base = {"thread_key": archive_key, "source": source, "project": project}
            context = get_thread_items_as_of(conn, base, end_utc) or window
            first = next((m for m in context if archive in (m["native_id"], m.get("message_id"))), context[0])
            if source != "ml":
                yield base, first, context, window
                continue
            active_ids = {m["id"]: m for m in window}
            for head, group in revisions.split(first, context):
                active = [active_ids[m["id"]] for m in group if m["id"] in active_ids]
                if active:
                    key = archive_key if head is first else f"{source}:{project}:{head['native_id']}"
                    yield dict(base, thread_key=key, archive_thread_key=archive_key,
                               revision_root=head["native_id"]), head, group, active

    ranked = []
    for thread, root_item, context, active in submissions():
        source, project = thread["source"], thread["project"]
        root = root_item["native_id"]
        subject = root_item["subject"] or ""
        thread.update({
            "subject": subject,
            "author": root_item.get("author") or "",
            "kind": classify.thread_kind([root_item["kind"],
                                          *(item["kind"] for item in active)]),
            "message_count": len(active),
            "participant_count": len({item["author"] for item in active
                                      if item["author"]}),
            "patch_count": sum(item["kind"] == "patch" for item in active),
            "first_seen": min(item["created_at"] for item in context or active),
            "last_seen": max(item["activity_at"] for item in active),
            "topic_tag": classify.extract_topic(subject),
            "summary_cached": None,
            "url": root_item["url"],
        })
        latest = active[-1]
        thread["editorial_context"] = review_context.extract(context or active, root_item)
        assessment = rank.evaluate(thread, active, evidence=thread["editorial_context"])
        thread.update(engineering=assessment, salience_score=assessment["score"])
        revision_activity = [item for item in active if review_context.same_revision(root_item, item)]
        thread["revision_update"] = ((revision_activity[-1].get("body_excerpt") or "")[:320]
                                     if revision_activity else "")
        thread["update_id"], thread["has_update"] = events.progress_marker(revision_activity)
        if source == "ml" and start_utc <= root_item["created_at"] < end_utc:
            thread["has_update"] = True
            thread["update_id"] = hashlib.sha256((root + ":" + thread["update_id"]).encode()).hexdigest()
        thread["window_carryover"] = bool(source == "ml" and root_item["created_at"] < start_utc
                                         and not thread["has_update"])
        if source == "ml":
            thread["target_proof"] = ownership.submission(root_item, context)
            proof = mail_proof.application_status([item for item in context if review_context.same_revision(root_item, item)], root)
            thread["application_status"] = proof
            if proof.get("scope") == "series" and start_utc <= proof.get("at", "") < end_utc:
                thread["milestone"] = "已应用"
            series = events.series_key(thread["target_proof"].get("project") or project, subject, root_item["author"])
            if series:
                thread["event_key"], thread["revision"] = series
                thread["series_author"] = root_item["author"]
            thread["crosspost_key"] = ownership.copy_key(subject, [i["message_id"] for i in context])
        elif source == "gitlab":
            metadata = json.loads(latest["raw_json"] or "{}")
            merged = norm_utc_iso(metadata.get("merged_at")) if metadata.get("merged_at") else ""
            if metadata.get("state") == "merged" and merged and start_utc <= merged < end_utc:
                thread["milestone"] = "已合并"
        if rollout := events.production_evidence(revision_activity, start_utc, end_utc, root_item):
            rollout.update(revision=subject, revision_url=root_item["url"], revision_id=root)
            if rollout["target_scope"] == "series":
                thread["production_evidence"] = rollout
                thread["milestone"] = "生产部署"
            else:
                thread["partial_rollout"] = rollout
        ranked.append(thread)
    ranked.sort(key=lambda row: (-row["salience_score"], -row["message_count"],
                                row["first_seen"], row["thread_key"]))
    return ranked if limit < 0 else ranked[:limit]


def save_report(
    conn: sqlite3.Connection,
    period: str,
    period_key: str,
    content: dict[str, Any],
    tz: str,
    html_path: str | None = None,
    item_count: int = 0,
    model: str | None = None,
) -> None:
    with transaction(conn):
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        previous = get_report(conn, period, period_key)
        stamp = now_utc_iso()
        if previous:
            from .report_links import edition_snapshot
            old = json.loads(previous["content_json"])
            archived = list(old.get("edition_history", []))
            snapshot, following = edition_snapshot(old), edition_snapshot(content)
            if {k: v for k, v in old.items() if k != "edition_history"} != {
                    k: v for k, v in content.items() if k != "edition_history"}:
                digest = hashlib.sha256(previous["content_json"].encode()).hexdigest()
                conn.execute("INSERT OR IGNORE INTO report_revisions VALUES(?,?,?,?,?,?)",
                             (period,period_key,digest,previous["generated_at"],stamp,previous["content_json"]))
            if snapshot != following:
                def keyed(s):
                    return {r["url"] or r["title"]: r for r in s["items"]}
                a,b = keyed(snapshot),keyed(following)
                archived.insert(0,dict(digest=digest,original_at=previous["generated_at"],replaced_at=stamp,
                                       added=len(b.keys()-a.keys()),removed=len(a.keys()-b.keys()),
                                       updated=sum(a[k]!=b[k] for k in a.keys() & b.keys()),edition=snapshot))
            if archived:
                content["edition_history"] = archived
        conn.execute(
            """
            INSERT INTO reports (period, period_key, tz, generated_at, content_json, html_path, item_count, model)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(period, period_key) DO UPDATE SET
                tz = excluded.tz,
                generated_at = excluded.generated_at,
                content_json = excluded.content_json,
                html_path = excluded.html_path,
                item_count = excluded.item_count,
                model = excluded.model
            """,
            (
                period, period_key, tz, stamp,
                json.dumps(content, ensure_ascii=False),
                html_path, item_count, model,
            ),
        )
        # 正式内容写入与生成中状态清理保持在同一事务内；读取端不会看到半发布状态。
        conn.execute(
            "DELETE FROM report_generation_state WHERE period=? AND period_key=?",
            (period, period_key),
        )


def get_report(conn: sqlite3.Connection, period: str, period_key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM reports WHERE period=? AND period_key=?",
        (period, period_key),
    ).fetchone()


def get_fetch_state(conn: sqlite3.Connection, source: str, project: str) -> dict[str, str | None]:
    row = conn.execute(
        "SELECT * FROM fetch_state WHERE source=? AND project=?",
        (source, project),
    ).fetchone()
    if not row:
        return {"last_fetch_at": None, "last_seen_id": None}
    return {"last_fetch_at": row["last_fetch_at"], "last_seen_id": row["last_seen_id"]}


def set_fetch_state(
    conn: sqlite3.Connection,
    source: str,
    project: str,
    last_fetch_at: str | None = None,
    last_seen_id: str | None = None,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO fetch_state (source, project, last_fetch_at, last_seen_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source, project) DO UPDATE SET
                last_fetch_at = COALESCE(excluded.last_fetch_at, fetch_state.last_fetch_at),
                last_seen_id = COALESCE(excluded.last_seen_id, fetch_state.last_seen_id)
            """,
            (source, project, last_fetch_at, last_seen_id),
        )


def record_fetch_run(
    conn: sqlite3.Connection, *, source: str, project: str, started_at: str,
    success: bool, complete: bool, new_count: int, requested_since: str | None,
    error: str | None = None,
) -> None:
    """记录一次源级采集结果，供完整性审计与告警使用。"""
    coverage = conn.execute(
        "SELECT MIN(activity_at) AS start, MAX(activity_at) AS end "
        "FROM items WHERE source=? AND project=?", (source, project)
    ).fetchone()
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO fetch_runs (
                source, project, started_at, finished_at, success, complete,
                new_count, requested_since, coverage_start, coverage_end, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (source, project, started_at, now_utc_iso(), int(success), int(complete),
             new_count, requested_since, coverage["start"], coverage["end"], error),
        )
