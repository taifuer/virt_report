"""Jinja2 渲染引擎 + 报纸风格模板。"""
from __future__ import annotations

import calendar as _pycal
import hashlib
import json
import re
import shutil
import sqlite3
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape

from virt_report.config import Config
from virt_report.report_archive import activity_days, home_card_previews
from virt_report.report_links import prepare_report_links
from virt_report.report_projects import reconcile_overview
from virt_report.render.calendar import build_archive_index, build_archive_views
from virt_report.render import data_assets, public_pages
from virt_report.render.article_outline import prepare_outline
from virt_report.render.article_markdown import render_article_markdown
from virt_report.render.article_links import canonicalize_article_links, compact_references
from virt_report.summarize import periods, report as report_builder

TEMPLATES_DIR = Path(__file__).parent / "templates"
ASSETS_DIR = Path(__file__).parent / "assets"
ARTICLES_DIR = ASSETS_DIR.parents[1] / "content" / "articles"
HOME_REPORT_LIMITS = {"daily": 15, "weekly": 9, "monthly": 6}
STATIC_ASSET_NAMES = ("brand-mark.png", "github-mark.svg", "site.css", "site.js", "home-calendar.js")
FORUM_ASSET_NAMES = ("forum.css", "mechanisms.css", "mechanism-viewer.css", "mechanism-viewer.js")
SEARCH_ASSET_NAMES = ("search.css", "editorial-search.js")
INDUSTRY_ASSET_NAMES = ("industry.css", "cloud-tables.js")
ACTIVITY_ASSET_NAMES = ("activity.css", "activity.js")
ACTIVITY_VERSION = hashlib.sha256(b"".join(
    (ASSETS_DIR / name).read_bytes() for name in ACTIVITY_ASSET_NAMES
)).hexdigest()[:12]
FAVICON_ASSET_NAMES = ("favicon-32.png", "favicon.ico")
MECHANISM_DIAGRAM_NAMES = (
    "device-io-read-handoff",
    "linux-boot-handoff", "kvm-creation-resources", "live-upgrade-handoff",
    "linux-kernel-architecture", "linux-kernel-milestones",
    "linux-isolation-layers", "linux-read-cooperation",
    "linux-scheduler-evolution", "linux-eevdf-choice",
    "linux-cow-mappings", "linux-page-reclaim",
    "linux-irq-identifiers", "linux-irq-rearm",
    "linux-block-buffers", "linux-write-boundaries",
    "linux-network-tx-ownership", "linux-napi-budget",
    "linux-task-wakeup", "linux-page-fault", "linux-interrupt-completion",
    "linux-block-completion", "linux-network-handoffs",
    "migration-architecture", "migration-precopy-sequence", "migration-load-dispatch",
    "multifd-synchronization", "dirty-ring-handoff",
    "virtqueue-tx-layout", "virtqueue-private-shared", "vhost-user-control-data", "vfio-address-paths",
    "kvm-run-objects", "kvm-run-exits",
    "ept-address-mapping", "ept-fault-invalidation",
    "interrupt-routing", "interrupt-completion",
    "pcie-hotplug-topology", "pcie-hotplug-removal",
    "libvirt-rpc-framing", "libvirt-rpc-dispatch",
    "qom-types-objects", "qom-device-lifecycle",
    "qemu-startup-phases", "qemu-startup-vcpu",
    "multi-vcpu-boot", "multi-vcpu-scheduling",
    "libvirt-domain-start", "libvirt-domain-state",
    "cpr-state-ownership", "cpr-transfer-sequence",
    "orthus-dual-kvm", "orthus-vm-grafting", "orthus-device-handover",
    "kvm-upgrade-vhost-handover", "hyperfresh-handoff",
    "memory-region-publication", "qemu-memory-initialization", "q35-memory-layout",
    "virtio-blk-request", "virtio-blk-completion",
    "virtio-blk-request-cycle",
    "aio-request-lifecycle", "aio-queue-thread-mapping",
    "spdk-vhost-ownership", "spdk-vhost-completion",
    "kvm-halt-wakeup", "kvm-hugepage-lifecycle",
    "tcg-translation-pipeline", "tcg-tb-lifecycle",
    "virtualization-system-overview", "cpu-execution-overview", "memory-address-overview",
    "interrupt-delivery-overview", "interrupt-software-delivery",
    "kvm-eventfd-comparison", "kvm-irqfd-comparison",
    "dpdk-vhost-data-path", "dpdk-buffer-ownership", "dpdk-vhost-completion",
    "startup-overview-handoff",
    "hotplug-overview-lifecycle",
    "qemu-internals-overview", "libvirt-internals-overview",
    "qemu-overview-read-lifecycle", "libvirt-suspend-sequence",
    "kvm-internal-objects", "kvm-request-tlb-sequence", "kvm-request-entry-race",
    "interrupt-controller-paths", "interrupt-acceleration-layers",
    "cpu-foundation-methods", "memory-foundation-paging", "virtualization-isolation-example",
    "kvm-clock-read", "kvm-deadline-timer",
    "virtio-init-handshake", "virtio-init-queue-layout",
    "cpu-vmx-state-controls",
    "cpu-hotplug-acpi-handoff",
    "virtio-rx-ownership", "virtio-rx-napi-sequence", "packed-virtqueue-layout",
    "libvirt-migration-phases",
    "vdpa-control-data", "vdpa-shadow-sequence",
    "iommu-address-path", "iommu-buffer-lifetime",
    "iommufd-objects", "iommufd-lifecycle",
    "virtio-gpu-resources", "virtio-gpu-update-sequence",
    "virtio-gpu-render-stack", "virtio-gpu-render-submit",
    "virtio-gpu-video-decode", "virtio-gpu-video-encode",
    "viommu-shadow-path", "viommu-map-lifecycle",
    "vfio-migration-consistency", "vfio-migration-handoff",
    "nested-vmx-controls", "nested-vmx-exit-path",
)
MECHANISM_LAYOUT_NAMES = ("migration-wire-layout",)
MECHANISM_ASSET_NAMES = ("mechanisms.css", "mechanisms.js", "precopy-lab.css",
                         "mechanism-directory.js",
                         "mechanism-labs.js",
                         "mechanism-redirect.js",
                         "mechanism-viewer.css", "mechanism-viewer.js",
                         "migration-stream.css", "migration-stream.js",
                         "multifd.css", "multifd.js", "device-tx.css", "device-tx.js",
                         "virtio-blk-read.css", "virtio-blk-read-model.js", "virtio-blk-read.js",
                         "execution-demo.css", "execution-model.js", "execution-demo.js",
                         "walkthrough.css", "walkthrough-fullscreen.js",
                         "walkthrough-routing.js",
                         "walkthrough-components.js",
                         "walkthrough-events.js",
                         "disk-completion-model.js",
                         "packed-virtqueue.css", "packed-virtqueue.js",
                         "vhost-path.css", "vhost-path.js", "dirty-ring.css", "dirty-ring.js",
                         "vfio-dma.css", "vfio-dma.js",
                         "memory-map.css", "memory-map.js",
                         "halt-poll.css", "halt-poll.js",
                         "iommu-lab.css", "iommu-lab.js",
                         "iommufd-lab.css", "iommufd-lab.js",
                         "virtio-gpu-lab.css", "virtio-gpu-lab.js",
                         "virtio-gpu-rendering.css", "virtio-gpu-rendering.js",
                         "viommu-lab.css", "viommu-lab.js",
                         "vfio-migration-lab.css", "vfio-migration-lab.js",
                         "nested-vmx-lab.css", "nested-vmx-lab.js",
                         "hugepage-map.css", "hugepage-map.js", "tcg-tb.css", "tcg-tb.js", *(
    f"{name}.svg" for name in (*MECHANISM_DIAGRAM_NAMES, *MECHANISM_LAYOUT_NAMES)
))


