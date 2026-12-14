"""轻量 HTTP 服务：从 SQLite 按路由即时渲染报告。"""
from __future__ import annotations

import json
import hashlib
import logging
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from virt_report import __version__, access, db, search as search_index
from virt_report.config import Config
from virt_report.report_archive import PUBLISHED_REPORT_SQL as _PUBLISHED_REPORT_SQL
from virt_report.report_archive import list_reports as _list_reports, navigation as _nav
from virt_report.render import render
from virt_report.render import public_pages
from virt_report.processing import topics
from virt_report.summarize import report as report_builder
from virt_report.summarize import periods

log = logging.getLogger(__name__)
_REPORT_ROUTE = re.compile(r"^/(daily|weekly|monthly)/([^/]+?)(?:\.html)?$")
_REPORT_HISTORY_ROUTE = re.compile(r"^/(daily|weekly|monthly)/history/(\d{4}-(?:W\d{2}|\d{2}(?:-\d{2})?))\.html$")
_ARCHIVE_ROUTE = re.compile(r"^/(daily|weekly|monthly)(?:/|/index\.html)?$")
_TOPIC_ROUTE = re.compile(r"^/topics/([a-z-]+)(?:/(?:index\.html)?|\.html)?$")
_MECHANISM_ROUTE = re.compile(r"^/mechanisms/([a-z0-9-]+)\.html$")
_FORUM_REVIEW_ROUTE = re.compile(r"^/kvm-forum/([0-9]{4})\.html$")
READINESS_MAX_AGE_HOURS = 12
_REPORT_TYPE_NAMES = {"daily": "日报", "weekly": "周报", "monthly": "月报"}
def _published_content(row) -> dict | None:
    """解析正式报告；历史 fallback 行不再视为已发布内容。"""
    if not row:
        return None
    try:
        content = json.loads(row["content_json"])
    except (TypeError, ValueError):
        return None
    if not isinstance(content, dict) or content.get("fallback"):
        return None
    return content


def _generation_state_view(row) -> dict:
    status = row["status"]
    title, description = {
        "running": (
            "AI 点评生成中",
            "本期报告尚未发布，完成后会自动显示。",
        ),
        "retry_wait": (
            "AI 点评正在重新生成",
            "首次生成未完成，系统将按计划自动重试。",
        ),
        "failed": (
            "AI 点评暂未完成",
            "本期报告尚未发布，请稍后再来查看。",
        ),
    }.get(status, ("AI 点评准备中", "本期报告尚未发布。"))
    if dict(row).get("error") == "coverage_wait":
        title = "等待数据补齐"
        description = "本期来源数据尚未齐全，系统将按计划重试后再生成点评。"
    period = row["period"]
    return {
        "period": period,
        "period_key": row["period_key"],
        "period_label": periods.label(period, row["period_key"]),
        "type_name": _REPORT_TYPE_NAMES[period],
        "status": status,
        "active": status in {"running", "retry_wait"},
        "title": title,
        "description": description,
        "attempt": int(row["attempt"] or 0),
        "updated_at": row["updated_at"],
        "retry_at": row["retry_at"],
    }


def _generation_states(conn, period: str,
                       published: list[dict] | None = None) -> list[dict]:
    """只显示比最新正稿更新的未完成状态，避免历史失败长期占据首页。"""
    if published is None:
        published = _list_reports(conn, period)
    latest_key = published[0]["period_key"] if published else ""
    result = []
    for row in db.list_report_generation_states(conn, period):
        if latest_key and row["period_key"] <= latest_key:
            continue
        if conn.execute(
            f"SELECT 1 FROM reports WHERE period=? AND period_key=? "
            f"AND ({_PUBLISHED_REPORT_SQL})",
            (period, row["period_key"]),
        ).fetchone():
            continue
        result.append(_generation_state_view(row))
    return result


def _index_context(conn, timezone: str = "Asia/Shanghai") -> dict:
    reports = {period: _list_reports(conn, period)
               for period in ("daily", "weekly", "monthly")}
    context = render.build_home_context(
        reports["daily"], reports["weekly"], reports["monthly"], timezone, conn=conn,
    )
    context["generation_states"] = {
        period: _generation_states(conn, period, reports[period])[:1]
        for period in ("daily", "weekly", "monthly")
    }
    return context


