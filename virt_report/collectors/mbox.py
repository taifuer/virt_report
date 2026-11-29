"""GNU pipermail mbox 采集器 (qemu-devel)。

lists.gnu.org / lists.nongnu.org 提供整月 mbox 下载 (无反爬)，含完整邮件头
(Message-ID / In-Reply-To / Subject / Date)，是历史回填与正确线程化的理想源。
每月 mbox 约 50MB，本地缓存；仅当月会重新拉取 (mbox 持续追加)。
"""
from __future__ import annotations

import logging
import mailbox
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests

from virt_report import db
from virt_report.config import PROJECT_ROOT
from . import base

log = logging.getLogger(__name__)
CACHE_DIR = PROJECT_ROOT / "data" / "mbox"
RANGE_OVERLAP = 64 * 1024


def _decode_hdr(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _strip_mid(value: str | None) -> str | None:
    if not value:
        return None
    parts = value.strip().strip("<>").split()
    return parts[0] if parts else None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _body_text(msg) -> str:
    """取邮件纯文本正文。"""
    try:
        part = msg.get_body(preferencelist=("plain",))
    except Exception:
        part = None
    if part is not None:
        try:
            return part.get_content()
        except Exception:
            payload = part.get_payload(decode=True)
            if payload:
                return payload.decode("utf-8", errors="replace")
    # 兜底：第一段 text/plain
    if msg.is_multipart():
        for p in msg.walk():
            if p.get_content_type() == "text/plain":
                payload = p.get_payload(decode=True)
                if payload:
                    return payload.decode("utf-8", errors="replace")
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            return payload.decode("utf-8", errors="replace")
    return ""


def _months_range(start: datetime, end: datetime) -> list[str]:
    """返回 [start..end] 之间的 YYYY-MM 列表。"""
    months = []
    y, m = start.year, start.month
    ey, em = end.year, end.month
    while (y, m) <= (ey, em):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


def _set_mtime(dest: Path, last_modified: str | None) -> None:
    if not last_modified:
        return
    try:
        import os
        dt = parsedate_to_datetime(last_modified)
        if dt:
            os.utime(dest, (dt.timestamp(), dt.timestamp()))
    except (OSError, TypeError, ValueError):
        pass


def _sync_response(response, dest: Path, start: int | None) -> bool:
    """Stage and validate a complete response before changing the usable cache."""
    size = dest.stat().st_size if dest.exists() else 0
    expected = None
    identity = response.headers.get("Content-Encoding", "identity").lower() == "identity"
    if response.status_code == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if start is None or not identity or not match:
            return False
        first, last, total = map(int, match.groups())
        if first != start or last + 1 != total or total < size:
            return False
        expected = total - first
    elif response.status_code == 200:
        start = None
        if identity and response.headers.get("Content-Length"):
            expected = int(response.headers["Content-Length"])
    else:
        return False

    with tempfile.TemporaryDirectory(dir=dest.parent) as directory:
        staged = Path(directory) / "mbox"
        with staged.open("wb") as stream:
            for chunk in response.iter_content(chunk_size=128 * 1024):
                stream.write(chunk)
        if expected is not None and staged.stat().st_size != expected:
            return False
        if start is None:
            staged.replace(dest)
        else:
            with staged.open("rb") as addition, dest.open("r+b") as cache:
                cache.seek(start)
                if cache.read(size - start) != addition.read(size - start):
                    return False
                try:
                    shutil.copyfileobj(addition, cache, 128 * 1024)
                    cache.flush()
                except OSError:
                    cache.truncate(size)
                    raise
    _set_mtime(dest, response.headers.get("Last-Modified"))
    return True


def _download(base_url: str, ym: str, dest: Path) -> tuple[bool, bool]:
    """同步月度 mbox；优先校验并追加增量，保留最后一次完整缓存。"""
    url = base_url.rstrip("/") + "/" + ym
    dest.parent.mkdir(parents=True, exist_ok=True)
    starts = ([max(0, dest.stat().st_size - RANGE_OVERLAP)] if dest.exists() else []) + [None]
    for start in starts:
        headers = {"Accept-Encoding": "identity"}
        if start is not None:
            headers["Range"] = f"bytes={start}-"
        try:
            with closing(base.http_get(url, headers=headers, retries=2, stream=True)) as response:
                if _sync_response(response, dest, start):
                    return True, True
            log.warning("mbox %s: 下载内容与请求范围不符", ym)
        except (OSError, ValueError, requests.RequestException) as exc:
            log.warning("mbox %s: 下载失败: %s", ym, exc)
    return dest.exists(), False


def fetch(conn: sqlite3.Connection, source, *, since: datetime | None = None,
          max_pages: int = 1) -> int:
    """拉取并解析 mbox。"""
    project = source.name
    base_url = source.url
    now = datetime.now(timezone.utc)
    if since is None:
        since = now
    months = _months_range(since, now)
    since_iso = base.to_utc_iso(since)

    # 批量加载已存 native_id (避免逐条 item_exists 查询)
    existing = {r[0] for r in conn.execute(
        "SELECT native_id FROM items WHERE source='ml' AND project=?", (project,))}

    new_count = 0
    incomplete = False
    for ym in months:
        dest = CACHE_DIR / f"{project}-{ym}.mbox"
        usable, synced = _download(base_url, ym, dest)
        incomplete = incomplete or not synced
        if not usable:
            continue

        try:
            mb = mailbox.mbox(str(dest))
        except Exception as e:
            log.warning("mbox %s: 解析失败: %s", dest.name, e)
            incomplete = True
            continue

        month_new = 0
        pending = []
        for msg in mb:
            mid = _strip_mid(msg.get("Message-ID"))
            if not mid:
                continue
            native_id = mid
            if native_id in existing:
                continue
            dt = _parse_date(msg.get("Date")) or now
            created_iso = base.to_utc_iso(dt)
            if since_iso and created_iso < since_iso:
                continue

            subject = _decode_hdr(msg.get("Subject"))
            frm = _decode_hdr(msg.get("From"))
            # 提取姓名 <邮箱>
            addrs = getaddresses([frm])
            author = addrs[0][0] or addrs[0][1] or frm if addrs else frm
            in_reply_to = _strip_mid(msg.get("In-Reply-To"))
            body = _body_text(msg)

            item = {
                "source": "ml", "project": project, "native_id": native_id,
                "message_id": mid, "in_reply_to": in_reply_to, "thread_root": None,
                "author": author, "subject": subject,
                "kind": base.classify_subject(subject),
                "created_at": created_iso, "updated_at": created_iso,
                # mbox 无单消息页; 用 lore.kernel.org 的 message-id 链接 (验证 200 可访问)
                "url": f"https://lore.kernel.org/{project}/{quote(mid, safe='')}/",
                "labels": [], **base.body_fields(body),
                "raw_json": {"from": frm, "in_reply_to": in_reply_to},
            }
            pending.append(item)
            if len(pending) >= 100:
                month_new += db.upsert_items(conn, pending)
                pending.clear()
            existing.add(native_id)  # 防同次运行内重复
        month_new += db.upsert_items(conn, pending)
        mb.close()
        new_count += month_new
        log.info("mbox %s %s: %d new", project, ym, month_new)

    if incomplete:
        raise RuntimeError(f"mbox {project} 至少一个月份未与上游同步，水位未推进")
    db.set_fetch_state(conn, "ml", project, last_fetch_at=base.to_utc_iso(now),
                       last_seen_id="complete")
    log.info("mbox %s: fetched %d new (months=%s)", project, new_count, ",".join(months))
    return new_count