def _asset_version() -> str:
    """Return a short content hash used to invalidate cached shared assets."""
    digest = hashlib.sha256()
    for filename in STATIC_ASSET_NAMES + FAVICON_ASSET_NAMES:
        digest.update((ASSETS_DIR / filename).read_bytes())
    return digest.hexdigest()[:12]


ASSET_VERSION = _asset_version()
SEARCH_ASSET_VERSION = hashlib.sha256(b"".join(
    (ASSETS_DIR / name).read_bytes() for name in SEARCH_ASSET_NAMES
)).hexdigest()[:12]


def export_brand_assets(output_dir: Path) -> None:
    """Copy canonical shared assets into a static site export."""
    assets_out = output_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    for filename in (*STATIC_ASSET_NAMES, *SEARCH_ASSET_NAMES, "report-history.js"):
        shutil.copyfile(ASSETS_DIR / filename, assets_out / filename)
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename in FAVICON_ASSET_NAMES:
        shutil.copyfile(ASSETS_DIR / filename, output_dir / filename)
    # Remove the earlier simplified vector assets from refreshed snapshots.
    (assets_out / "brand-mark.svg").unlink(missing_ok=True)
    (output_dir / "favicon.svg").unlink(missing_ok=True)


def limit_home_reports(period: str, reports: list[dict]) -> list[dict]:
    """Return the recent reports shown on the home page."""
    return reports[:HOME_REPORT_LIMITS[period]]


def build_home_context(daily: list[dict], weekly: list[dict], monthly: list[dict],
                       timezone: str = "Asia/Shanghai", *, conn: sqlite3.Connection | None = None) -> dict:
    """Keep complete calendar indexes separate from the recent report cards."""
    archive = build_archive_index(
        [item["period_key"] for item in daily],
        [item["period_key"] for item in weekly],
        [item["period_key"] for item in monthly], timezone,
    )
    accepted = {"daily": set(archive["daily"]),
                "weekly": {item["key"] for item in archive["weekly"]},
                "monthly": set(archive["monthly"])}
    cards = {
        period: limit_home_reports(period, [
            item for item in rows if item["period_key"] in accepted[period]
        ]) for period, rows in (("daily", daily), ("weekly", weekly),
                                ("monthly", monthly))
    }
    if conn is not None:
        previews = home_card_previews(conn, cards)
        for period, rows in cards.items():
            cards[period] = [dict(row, headline=previews.get((period, row["period_key"]), row.get("headline")))
                             for row in rows]
    return {
        "archive": archive,
        "daily": cards["daily"],
        "weekly": [dict(item, period_range=_period_range(
            "weekly", item["period_key"], timezone,
        )) for item in cards["weekly"]],
        "monthly": cards["monthly"],
    }