def _readiness(conn, config: Config) -> dict:
    """汇总数据库、数据源新鲜度与最新报告，供监控系统消费。"""
    expected = ([('ml', source.name, source.required) for source in config.sources.mailing_lists] +
                [('gitlab', source.name, True) for source in config.sources.gitlab])
    now = datetime.now(timezone.utc)
    sources = []
    ready = True
    for source, project, required in expected:
        row = conn.execute(
            "SELECT started_at,finished_at,success,complete,new_count,"
            "requested_since,coverage_start,coverage_end,error FROM fetch_runs "
            "WHERE source=? AND project=? ORDER BY id DESC LIMIT 1",
            (source, project),
        ).fetchone()
        age_hours = None
        if row:
            finished = datetime.fromisoformat(row["finished_at"].replace("Z", "+00:00"))
            age_hours = round((now - finished).total_seconds() / 3600, 2)
        fresh = bool(row and row["success"] and row["complete"] and
                     age_hours is not None and age_hours <= READINESS_MAX_AGE_HOURS)
        # Optional feeds retain their failure/freshness details in metrics,
        # without making an otherwise healthy deployment unready.
        ready = ready and (fresh or not required)
        sources.append({
            "source": source, "project": project, "fresh": fresh, "required": required,
            "age_hours": age_hours, **(dict(row) if row else {}),
        })
    local_now = now.astimezone(ZoneInfo(config.timezone))
    daily_offset = 1 if local_now.hour >= 1 else 2
    weekly_offset = 14 if local_now.weekday() == 0 and local_now.hour < 1 else 7
    previous_month_end = local_now.replace(day=1) - timedelta(days=1)
    if local_now.day == 1 and local_now.hour < 1:
        previous_month_end = previous_month_end.replace(day=1) - timedelta(days=1)
    expected_keys = {
        "daily": periods.period_key_for("daily", local_now - timedelta(days=daily_offset)),
        "weekly": periods.period_key_for("weekly", local_now - timedelta(days=weekly_offset)),
        "monthly": periods.period_key_for("monthly", previous_month_end),
    }
    reports = {}
    for period in ("daily", "weekly", "monthly"):
        row = conn.execute(
            "SELECT period_key,generated_at,item_count,model,content_json FROM reports "
            "WHERE period=? ORDER BY period_key DESC LIMIT 1", (period,),
        ).fetchone()
        fallback = True
        if row:
            fallback = _published_content(row) is None
        report_fresh = bool(row and row["period_key"] >= expected_keys[period] and not fallback)
        ready = ready and report_fresh
        reports[period] = ({
            **{key: row[key] for key in ("period_key", "generated_at", "item_count", "model")},
            "expected_key": expected_keys[period], "fresh": report_fresh,
            "fallback": fallback,
        } if row else {
            "period_key": None, "expected_key": expected_keys[period],
            "fresh": False, "fallback": True,
        })
    return {
        "status": "ok" if ready else "degraded",
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "max_source_age_hours": READINESS_MAX_AGE_HOURS,
        "sources": sources, "reports": reports,
    }


def make_handler(config: Config, *, _database_initialized: bool = False):
    """创建绑定项目配置的请求处理器。"""
    initialized = _database_initialized
    initialization_lock = Lock()
    login_budget = access.LoginBudget()
    brand_assets = {
        "/favicon-32.png": ("favicon-32.png", "image/png"),
        "/favicon.ico": ("favicon.ico", "image/x-icon"),
        "/assets/brand-mark.png": ("brand-mark.png", "image/png"),
        "/assets/github-mark.svg": ("github-mark.svg", "image/svg+xml"),
        "/assets/site.css": ("site.css", "text/css; charset=utf-8"),
        "/assets/site.js": ("site.js", "text/javascript; charset=utf-8"),
        "/assets/home-calendar.js": ("home-calendar.js", "text/javascript; charset=utf-8"),
        "/assets/report-history.js": ("report-history.js", "text/javascript; charset=utf-8"),
        **{f"/assets/{name}": (name, {
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
        }[Path(name).suffix]) for name in (
            render.MECHANISM_ASSET_NAMES + render.SEARCH_ASSET_NAMES + render.FORUM_ASSET_NAMES
            + render.INDUSTRY_ASSET_NAMES + render.ACTIVITY_ASSET_NAMES
        )},
    }

    @lru_cache(maxsize=len(brand_assets))
    def asset(filename: str) -> tuple[bytes, str]:
        body = (render.ASSETS_DIR / filename).read_bytes()
        return body, '"' + hashlib.sha256(body).hexdigest() + '"'

    def open_database():
        # Direct make_handler users retain lazy initialization; editorial and
        # asset requests never need it. serve() initializes before accepting GETs.
        nonlocal initialized
        if not initialized:
            with initialization_lock:
                if not initialized:
                    with closing(db.connect(config.db_path)):
                        pass
                    initialized = True
        return db.connect_readonly(config.db_path)

    class Handler(BaseHTTPRequestHandler):
        timeout = 15
        server_version = f"virt-report/{__version__}"

        def version_string(self) -> str:
            """Avoid disclosing the host Python version in response headers."""
            return self.server_version

        def do_HEAD(self) -> None:  # noqa: N802
            self._dispatch(head_only=True)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch(head_only=False)

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path != "/metrics/login":
                self._send(404, "<h1>404</h1><p>页面不存在。</p>")
                return
            access_key = config.metrics_access.access_key
            if not access_key:
                self._send(503, "<h1>运行状态尚未配置访问密钥</h1>")
                return
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,18}", lengths[0]) or "Transfer-Encoding" in self.headers:
                self._send(400, "无效的请求长度")
                return
            length = int(lengths[0])
            if length > 4096:
                self._send(413, "请求过大")
                return
            peer = self.client_address[0]
            retry_after = login_budget.reserve(peer)
            if retry_after:
                self._send(429, "请稍后重试", extra_headers={"Retry-After": str(retry_after)})
                return
            try:
                form = parse_qs(self.rfile.read(length).decode("utf-8"))
                supplied = form.get("access_key", [""])[0]
            except (TypeError, ValueError, UnicodeDecodeError):
                supplied = ""
            if access.is_authorized({"Authorization": f"Bearer {supplied}"}, access_key):
                login_budget.clear(peer)
                ttl = config.metrics_access.session_ttl_hours
                token = access.issue_session(access_key, ttl)
                self._send(303, "", extra_headers={
                    "Location": "/metrics.html",
                    "Set-Cookie": (f"{access.COOKIE_NAME}={token}; Path=/; Max-Age={ttl * 3600}; "
                                   "HttpOnly; Secure; SameSite=Strict"),
                })
            else:
                self._send(401, render.render_metrics_login_html(config, error=True))

        def _send(self, status: int, body: str | bytes, head_only: bool = False,
                  content_type: str = "text/html; charset=utf-8",
                  extra_headers: dict[str, str] | None = None,
                  cache_control: str = "no-cache") -> None:
            path = urlsplit(self.path).path
            private = path in {"/metrics", "/metrics/", "/metrics.html", "/metrics/login",
                               "/api/status", "/api/metrics"}
            if status == 404 and content_type.startswith("text/html") and not path.startswith("/assets/"):
                body = render.render_not_found(config)
            if status == 200 and isinstance(body, str) and content_type.startswith("text/html") and not private:
                body = public_pages.document(body, path, config.render.site_url)
                from virt_report.rss import is_not_modified
                extra_headers = {**(extra_headers or {}), "ETag": '"' + hashlib.sha256(body.encode()).hexdigest() + '"'}
                if is_not_modified(self.headers, extra_headers):
                    body, status = "", 304
            payload = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if status != 304:
                self.send_header("Content-Length", str(len(payload)))
            if private:
                cache_control = "private, no-store"
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "script-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
                "form-action 'self'",
            )
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if not head_only:
                self.wfile.write(payload)

        def _send_feed(self, body: str, head_only: bool = False) -> None:
            """发送可缓存的 Feed，并响应订阅器的条件请求。"""
            from virt_report import rss
            headers = rss.feed_http_headers(body)
            not_modified = rss.is_not_modified(self.headers, headers)
            self._send(
                304 if not_modified else 200,
                "" if not_modified else body,
                head_only,
                "application/rss+xml; charset=utf-8",
                headers,
                cache_control="public, max-age=300",
            )

        def _dispatch(self, head_only: bool) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path in ("/api/status", "/api/metrics", "/metrics.html", "/metrics", "/metrics/") and (
                self.headers.get("Authorization", "").startswith("Bearer ")
            ):
                peer = self.client_address[0]
                delay = login_budget.reserve(peer)
                if delay:
                    self._send(429, '{"error":"rate_limited"}', head_only, "application/json; charset=utf-8",
                               {"Retry-After": str(delay)})
                    return
                if access.is_authorized(self.headers, config.metrics_access.access_key):
                    login_budget.clear(peer)
            if path == "/robots.txt":
                self._send(200, public_pages.robots(config.render.site_url), head_only, "text/plain; charset=utf-8")
                return
            if path == "/sitemap.xml" and config.render.site_url:
                from virt_report import industry, kvm_forum, mechanisms
                paths = ["/", *public_pages.LANDINGS, *public_pages.ARCHIVES,
                         "industry/overview", "industry/archive"]
                paths.extend("topics/" + row[0] for row in topics.TOPIC_RULES)
                paths.extend("mechanisms/" + a["slug"] for a in mechanisms.articles())
                paths.extend(e["review"]["path"] for e in kvm_forum.load_content()[0] if e.get("review"))
                paths.extend("industry/" + issue["week"] for issue in industry.issues(config))
                with closing(open_database()) as conn:
                    paths.extend(f"{p}/{key}" for p, key in conn.execute(
                        f"SELECT period,period_key FROM reports WHERE ({_PUBLISHED_REPORT_SQL})"))
                self._send(200, public_pages.sitemap(config.render.site_url, paths), head_only,
                           "application/xml; charset=utf-8", cache_control="public, max-age=300")
                return
            if path == "/healthz":
                try:
                    with closing(open_database()) as conn:
                        conn.execute("SELECT 1").fetchone()
                    self._send(200, "ok\n", head_only, "text/plain; charset=utf-8")
                except Exception:
                    self._send(503, "database unavailable\n", head_only,
                               "text/plain; charset=utf-8")
                return
            if path == "/readyz":
                with closing(open_database()) as conn:
                    payload = _readiness(conn, config)
                status = 200 if payload["status"] == "ok" else 503
                public_payload = {key: payload[key] for key in ("status", "checked_at")}
                self._send(status, json.dumps(public_payload, ensure_ascii=False), head_only,
                           "application/json; charset=utf-8")
                return
            if path in brand_assets:
                from virt_report.rss import is_not_modified
                filename, content_type = brand_assets[path]
                body, etag = asset(filename)
                cache_control = (
                    "public, max-age=31536000, immutable"
                    if query.get("v") else "public, max-age=0, must-revalidate"
                )
                headers = {"ETag": etag}
                unchanged = is_not_modified(self.headers, headers)
                self._send(
                    304 if unchanged else 200, b"" if unchanged else body, head_only, content_type,
                    extra_headers=headers,
                    cache_control=cache_control,
                )
                return
            match = re.fullmatch(r"/assets/lab-([a-z0-9-]{1,80})-([a-f0-9]{16})\.js", path)
            if match:
                from virt_report.render import data_assets
                payload = data_assets.article(match[1])
                if payload and path == "/assets/" + payload[0]:
                    self._send(200, payload[1], head_only, "text/javascript; charset=utf-8",
                               cache_control="public, max-age=31536000, immutable")
                else:
                    self._send(404, "资源不存在", head_only)
                return
            if path in ("/api/status", "/api/metrics"):
                if not access.is_authorized(self.headers, config.metrics_access.access_key):
                    self._send(401, json.dumps({"error": "unauthorized"}), head_only,
                               "application/json; charset=utf-8",
                               {"WWW-Authenticate": "Bearer"})
                    return
                if path == "/api/status":
                    with closing(open_database()) as conn:
                        payload = _readiness(conn, config)
                    self._send(200, json.dumps(payload, ensure_ascii=False), head_only,
                               "application/json; charset=utf-8")
                    return
                from virt_report.metrics import build_metrics
                with closing(open_database()) as conn:
                    payload = build_metrics(conn, config)
                self._send(200, json.dumps(payload, ensure_ascii=False), head_only,
                           "application/json; charset=utf-8")
                return
            if path == "/industry/feed.xml":
                from virt_report import rss
                self._send_feed(rss.industry_feed(config), head_only)
                return
            if path in ("/feed.xml", "/daily/feed.xml", "/weekly/feed.xml",
                        "/monthly/feed.xml"):
                from virt_report import rss
                with closing(open_database()) as conn:
                    period = path.split("/")[1] if path != "/feed.xml" else None
                    body = rss.report_feed(conn, config, period)
                self._send_feed(body, head_only)
                return
            if path in ("/search", "/search/", "/search.html"):
                def search_value(name: str, default: str = "") -> str:
                    return query.get(name, [default])[0]

                def search_number(name: str, default: int) -> int:
                    try:
                        return int(search_value(name, str(default)))
                    except (TypeError, ValueError):
                        return default

                with closing(open_database()) as conn:
                    result = search_index.search(
                        conn, search_value("q"),
                        project=search_value("project"),
                        category_key=search_value("category"),
                        architecture_key=search_value("architecture"),
                        sort=search_value("sort", "relevance"),
                        page=search_number("page", 1),
                        per_page=search_number("per_page", 10),
                    )
                self._send(200, render.render_search_html(config, result), head_only)
                return
            if path in ("/about", "/about/", "/about.html"):
                self._send(200, render.render_about_html(config), head_only)
                return
            if path in ("/activity", "/activity/", "/activity.html"):
                with closing(open_database()) as conn:
                    html = render.render_activity_html(config, conn)
                self._send(200, html, head_only)
                return
            if path == "/industry":
                self._send(308, "", head_only, extra_headers={"Location": "/industry/"})
                return
            if path.startswith("/industry/"):
                match = re.fullmatch(r"/industry/(?:(index|archive|overview|[0-9]{4}-W[0-9]{2})\.html)?", path)
                html = render.render_industry_html(config, match[1] or "index") if match else None
                self._send(200 if html is not None else 404, html or "<h1>404</h1><p>该期不存在。</p>", head_only)
                return
            mechanism_match = _MECHANISM_ROUTE.fullmatch(path)
            if path in ("/mechanisms", "/mechanisms/"):
                self._send(308, "", head_only, extra_headers={"Location": "/mechanisms.html"})
                return
            if path in ("/kvm", "/kvm/", "/kvm/index.html", "/kvm.html"):
                self._send(308, "", head_only, extra_headers={
                    "Location": "/mechanisms.html#kvm-internals",
                })
                return
            if path == "/mechanisms.html" or mechanism_match:
                slug = mechanism_match.group(1) if mechanism_match else None
                from virt_report.mechanisms import get_redirect
                redirect = get_redirect(slug) if slug else None
                if redirect:
                    query = urlsplit(self.path).query
                    self._send(308, "", head_only, extra_headers={
                        "Location": f"/mechanisms/{redirect['target']}.html" + (f"?{query}" if query else ""),
                    })
                    return
                html = render.render_mechanisms_html(config, slug, external_data=True)
                self._send(200 if html else 404, html or "Not found", head_only)
                return
            if path in ("/versions", "/versions/", "/versions.html"):
                from virt_report.versions import load_content
                self._send(200, render.render_versions_html(
                    config, load_content(config)
                ), head_only)
                return
            if path in ("/conferences", "/conferences/", "/conferences.html"):
                from virt_report.conferences import load_content
                self._send(200, render.render_conferences_html(
                    config, load_content()
                ), head_only)
                return
            if path in ("/academic-conferences", "/academic-conferences/",
                        "/academic-conferences.html"):
                from virt_report.conferences import load_content
                self._send(200, render.render_academic_conferences_html(
                    config, load_content()
                ), head_only)
                return
            if path in ("/conference-papers", "/conference-papers/",
                        "/conference-papers.html"):
                from virt_report.conferences import load_content
                self._send(200, render.render_conference_papers_html(
                    config, load_content()
                ), head_only)
                return
            if path in ("/topics", "/topics/", "/topics.html"):
                with closing(open_database()) as conn:
                    groups = topics.build_topic_groups(conn, allow_rebuild=False)
                if groups is None:
                    static_path = config.output_dir / "topics.html"
                    if static_path.exists():
                        self._send(200, static_path.read_bytes(), head_only)
                    else:
                        self._send(503, "<h1>专题快照准备中</h1>", head_only)
                    return
                html = render.render_topics_html(config, groups)
                self._send(200, html, head_only)
                return
            topic_match = _TOPIC_ROUTE.fullmatch(path)
            if topic_match:
                def number(name: str, default: int) -> int:
                    try:
                        return int(query.get(name, [default])[0])
                    except (TypeError, ValueError):
                        return default
                with closing(open_database()) as conn:
                    topic = topics.build_topic_detail(
                        conn, topic_match.group(1), page=number("page", 1),
                        per_page=number("per_page", 10),
                        sort=query.get("sort", ["priority"])[0],
                        scope=query.get("scope", ["all"])[0],
                        allow_rebuild=False,
                    )
                if topic:
                    self._send(200, render.render_topic_detail_html(config, topic), head_only)
                else:
                    static_path = (
                        config.output_dir / "topics" / topic_match.group(1) / "index.html"
                    )
                    if not query and static_path.exists():
                        self._send(200, static_path.read_bytes(), head_only)
                    elif any(
                        key == topic_match.group(1)
                        for key, _name, _description, _words in topics.TOPIC_RULES
                    ):
                        self._send(503, "<h1>专题快照准备中</h1>", head_only)
                    else:
                        self._send(404, "<h1>404</h1><p>专题不存在。</p>", head_only)
                return
            if path in ("/metrics", "/metrics/", "/metrics.html"):
                if not access.is_authorized(self.headers, config.metrics_access.access_key):
                    status = 200 if config.metrics_access.access_key else 503
                    html = (render.render_metrics_login_html(config) if status == 200 else
                            "<h1>运行状态尚未配置访问密钥</h1>")
                    self._send(status, html, head_only)
                    return
                from virt_report.metrics import build_metrics
                with closing(open_database()) as conn:
                    html = render.render_metrics_html(config, build_metrics(conn, config))
                self._send(200, html, head_only)
                return
            forum_review_match = _FORUM_REVIEW_ROUTE.fullmatch(path)
            if forum_review_match:
                from virt_report.kvm_forum import get_review
                edition = get_review(int(forum_review_match.group(1)))
                html = render.render_kvm_forum_review_html(config, edition) if edition else None
                self._send(200 if html else 404, html or "Not found", head_only)
                return
            if path in ("/kvm-forum", "/kvm-forum/", "/kvm-forum.html"):
                try:
                    from virt_report.kvm_forum import load_content
                    editions, analysis = load_content()
                    html = render.render_kvm_forum_html(config, editions, analysis)
                    self._send(200, html, head_only)
                except FileNotFoundError:
                    self._send(503, "<h1>内容准备中</h1>", head_only)
                return

            archive_match = _ARCHIVE_ROUTE.fullmatch(path)
            if archive_match:
                period = archive_match.group(1)
                with closing(open_database()) as conn:
                    reports = _list_reports(conn, period)
                    html = render.render_archive_html(
                        config, period, reports,
                        _generation_states(conn, period, reports)[:1],
                    )
                self._send(200, html, head_only)
                return

            if path in ("/", "/index.html"):
                with closing(open_database()) as conn:
                    html = render.render_index_html(
                        config, _index_context(conn, config.timezone)
                    )
                self._send(200, html, head_only)
                return

            history_match = _REPORT_HISTORY_ROUTE.fullmatch(path)
            if history_match:
                with closing(open_database()) as conn:
                    content = _published_content(db.get_report(conn, *history_match.groups()))
                html = render.render_report_history_html(config, content) if content else None
                self._send(200 if html is not None else 404, html or "", head_only)
                return

            report_match = _REPORT_ROUTE.fullmatch(path)
            if report_match:
                period, key = report_match.groups()
                with closing(open_database()) as conn:
                    row = db.get_report(conn, period, key)
                    parsed = _published_content(row)
                    state = db.get_report_generation_state(conn, period, key)
                    if parsed:
                        content = report_builder.enrich_architectures(
                            parsed
                        )
                        html = render.render_report_html(
                            config, content, _nav(conn, period, key)
                        )
                        response_status = 200
                        response_cache = "no-cache"
                    elif state:
                        state_view = _generation_state_view(state)
                        html = render.render_report_pending_html(config, state_view)
                        response_status = 202 if state_view["active"] else 200
                        response_cache = "no-store"
                    else:
                        html = ""
                if html:
                    headers = ({"Retry-After": "60"}
                               if response_status == 202 else None)
                    self._send(
                        response_status, html, head_only,
                        extra_headers=headers, cache_control=response_cache,
                    )
                else:
                    self._send(404, "<h1>404</h1><p>未找到该报告。</p>", head_only)
                return

            self._send(404, "<h1>404</h1><p>页面不存在。</p>", head_only)

        def log_message(self, fmt: str, *args) -> None:
            log.info("%s - %s", self.address_string(), fmt % args)

    return Handler


def serve(config: Config, host: str = "127.0.0.1", port: int = 8090) -> None:
    """启动阻塞式多线程 HTTP 服务。"""
    with closing(db.connect(config.db_path)):
        pass
    server = ThreadingHTTPServer(
        (host, port), make_handler(config, _database_initialized=True),
    )
    log.info("virt-report 服务已启动: http://%s:%d", host, port)
    from virt_report.service import stop_on_sigterm
    try:
        with stop_on_sigterm():
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