def _local_date(value: str | None, timezone: str) -> str:
    """将数据库中的 UTC ISO 时间转换为站点时区日期。"""
    if not value:
        return ""
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant.astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return value[:10]


def _with_generated_dates(reports: list[dict], timezone: str) -> list[dict]:
    return [dict(item, generated_date=_local_date(
        item.get("generated_at"), timezone
    )) for item in reports]


def _env() -> Environment:
    """Reuse compiled templates; Jinja still checks edited files for changes."""
    return _cached_env(str(TEMPLATES_DIR), ASSET_VERSION)


@lru_cache(maxsize=4)
def _cached_env(directory: str, asset_version: str) -> Environment:
    env = Environment(
        loader=FileSystemLoader(directory),
        autoescape=select_autoescape(["html", "xml"]),
        auto_reload=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals["asset_version"] = asset_version
    env.globals["activity_version"] = ACTIVITY_VERSION
    return env


def build_calendar(month_key: str, daily_keys: set[str]) -> dict:
    """构建月历数据。daily_keys 为有日报的 'YYYY-MM-DD' 集合。"""
    y, m = map(int, month_key.split("-"))
    cal = _pycal.Calendar(firstweekday=0)  # 周一为首
    weeks = []
    for week in cal.monthdatescalendar(y, m):
        row = []
        for d in week:
            if d.month != m:
                row.append(None)
            else:
                k = d.strftime("%Y-%m-%d")
                row.append({"day": d.day, "key": k if k in daily_keys else None})
        weeks.append(row)
    pm, py = (12, y - 1) if m == 1 else (m - 1, y)
    nm, ny = (1, y + 1) if m == 12 else (m + 1, y)
    return {
        "month_key": month_key,
        "label": f"{y} 年 {m} 月",
        "weeks": weeks,
        "prev": f"{py:04d}-{pm:02d}",
        "next": f"{ny:04d}-{nm:02d}",
    }


def render_report(config: Config, content: dict, nav: dict | None = None) -> Path:
    """渲染通用报告 HTML 到 site/<period>/<period_key>.html，返回路径。"""
    html = render_report_html(config, content, nav)
    out = Path(config.output_dir) / content["period"] / f"{content['period_key']}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    history = out.parent / "history" / out.name
    history_html = render_report_history_html(config, content)
    if history_html is not None:
        public_pages.write(config, history, history_html)
    else:
        history.unlink(missing_ok=True)
    public_pages.write(config, out, html)
    return out


def render_report_history_html(config: Config, content: dict) -> str | None:
    """Render only the archived reader copy, on a separate, unlisted page."""
    editions = content.get("edition_history") or []
    former_sources = content.get("revision_sources") or []
    if content.get("fallback") or not (editions or former_sources):
        return None
    key = content["period_key"]
    return _env().get_template("report_history.html").render(
        site_name=config.name, root="../../", key=key, label=periods.label(content["period"], key),
        editions=editions, former_sources=former_sources,
    )


def render_report_html(config: Config, content: dict, nav: dict | None = None) -> str:
    """将报告渲染为 HTML 字符串，供静态导出和后端路由共用。"""
    env = _env()
    tpl = env.get_template("report.html")
    if content["period"] != "daily":
        content = dict(content, overview=reconcile_overview(
            content.get("overview", []), content.get("sections", []), content.get("top_threads")))
    prepared = prepare_report_links(content)
    stats = dict(content.get("stats") or {})
    daily = content["period"] == "daily"
    source_rows = (daily_sources(stats, content.get("data_coverage") or {}) if daily
                   else report_builder.project_source_rows(stats))
    stats["by_project_source"] = source_rows
    stats["project_source_max"] = max([1] + [row["count"] or 0 for row in source_rows])
    prepared["stats"] = stats
    if daily:
        for row in prepared["overview"]:
            if not row["summary"]:
                counts = [s["count"] for s in source_rows if s["project"] == row["key"]]
                if any(counts):
                    message = "当天有社区活动，未单列精选。"
                elif counts and all(n == 0 for n in counts):
                    message = "当天未采集到该项目的新活动。"
                else:
                    message = "缺少可核实的当日活动记录。"
                row["summary_parts"] = [{"text": message}]
    return tpl.render(report=prepared, nav=nav, period_range=_period_range(
        content["period"], content["period_key"], config.timezone
    ), root="../", site_name=config.name)


def render_report_pending_html(config: Config, state: dict) -> str:
    """渲染尚未正式发布的报告状态页。"""
    env = _env()
    tpl = env.get_template("report_pending.html")
    prepared = dict(state, period_range=_period_range(
        state["period"], state["period_key"], config.timezone
    ))
    return tpl.render(state=prepared, root="../", site_name=config.name)


def _period_range(period: str, period_key: str, timezone: str) -> dict:
    """返回本地时区的闭区间标签，避免展示 UTC 和排他结束日。"""
    start_utc, end_utc = periods.window(period, period_key, timezone)
    tz = ZoneInfo(timezone)
    start = start_utc.astimezone(tz)
    end = (end_utc - timedelta(microseconds=1)).astimezone(tz)
    short = f"{start.month}.{start.day}–{end.month}.{end.day}"
    return {
        "short": short,
        "full": f"{start:%Y-%m-%d} 至 {end:%Y-%m-%d}",
        "name": periods.label(period, period_key),
        "label": f"{periods.label(period, period_key)}（{short}）"
        if period == "weekly" else periods.label(period, period_key),
    }


def render_index(config: Config, ctx: dict, filename: str = "index.html") -> Path:
    """Export the home page with recent cards and a complete report calendar."""
    html = render_index_html(config, ctx)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_index_html(config: Config, ctx: dict) -> str:
    """将首页渲染为 HTML 字符串。"""
    env = _env()
    tpl = env.get_template("index.html")
    prepared = dict(ctx)
    if "archive" not in prepared:
        prepared["archive"] = build_archive_index(
            *([item["period_key"] for item in ctx.get(period, [])]
              for period in ("daily", "weekly", "monthly")),
            timezone=config.timezone,
        )
    prepared["archive_views"] = build_archive_views(prepared["archive"])
    prepared.setdefault("generation_states", {
        "daily": [], "weekly": [], "monthly": [],
    })
    for period in ("daily", "weekly", "monthly"):
        prepared[period] = _with_generated_dates(
            list(ctx.get(period, [])), config.timezone
        )
    return tpl.render(ctx=prepared, root="", site_name=config.name)


def daily_sources(stats: dict, coverage: dict) -> list[dict]:
    """Keep every tracked channel visible; only verified empty scans imply zero."""
    structured = stats.get("by_project_source")
    legacy = stats.get("by_project")
    breakdown = isinstance(structured, list) or isinstance(legacy, dict)
    counts = {(s["project"], s["source"]): s["count"]
              for s in report_builder.project_source_rows(stats) if s["count"] > 0}
    statuses = {(s.get("project"), s.get("source")): s.get("status")
                for s in coverage.get("sources", []) if isinstance(s, dict)}
    rows = []
    for definition in report_builder.PROJECT_SOURCE_ORDER:
        key = definition["collector_project"]
        channel = (key, definition["collector_source"])
        state = statuses.get(channel, "unknown" if statuses else coverage.get("status"))
        if state not in ("complete", "partial"):
            state = "unknown"
        value = counts.get((definition["project"], definition["source"]))
        if value is None:
            if (breakdown or stats.get("total_items") == 0) and state == "complete":
                value = 0
            elif isinstance(legacy, dict) and legacy.get(key) == 0:
                value = 0
            else:
                state = "missing"
        rows.append(dict(definition, count=value, coverage=state))
    return rows


def render_activity_html(config: Config, conn: sqlite3.Connection) -> str:
    days = activity_days(conn, config)
    for day in days:
        day["channels"] = daily_sources(day["stats"], day["coverage"])
    return _env().get_template("activity.html").render(
        root="", site_name=config.name, days=days,
        projects={key: list(group) for key, group in groupby(
            report_builder.PROJECT_SOURCE_ORDER, key=lambda s: s["project"])},
        coverage_labels=dict(complete="完整", partial="部分覆盖", unknown="未核验", missing="无记录"))


def render_activity(config: Config, conn: sqlite3.Connection) -> Path:
    path = config.output_dir / "activity.html"
    (path.parent / "assets").mkdir(parents=True, exist_ok=True)
    for name in ACTIVITY_ASSET_NAMES:
        shutil.copyfile(ASSETS_DIR / name, path.parent / "assets" / name)
    public_pages.write(config, path, render_activity_html(config, conn))
    return path


def render_about(config: Config, filename: str = "about.html") -> Path:
    """导出关于页面。"""
    html = render_about_html(config)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_about_html(config: Config) -> str:
    """将关于页面渲染为 HTML 字符串。"""
    env = _env()
    tpl = env.get_template("about.html")
    return tpl.render(root="", site_name=config.name)


def render_not_found(config: Config) -> str:
    return _env().get_template("not_found.html").render(root="/", site_name=config.name)


def render_industry_html(config: Config, page: str = "index", *, editions: list | None = None) -> str | None:
    from virt_report import industry

    context = dict(root="../", site_name=config.name, publication_title=industry.TITLE,
                   style_version=hashlib.sha256((ASSETS_DIR / "industry.css").read_bytes()).hexdigest()[:12])
    if page == "overview":
        providers = industry.cloud_platforms()
        return _env().get_template("industry_overview.html").render(
            **context, providers=providers,
            tables_version=hashlib.sha256((ASSETS_DIR / "cloud-tables.js").read_bytes()).hexdigest()[:12],
            layers=industry.overview_layers(source_offset=sum(len(p['sources']) for p in providers)),
            milestones=industry.technology_milestones(providers))
    if page == "archive":
        if editions is None:
            editions = industry.issues(config)
        issue = previous = following = None
    else:
        issue, previous, following = industry.edition_page(
            config, None if page == "index" else page, editions=editions)
        if page != "index" and issue is None:
            return None

    def week_label(key: str) -> str:
        return _period_range("weekly", key, industry.BEIJING.key)["label"]

    return _env().get_template("industry.html").render(
        **context, archive=page == "archive", issue=issue, editions=editions, previous=previous,
        following=following, week_label=week_label)


def render_industry(config: Config) -> list[Path]:
    """Export only published briefs. Write the index after its link targets exist."""
    from virt_report import industry

    editions = industry.issues(config)
    for name in INDUSTRY_ASSET_NAMES:
        industry.write_text(config.output_dir / "assets" / name, (ASSETS_DIR / name).read_text(encoding="utf-8"))
    paths = []
    for page in ["overview", *(issue["week"] for issue in editions), "archive", "index"]:
        path = config.output_dir / "industry" / f"{page}.html"
        public_pages.write(config, path, render_industry_html(config, page, editions=editions))
        paths.append(path)
    from virt_report.rss import industry_feed
    industry.write_text(config.output_dir / "industry/feed.xml", industry_feed(config))
    return paths


def render_search(config: Config, result: dict, filename: str = "search.html") -> Path:
    """导出搜索入口；带查询参数的结果由动态服务返回。"""
    from virt_report import editorial_search
    catalogue = editorial_search.catalogue(config=config)
    filename_data, data = data_assets.bundle("editorial-index", {"editorial-search-data": catalogue})
    html = render_search_html(config, result, static_mode=True, catalogue=catalogue, data_asset=filename_data)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    assets = Path(config.output_dir) / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    data_assets.write(assets, (filename_data, data))
    for name in SEARCH_ASSET_NAMES:
        shutil.copyfile(ASSETS_DIR / name, assets / name)
    public_pages.write(config, out, html)
    return out


MAX_VERSION_NOTES = 5


def render_versions_html(config: Config, content: dict) -> str:
    """Present software releases and protocol documents in one project browser."""
    prepared = dict(content)
    prepared["checked_date"] = _local_date(content.get("checked_at"), config.timezone)
    prepared.setdefault("topics", {})
    software = [dict(row, anchor=f'release-{row["project"]}-{row["version"]}')
                for row in content["releases"] if row["kind"] == "feature"]
    specifications = [dict(row, project="virtio", project_label="Virtio",
                           year=row["released_on"][:4], kind="specification", topics=["virtio"],
                           anchor=f'release-virtio-{row["version"]}-{row["stage"].lower()}')
                      for row in content.get("specifications", [])]
    prepared["projects"] = dict(content["projects"])
    if specifications:
        prepared["projects"]["virtio"] = "Virtio"
    project_order = {key: index for index, key in enumerate(
        ("qemu", "kvm", "libvirt", "virtio", "dpdk", "spdk"))}
    prepared["projects"] = dict(sorted(
        prepared["projects"].items(),
        key=lambda pair: project_order.get(pair[0], len(project_order)),
    ))
    releases = software + specifications
    # Bound the reader-facing lists without truncating the source snapshot.
    for item in releases:
        for field in ("notes", "highlights"):
            if item.get(field):
                item[field] = list(dict.fromkeys(item[field]))[:MAX_VERSION_NOTES]
    releases.sort(key=lambda row: (row["released_on"], row["project"]), reverse=True)
    prepared["releases"] = releases
    prepared["default_project"] = "qemu"
    prepared["years"] = sorted({row["year"] for row in releases}, reverse=True)
    prepared["year_groups"] = [
        {"year": year, "releases": [row for row in releases if row["year"] == year],
         "initial_count": sum(row["year"] == year and row["project"] == prepared["default_project"]
                              for row in releases)}
        for year in prepared["years"]
    ]
    prepared["initial_count"] = sum(row["project"] == prepared["default_project"] for row in releases)
    prepared["initial_pages"] = max(1, (prepared["initial_count"] + 9) // 10)
    prepared["coverage"] = [
        {"name": name, "year": min((row["year"] for row in software
                                   if row["project"] == project), default="—")}
        for project, name in content["projects"].items()
    ]
    prepared["latest"] = [next((row for row in releases
                                 if row["project"] == project
                                 and (row["kind"] == "feature" or (
                                     row["kind"] == "specification"
                                     and re.fullmatch(r"CS\d{2}", row["stage"])))), None)
                          for project in prepared["projects"]]
    return _env().get_template("versions.html").render(
        content=prepared, root="", site_name=config.name,
    )


@lru_cache(maxsize=1)
def _mechanism_diagrams() -> dict[str, dict]:
    """Reserve offline figures' intrinsic space before lazy images load."""
    diagrams = {}
    for name in MECHANISM_DIAGRAM_NAMES:
        svg = ElementTree.parse(ASSETS_DIR / f"{name}.svg").getroot()
        diagrams[name] = {
            "width": round(float(svg.attrib["width"])),
            "height": round(float(svg.attrib["height"])),
            "source": (ASSETS_DIR.parents[1] / "content" / "diagrams" / f"{name}.mmd"
                       ).read_text(encoding="utf-8"),
        }
    return diagrams


@lru_cache(maxsize=1)
def _mechanism_digest():
    digest = hashlib.sha256()
    for filename in MECHANISM_ASSET_NAMES:
        digest.update((ASSETS_DIR / filename).read_bytes())
    return digest


@lru_cache(maxsize=128)
def _render_mechanism_page(site_name: str, slug: str | None, external_data: bool = False) -> str | None:
    """Render immutable editorial pages once; no database or network work."""
    from virt_report import mechanisms

    article = mechanisms.get_article(slug) if slug is not None else None
    if slug is not None and article is None:
        redirect = mechanisms.get_redirect(slug)
        if redirect:
            return _env().get_template("mechanism_redirect.html").render(
                target=mechanisms.get_article(redirect["target"]),
                redirect=redirect,
            )
        return None
    digest = _mechanism_digest().copy()
    flow = mechanisms.get_flow(article["flow"]) if article and article.get("flow") else None
    if article and article.get("flow") and flow is None:
        raise ValueError("An interactive article must use a registered flow")
    if flow is not None:
        digest.update(json.dumps(flow, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    io_scenarios = mechanisms.get_io_scenarios() if article and article.get("scenario_catalog") else None
    if io_scenarios is not None:
        digest.update(json.dumps(io_scenarios, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    demo = None
    if article and article.get("execution_demo"):
        from virt_report.execution_demos import get_demo
        demo = get_demo(article["execution_demo"])
        if demo is None:
            raise ValueError("An interactive article must use a registered execution demo")
        digest.update(json.dumps(demo, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    context = dict(
        article=article, articles=mechanisms.articles(), topics=mechanisms.topics(),
        flow=flow, io_scenarios=io_scenarios, demo=demo,
        data_asset=data_assets.article(slug)[0] if external_data and article and article.get("execution_demo") else None,
        topic_groups=mechanisms.topic_groups() if article is None else (),
        topic=mechanisms.get_topic(article["topic"]) if article else None,
        root="../" if article else "",
        site_name=site_name, mechanism_asset_version=digest.hexdigest()[:12],
        mechanism_diagrams=_mechanism_diagrams() if article else {},
    )
    if article:
        stylesheets = [article.get("stylesheet"), *article.get("extra_stylesheets", ())]
        if article.get("execution_demo"):
            stylesheets.extend(("execution-demo.css", "walkthrough.css"))
        scripts = []
        if article.get("execution_demo") or article.get("flow"):
            scripts.extend(("walkthrough-fullscreen.js", "walkthrough-routing.js",
                            "walkthrough-components.js", "walkthrough-events.js"))
        scripts.append(article.get("model_script"))
        if article.get("flow") == "virtio-blk-read":
            scripts.append("disk-completion-model.js")
        scripts.append(article.get("script"))
        if article.get("execution_demo") and not article.get("flow"):
            scripts.extend(("execution-model.js", "execution-demo.js"))
        scripts.extend(article.get("extra_scripts", ()))
        context["article_stylesheets"] = list(dict.fromkeys(filter(None, stylesheets)))
        context["article_scripts"] = list(dict.fromkeys(filter(None, scripts)))
        if any(name not in MECHANISM_ASSET_NAMES
               for name in context["article_stylesheets"] + context["article_scripts"]):
            raise ValueError("Article assets must be registered local files")
        if article.get("source"):
            source = article["source"]
            if not re.fullmatch(r"[a-z0-9-]+\.md", source) or article.get("template"):
                raise ValueError("An article must select one local Markdown source or HTML template")
            env = _env()
            component_names = article.get("components", [])
            if any(not re.fullmatch(r"_[a-z0-9_]+_lab\.html", name) for name in component_names):
                raise ValueError("Markdown components must be local lab templates")
            diagram = env.get_template("_mechanism_diagram.html").make_module(context).diagram
            body = render_article_markdown(
                (ARTICLES_DIR / source).read_text(encoding="utf-8"),
                baselines=env.get_template("_mechanism_baselines.html").render(**context),
                diagrams={name: (lambda title, description, name=name:
                                 diagram(name, title, description))
                          for name in MECHANISM_DIAGRAM_NAMES},
                components={name: (lambda name=name: env.get_template(name).render(**context))
                            for name in component_names},
            )
        else:
            body = _env().get_template(article["template"]).render(**context)
        # URL fragments never reach the HTTP server. Preserve legacy anchors in
        # the destination so both HTTP and static redirects retain their meaning.
        aliases = [(article.get("anchor_aliases", {}))]
        for redirect in mechanisms.redirects():
            if redirect["target"] != slug:
                continue
            aliases.append(redirect.get("anchors", {}))
        for mapping in aliases:
            for old, new in mapping.items():
                if f'id="{old}"' not in body:
                    alias = (f'<span id="{old}" class="mechanism-topic-alias" '
                             'aria-hidden="true"></span>\n')
                    marker = re.search(fr'<(?:section|h3) id="{re.escape(new)}"', body)
                    if marker:
                        body = body[:marker.start()] + alias + body[marker.start():]
        body = canonicalize_article_links(body, mechanisms.redirects())
        body = compact_references(body)
        context["article_body"], context["article_outline"] = prepare_outline(body, article["sections"])
    return _env().get_template("mechanism.html" if article else "mechanisms.html").render(**context)


def render_mechanisms_html(config: Config, slug: str | None = None, *, external_data: bool = False) -> str | None:
    """Return the catalogue or an allowlisted article, or None for unknown slugs."""
    return _render_mechanism_page(config.name, slug, external_data)


def render_mechanisms(config: Config) -> list[Path]:
    """Export explanations independently of historical reports and runtime data."""
    from virt_report import mechanisms

    assets = config.output_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    for filename in MECHANISM_ASSET_NAMES:
        shutil.copyfile(ASSETS_DIR / filename, assets / filename)
    paths = []
    for slug in (None, *(article["slug"] for article in mechanisms.articles()),
                 *(entry["slug"] for entry in mechanisms.redirects())):
        path = config.output_dir / (f"mechanisms/{slug}.html" if slug else "mechanisms.html")
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = data_assets.article(slug) if slug else None
        if payload:
            data_assets.write(assets, payload)
        public_pages.write(config, path, render_mechanisms_html(config, slug, external_data=True))
        paths.append(path)
    # Keep old bookmarks working without a separate KVM catalogue.
    path = config.output_dir / "kvm" / "index.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_env().get_template("mechanism_category_redirect.html").render(
        target="../mechanisms.html#kvm-internals", title="KVM 原理",
    ), encoding="utf-8")
    paths.append(path)
    # An in-place export may still contain these two retired public files.
    for retired in ("mechanisms/virtio-balloon.html", "assets/balloon-page-handoff.svg"):
        (config.output_dir / retired).unlink(missing_ok=True)
    return paths


def render_versions(config: Config, content: dict) -> Path:
    """Export only the version timeline, without rebuilding other pages."""
    out = config.output_dir / "versions.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, render_versions_html(config, content))
    return out


def render_search_html(config: Config, result: dict, *, static_mode: bool = False,
                       catalogue: dict | None = None, data_asset: str | None = None) -> str:
    """Render grouped editorial and community search without network or LLM calls."""
    from urllib.parse import urlencode
    from virt_report import editorial_search

    env = _env()
    tpl = env.get_template("search.html")
    prepared = dict(result)

    def page_url(page: int) -> str:
        values = {
            "q": prepared.get("query", ""),
            "project": prepared.get("project", ""),
            "category": prepared.get("category", ""),
            "architecture": prepared.get("architecture", ""),
            "sort": prepared.get("sort", "relevance"),
            "per_page": prepared.get("per_page", 10),
            "page": page,
        }
        return "search.html?" + urlencode({
            key: value for key, value in values.items()
            if value not in ("", None)
        }) + "#search-results"

    prepared["prev_url"] = (
        page_url(prepared["page"] - 1) if prepared.get("page", 1) > 1 else ""
    )
    prepared["next_url"] = (
        page_url(prepared["page"] + 1)
        if prepared.get("page", 1) < prepared.get("pages", 0) else ""
    )
    if catalogue is None and (static_mode or prepared.get("query")):
        catalogue = editorial_search.catalogue(config)
    editorial = editorial_search.find(prepared.get("query", ""), catalogue)
    return tpl.render(
        result=prepared, static_mode=static_mode, root="", site_name=config.name,
        editorial=editorial, sections=editorial_search.SECTIONS, preview_count=3,
        has_editorial=any(editorial[key] for key in editorial_search.SECTIONS),
        editorial_catalogue=catalogue if static_mode else None,
        editorial_asset=data_asset,
        search_asset_version=SEARCH_ASSET_VERSION,
    )


def render_archive(config: Config, period: str, reports: list[dict]) -> Path:
    """导出某一报告类型的归档页。"""
    html = render_archive_html(config, period, reports)
    out = Path(config.output_dir) / period / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_archive_html(config: Config, period: str, reports: list[dict],
                        generation_states: list[dict] | None = None) -> str:
    """渲染日报、周报或月报归档页。"""
    env = _env()
    tpl = env.get_template("archive.html")
    enriched = [dict(item,
                     generated_date=_local_date(
                         item.get("generated_at"), config.timezone
                     ),
                     period_range=_period_range(
                         period, item["period_key"], config.timezone
                     )) for item in reports]
    return tpl.render(
        period=period, reports=enriched,
        generation_states=generation_states or [], root="../", site_name=config.name,
    )


def render_kvm_forum(config: Config, editions: list[dict], analysis: dict) -> Path:
    """Export the yearly index and only the explicitly reviewed annual pages."""
    html = render_kvm_forum_html(config, editions, analysis)
    out = Path(config.output_dir) / "kvm-forum.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    assets = out.parent / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    for filename in FORUM_ASSET_NAMES:
        shutil.copyfile(ASSETS_DIR / filename, assets / filename)
    for edition in editions:
        if not edition.get("review"):
            continue
        review_path = out.parent / edition["review"]["path"]
        review_path.parent.mkdir(parents=True, exist_ok=True)
        public_pages.write(config, review_path, render_kvm_forum_review_html(config, edition))
    return out


def render_kvm_forum_html(config: Config, editions: list[dict], analysis: dict) -> str:
    env = _env()
    tpl = env.get_template("kvm_forum.html")
    return tpl.render(editions=editions, analysis=analysis, root="", site_name=config.name,
                      forum_asset_version=_forum_asset_version())


@lru_cache(maxsize=1)
def _forum_asset_version() -> str:
    return hashlib.sha256(b"".join(
        (ASSETS_DIR / name).read_bytes() for name in FORUM_ASSET_NAMES
    )).hexdigest()[:12]


def render_kvm_forum_review_html(config: Config, edition: dict) -> str:
    """Render authored slides-based reviews with the shared article layout and outline."""
    from virt_report.kvm_forum import EDITIONS_DIR

    env = _env()
    review = edition["review"]
    source_template = env.get_template("_forum_talk_source.html")
    body = render_article_markdown(
        (EDITIONS_DIR / review["source"]).read_text(encoding="utf-8"),
        baselines="", diagrams={}, require_baselines=False,
        components={f'talk-source-{talk["id"]}': (
            lambda talk=talk: source_template.render(talk=talk)
        ) for talk in review["talks"]},
    )
    sections = [{"id": "preface", "title": "本届观察"}, *(
        {"id": talk["id"], "title": talk["title"]} for talk in review["talks"]
    )]
    body, outline = prepare_outline(body, sections)
    return env.get_template("kvm_forum_review.html").render(
        edition=edition, review=review, article_body=body, article_outline=outline,
        root="../", site_name=config.name, forum_asset_version=_forum_asset_version(),
    )


def render_conferences(config: Config, content: dict, filename: str = "conferences.html") -> Path:
    """Export the editor-maintained conference directory."""
    html = render_conferences_html(config, content)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_conferences_html(config: Config, content: dict) -> str:
    return _env().get_template("conferences.html").render(
        content=content, root="", site_name=config.name,
    )


def render_academic_conferences(
        config: Config, content: dict,
        filename: str = "academic-conferences.html") -> Path:
    """Export the cross-venue academic conference timeline."""
    html = render_academic_conferences_html(config, content)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    (out.parent / "assets").mkdir(exist_ok=True)
    shutil.copyfile(ASSETS_DIR / "forum.css", out.parent / "assets" / "forum.css")
    public_pages.write(config, out, html)
    return out


def _research_periods(analysis: dict) -> list[dict]:
    """Group related years for display; new years stand alone by default."""
    groups = {}
    for period in analysis.get("periods", []):
        for year in range(period["start"], period["end"] + 1):
            if year in groups:
                raise ValueError(f"研究阶段重复覆盖 {year} 年")
            groups[year] = period

    periods = {}
    for item in sorted(analysis["years"], key=lambda row: row["year"], reverse=True):
        year = item["year"]
        group = groups.get(year, {})
        key = group.get("end", year)
        period = periods.setdefault(key, {"headline": group.get("headline"),
                                          "trend": group.get("trend"), "years": []})
        period["years"].append(item)
    for period in periods.values():
        years = period["years"]
        newest, oldest = years[0]["year"], years[-1]["year"]
        if newest == oldest:
            row = years[0]
            period.update(label=str(newest), headline=row["headline"], anchor=f"year-{newest}",
                          trend=row.get("trend") or row.get("summary", ""))
        else:
            period.update(label=f"{oldest}—{newest}", anchor=f"period-{oldest}-{newest}")
    return list(periods.values())


def render_academic_conferences_html(config: Config, content: dict) -> str:
    env = _env()
    tpl = env.get_template("academic_conferences.html")
    return tpl.render(content=content, periods=_research_periods(content["analysis"]),
                      root="", site_name=config.name, forum_asset_version=_forum_asset_version())


def render_conference_papers(
        config: Config, content: dict,
        filename: str = "conference-papers.html") -> Path:
    """Export the filterable reviewed-paper catalogue."""
    html = render_conference_papers_html(config, content)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_conference_papers_html(config: Config, content: dict) -> str:
    env = _env()
    tpl = env.get_template("conference_papers.html")
    venues_by_key = {item["key"]: item for item in content["venues"]}
    return tpl.render(content=content, venues_by_key=venues_by_key, root="",
                      site_name=config.name)


def render_topics(config: Config, groups: list[dict]) -> Path:
    """导出专题聚合页。"""
    html = render_topics_html(config, groups)
    out = Path(config.output_dir) / "topics.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_topics_html(config: Config, groups: list[dict]) -> str:
    """渲染运维与性能专题聚合页。"""
    env = _env()
    tpl = env.get_template("topics.html")
    return tpl.render(groups=groups, root="", site_name=config.name)


def render_topic_detail_html(config: Config, topic: dict) -> str:
    env = _env()
    tpl = env.get_template("topic_detail.html")
    return tpl.render(topic=topic, root="../../", site_name=config.name)


def render_topic_detail(config: Config, topic: dict) -> Path:
    html = render_topic_detail_html(config, topic)
    out = Path(config.output_dir) / "topics" / topic["key"] / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_metrics(config: Config, metrics: dict, filename: str = "metrics.html") -> Path:
    html = render_metrics_html(config, metrics)
    out = Path(config.output_dir) / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    public_pages.write(config, out, html)
    return out


def render_metrics_html(config: Config, metrics: dict) -> str:
    env = _env()
    tpl = env.get_template("metrics.html")
    return tpl.render(metrics=metrics, root="", site_name=config.name)


def render_metrics_login_html(config: Config, error: bool = False) -> str:
    env = _env()
    tpl = env.get_template("metrics_login.html")
    return tpl.render(error=error, root="", site_name=config.name)
