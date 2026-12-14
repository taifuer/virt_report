"""通用周期报告生成器 (daily / weekly / monthly)。

取周期窗口内 Top 线程 -> LLM 总结 -> 结构化内容 (含 themes/takeaways/dynamics/stats)。
无 LLM key 或调用失败时可生成内部模板降级内容；自动任务只发布 AI 正稿。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from virt_report import db
from virt_report.config import Config
from virt_report.processing import engineering, events
from virt_report.processing.architecture import (
    detect_architectures,
    focus_priority,
    normalize_architectures,
)
from virt_report.processing.category import category_label, classify_change, evidenced_category
from virt_report.processing.topics import topic_links_for_item
from virt_report.report_projects import (
    OVERVIEW_PROJECTS, REPORT_PROJECTS, VIRTIO_SOURCES, in_project_order, project_of,
    projects_for_period, reconcile_overview, source_in_report,
)
from . import billing, evidence as evidence_rules, llm_provider, periods, prompts, repair

log = logging.getLogger(__name__)

# 每周期喂给 LLM 的线程数上限。V4 Flash 支持 1M 上下文；候选数仍按信噪比和
# 成本约束，而不是为了填满上下文盲目扩大。
TOP_N = {"daily": None, "weekly": 60, "monthly": 100}  # daily 用 config.llm.daily_top_n
# V4 Flash 最大输出为 384K；思考 token 与最终 JSON 共用输出预算。以下上限可避免
# 日报在 high reasoning 下被 12K 提前截断，同时保留明确的成本边界。
MAX_TOKENS = {"daily": 32768, "weekly": 49152, "monthly": 65536}
MAX_RETRY_TOKENS = 98304
# 保持 high；按本项目报告质量和耗时评估，避免随模型升级直接提高强度。
REASONING_EFFORT = {"daily": "high", "weekly": "high", "monthly": "high"}
# 采集层单段证据上限为 600 字；V4 Flash 的 1M 上下文足以让长周期报告保留
# 完整的 opening/latest/review 证据，不再为月报额外截成 250 字。
# review_context already selects bounded spans. Re-cutting that opening at
# 600 could replace the causal clause with a second, unrelated closing span.
EXCERPT_LEN = {"daily": 900, "weekly": 900, "monthly": 900}
ITEM_LIMIT = engineering.ITEM_LIMIT
LEGACY_ITEM_LIMIT = {"daily": 30, "weekly": 27, "monthly": 36}
DAILY_CONTINUING_LIMIT = 5
PERIOD_ANALYSIS_LIMIT = {"weekly": 3, "monthly": 4}
PERIOD_ANALYSIS_REF_LIMIT = 5

# 报告统计的固定展示顺序。collector_* 对应采集/数据库内部标识，其余字段是
# 保存到新报告中的稳定、可读结构；历史报告仍通过 by_project 兼容。
PROJECT_SOURCE_ORDER = (
    {
        "collector_project": "qemu-devel", "collector_source": "ml",
        "project": "qemu", "project_label": "QEMU",
        "source": "mailing_list", "source_label": "邮件列表",
    },
    {
        "collector_project": "qemu", "collector_source": "gitlab",
        "project": "qemu", "project_label": "QEMU",
        "source": "gitlab", "source_label": "GitLab",
    },
    {
        "collector_project": "kvm", "collector_source": "ml",
        "project": "kvm", "project_label": "KVM",
        "source": "mailing_list", "source_label": "邮件列表",
    },
    {
        "collector_project": "libvir-list", "collector_source": "ml",
        "project": "libvirt", "project_label": "Libvirt",
        "source": "mailing_list", "source_label": "邮件列表",
    },
    {
        "collector_project": "libvirt", "collector_source": "gitlab",
        "project": "libvirt", "project_label": "Libvirt",
        "source": "gitlab", "source_label": "GitLab",
    },
)

_PROJECT_SOURCE_BY_LEGACY_KEY = {
    item["collector_project"]: item for item in PROJECT_SOURCE_ORDER
}
_PROJECT_SOURCE_BY_PUBLIC_KEY = {
    (item["project"], item["source"]): item for item in PROJECT_SOURCE_ORDER
}


def _source_fields(source: str) -> tuple[str, str]:
    """Return the stable source key and its Chinese display label."""
    if source in ("ml", "mailing_list"):
        return "mailing_list", "邮件列表"
    if source == "gitlab":
        return "gitlab", "GitLab"
    return source, source


def _project_source_breakdown(
        counts: dict[tuple[str, str], int]) -> list[dict]:
    """Build a stable project/source breakdown without dropping future sources."""
    remaining = dict(counts)
    rows: list[dict] = []
    for definition in PROJECT_SOURCE_ORDER:
        identity = (
            definition["collector_project"], definition["collector_source"]
        )
        count = remaining.pop(identity, 0)
        if count:
            rows.append({
                "project": definition["project"],
                "project_label": definition["project_label"],
                "source": definition["source"],
                "source_label": definition["source_label"],
                "count": count,
            })
    for (project, source), count in sorted(remaining.items()):
        if not count:
            continue
        source_key, source_label = _source_fields(source)
        rows.append({
            "project": project,
            "project_label": project,
            "source": source_key,
            "source_label": source_label,
            "count": count,
        })
    return rows


def project_source_rows(stats: dict) -> list[dict]:
    """Return ordered display rows for new and legacy report statistics.

    New reports carry ``by_project_source``. Older saved JSON only has the
    collector-oriented ``by_project`` mapping, so derive the same rows from it
    at render time instead of requiring a historical data migration.
    """
    structured = stats.get("by_project_source")
    if isinstance(structured, list):
        known_counts: dict[tuple[str, str], int] = {}
        unknown_rows: list[dict] = []
        for raw in structured:
            if not isinstance(raw, dict):
                continue
            try:
                count = int(raw.get("count", 0))
            except (TypeError, ValueError):
                continue
            if count <= 0:
                continue
            project = str(raw.get("project", "")).strip()
            source, source_label = _source_fields(
                str(raw.get("source", "")).strip()
            )
            definition = _PROJECT_SOURCE_BY_PUBLIC_KEY.get((project, source))
            if definition:
                key = (definition["project"], definition["source"])
                known_counts[key] = known_counts.get(key, 0) + count
            elif project:
                unknown_rows.append({
                    "project": project,
                    "project_label": str(
                        raw.get("project_label") or project
                    ),
                    "source": source,
                    "source_label": str(
                        raw.get("source_label") or source_label
                    ),
                    "count": count,
                })

        rows = []
        for definition in PROJECT_SOURCE_ORDER:
            count = known_counts.get(
                (definition["project"], definition["source"]), 0
            )
            if count:
                rows.append({
                    "project": definition["project"],
                    "project_label": definition["project_label"],
                    "source": definition["source"],
                    "source_label": definition["source_label"],
                    "count": count,
                })
        rows.extend(sorted(
            unknown_rows,
            key=lambda row: (
                row["project_label"].casefold(), row["source_label"].casefold()
            ),
        ))
        return rows

    rows = []
    for project, raw_count in (stats.get("by_project") or {}).items():
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        definition = _PROJECT_SOURCE_BY_LEGACY_KEY.get(project)
        if definition:
            rows.append({
                "project": definition["project"],
                "project_label": definition["project_label"],
                "source": definition["source"],
                "source_label": definition["source_label"],
                "count": count,
            })
        else:
            rows.append({
                "project": project,
                "project_label": project,
                "source": "",
                "source_label": "",
                "count": count,
            })
    order = {
        (item["project"], item["source"]): index
        for index, item in enumerate(PROJECT_SOURCE_ORDER)
    }
    return sorted(rows, key=lambda row: (
        order.get((row["project"], row["source"]), len(order)),
        row["project_label"].casefold(), row["source_label"].casefold(),
    ))


def _merge_usage(total: dict, current: dict) -> None:
    """累加多次模型响应的 token 用量，避免截断重试低估成本。"""
    for key, value in (current or {}).items():
        if isinstance(value, dict):
            nested = total.setdefault(key, {})
            if isinstance(nested, dict):
                _merge_usage(nested, value)
        elif isinstance(value, (int, float)):
            total[key] = total.get(key, 0) + value


def _complete_llm_json(parsed: dict | None, finish_reason: str | None) -> bool:
    """即使 JSON 可解析，length 也代表响应被上限截断，不能正式发布。"""
    return isinstance(parsed, dict) and bool(parsed) and finish_reason != "length"



def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_root(thread_key: str) -> str:
    parts = thread_key.split(":", 2)
    return parts[2] if len(parts) == 3 else thread_key


def _thread_context(conn: sqlite3.Connection, row,
                    end_iso: str | None = None, excerpt_len: int = 600) -> dict:
    from virt_report.processing.review_context import same_revision
    from virt_report.summarize import mail_context

    items = db.get_thread_items_as_of(conn, row, end_iso or db.now_utc_iso())
    if not items:
        return {"excerpt": "", "latest_excerpt": "", "review_excerpt": "",
                "state": ""}
    ctx = row.get("editorial_context", {}) if isinstance(row, dict) else {}
    opening, latest = ctx.get("opening", {}), ctx.get("latest", {})
    scoped = [item for item in items if same_revision(dict(row), item)]
    latest_item = scoped[-1] if scoped else items[0]
    review_item = next((item for item in reversed(scoped) if mail_context.has_review(mail_context.body(item))), None)
    try:
        raw = json.loads(latest_item["raw_json"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    root = dict(row).get("revision_root") or _parse_root(row["thread_key"])
    from virt_report.processing.mail_proof import application_status
    proof = row.get("application_status") if isinstance(row, dict) else None
    proof = application_status(scoped, root) if proof is None else proof
    application = proof if proof.get("scope") == "series" else {}
    partial = proof if proof.get("scope") == "partial" else {}
    state = (raw.get("state", "") or "") if latest_item.get("history_known", True) else ""
    if application:
        state = "applied"
    return {
        "excerpt": mail_context.excerpt(opening.get("excerpt") or mail_context.body(items[0]), excerpt_len),
        "message_ids": (sorted({item["message_id"].strip().strip("<>") for item in items})
                        if all(item["source"] == "ml" and item.get("message_id") for item in items) else []),
        "latest_excerpt": (latest.get("excerpt", "")[:excerpt_len] if ctx else
                           mail_context.excerpt(mail_context.body(latest_item), excerpt_len) if len(scoped) > 1 else ""),
        "review_excerpt": mail_context.excerpt(mail_context.body(review_item), excerpt_len) if review_item else "",
        "discussion_evidence": ctx.get("reviews") or mail_context.discussion_evidence(
            scoped, [items[0], latest_item, *([review_item] if review_item else [])]),
        "opening_at": opening.get("at") or items[0].get("activity_at") or items[0]["created_at"],
        "latest_at": latest.get("at", "") if ctx else latest_item.get("activity_at") or latest_item["created_at"],
        "review_at": (review_item.get("activity_at") or review_item["created_at"]) if review_item else "",
        "state": state,
        "application_evidence": application,
        "application_status": proof,
        "partial_application": partial,
        "author": items[0].get("author") or "",
        "history_known": items[-1].get("history_known", True),
        "evidence_note": items[-1].get("history_note") or "",
    }


def _daily_report_history(conn: sqlite3.Connection, period_key: str,
                          limit: int = 14) -> dict[str, dict]:
    """Return the most recent published context for each URL before a daily report."""
    history: dict[str, dict] = {}
    rows = conn.execute(
        "SELECT period_key,content_json FROM reports WHERE period='daily' "
        "AND period_key<? ORDER BY period_key DESC LIMIT ?", (period_key, limit),
    ).fetchall()
    for row in rows:
        try:
            content = json.loads(row["content_json"])
        except (TypeError, ValueError):
            continue
        if content.get("fallback"):
            continue
        cards = {t.get("ref"): t for t in content.get("top_threads", [])}
        for section in content.get("sections", []):
            for item in section.get("items", []):
                url = item.get("url")
                if url and url not in history:
                    card = cards.get(item.get("ref"), {})
                    history[url] = {
                        "period_key": row["period_key"],
                        "summary": item.get("summary", "") or "",
                        "impact": item.get("impact", "") or "",
                        "status": item.get("status", "") or "",
                        "update_id": card.get("update_id"),
                        "series_version": card.get("series_version"),
                    }
                    identity = events.series_key(card.get("project", ""), card.get("subject", ""),
                                                 card.get("author", ""))
                    if identity:
                        history.setdefault(identity[0], history[url])
                    if card.get("event_key"):
                        history.setdefault(card["event_key"], history[url])
                    archives = list(card.get("crossposts", []))
                    for version in card.get("related_versions", []):
                        archives.extend([version, *version.get("sources", [])])
                    for archive in archives:
                        if archive.get("url"):
                            history.setdefault(archive["url"], history[url])
    return history


def _build_threads_data(conn: sqlite3.Connection, rows, excerpt_len: int = 300,
                        history: dict[str, dict] | None = None,
                        end_iso: str | None = None) -> list[dict]:
    data = []
    for i, r in enumerate(rows, 1):
        context = _thread_context(conn, r, end_iso, excerpt_len)
        if not context.get("history_known", True):
            # A timestamp alone is not enough evidence for a technical summary.
            continue
        architectures = (r.get("engineering", {}).get("architectures")
                         or detect_architectures((r["subject"], r["topic_tag"])))
        previous = r.get("previous") or (history or {}).get(r["url"])
        data.append({
            "ref": f"T{i:03d}",
            "rank": i,
            "project": r["project"],
            "source_channel": r["project"], "software_project": r.get("software_project"),
            "target_proof": r.get("target_proof", {}),
            "source": r["source"],
            "author": context.get("author", ""),
            "kind": r["kind"],
            "category": classify_change(r["kind"], r["subject"], passages=(
                                        ((r.get("editorial_context") or {}).get("opening") or {}).get("excerpt") or context["excerpt"],),
                                        assessment=r.get("engineering")), "category_policy": engineering.POLICY,
            "msg_count": r["message_count"],
            "participants": r["participant_count"],
            "topic": r["topic_tag"],
            "subject": r["subject"],
            "excerpt": context["excerpt"],
            "latest_excerpt": context["latest_excerpt"],
            "review_excerpt": context["review_excerpt"],
            "discussion_evidence": context.get("discussion_evidence", []),
            "opening_at": context.get("opening_at", ""),
            "latest_at": context.get("latest_at", ""),
            "review_at": context.get("review_at", ""),
            "state": context["state"],
            "application_evidence": context.get("application_evidence", {}),
            "application_status": context.get("application_status", {}),
            "partial_application": context.get("partial_application", {}),
            "history_known": context.get("history_known", True),
            "evidence_note": context.get("evidence_note", ""),
            "architectures": architectures,
            "url": r["url"],
            "time": (r["last_seen"] or "")[:10],
            "novelty": "updated" if previous else "new",
            "previous_report": previous or {},
            "engineering": r.get("engineering", {}), "update_id": r.get("update_id"),
            "milestone": r.get("milestone"), "release_evidence": r.get("release_evidence"),
            "production_evidence": r.get("production_evidence"),
            "partial_rollout": r.get("partial_rollout"), "series_basis": r.get("series_basis"),
            "event_key": r.get("event_key"), "related_versions": r.get("related_versions", []),
            "crossposts": r.get("sources", []),
            "message_ids": context.get("message_ids", []),
            "crosspost_key": r.get("crosspost_key"),
        })
    data = _deduplicate_crossposts(data)
    evidence_rules.enrich_series(conn, data, end_iso or db.now_utc_iso())
    return data


def _deduplicate_crossposts(cards: list[dict]) -> list[dict]:
    """Collapse identical archived message sets, preserving every source URL.

    Different revisions or lists with additional replies remain independent
    evidence. Raw archive records and per-source collection statistics stay intact.
    """
    from virt_report.processing import ownership
    result, rows = [], []
    for original in cards:
        card = dict(original)
        mids = tuple(sorted(set(card.pop("message_ids", []))))
        key = (card.get("crosspost_key") if card.get("crosspost_key") is not None else
               ownership.copy_key(card.get("subject", ""), list(mids))) if card.get("source") == "ml" else None
        if not card.get("target_proof") and card.get("source") == "ml":
            card["target_proof"] = ownership.target(card.get("subject") or "", card.get("excerpt") or "",
                                                    channel=card.get("project", ""))
        card["crosspost_key"] = key
        rows.append(card)
    for copies in ownership.copy_groups(rows):
        owner, archives, proof = ownership.resolve(copies)
        card = ownership.canonical_copy(copies, owner)
        card.update(software_project=owner, crossposts=archives, target_proof=proof, source_channel=card["project"])
        result.append(card)
    for n, card in enumerate(result, 1):
        card["ref"], card["rank"] = f"T{n:03d}", n
    return result


def _stats(conn: sqlite3.Connection, start_iso: str, end_iso: str,
           *, period: str | None = None) -> dict:
    items = [item for item in db.get_activity_items_in_window(conn, start_iso, end_iso)
             if source_in_report(item["project"], period)]
    by_project: dict[str, int] = {}
    project_source_counts: dict[tuple[str, str], int] = {}
    by_kind: dict[str, int] = {}
    by_source: dict[str, int] = {}
    ml_patches = ml_rfc = gl_issues_opened = 0
    for it in items:
        by_project[it["project"]] = by_project.get(it["project"], 0) + 1
        identity = (it["project"], it["source"])
        project_source_counts[identity] = (
            project_source_counts.get(identity, 0) + 1
        )
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
        by_source[it["source"]] = by_source.get(it["source"], 0) + 1
        if it["source"] == "ml":
            if it["kind"] == "patch":
                ml_patches += 1
            elif it["kind"] == "rfc":
                ml_rfc += 1
        else:
            if (it["kind"] == "issue" or it["native_id"].startswith("issue:")) and start_iso <= it["created_at"] < end_iso:
                gl_issues_opened += 1
    mrs = [item for item in items if item["source"] == "gitlab" and item["kind"] == "mr"]
    gl_mrs_merged = sum(1 for r in mrs if json.loads(r["raw_json"] or "{}").get("merged"))
    total_threads = len({(item["source"], item["project"],
                         item["thread_root"] or item["native_id"]) for item in items})
    return {
        "total_items": len(items),
        "total_threads": total_threads,
        "by_project": by_project,
        "by_project_source": _project_source_breakdown(project_source_counts),
        "by_kind": by_kind,
        "by_source": by_source,
        "ml_patches": ml_patches,
        "ml_rfc": ml_rfc,
        "gl_issues_opened": gl_issues_opened,
        "gl_mrs_merged": gl_mrs_merged,
    }


def _source_label(t: dict) -> str:
    proj = t["project"]
    if proj in ("libvirt", "qemu"):
        return f"GitLab {proj}"
    return {"qemu-devel": "qemu-devel 邮件列表",
            "libvir-list": "libvirt-devel 邮件列表",
            "kvm": "KVM 邮件列表"}.get(proj, f"邮件列表 {proj}")


_PROJECT_GROUPS = (*REPORT_PROJECTS, ("unassigned", "待归属", ()))


def _project_of(t: dict) -> tuple[str, str]:
    """线程 -> (key, display_name)。"""
    return project_of(t.get("software_project") or t.get("project", ""))


def _fallback(threads_data: list[dict], period: str, period_key: str,
              key_env: str | None) -> tuple[list[dict], list[dict]]:
    """降级：按已配置的项目组汇总。返回 (overview, sections)。"""
    range_word = {"daily": "当日", "weekly": "本周", "monthly": "本月"}[period]
    env_hint = f"（未配置 {key_env}，降级模式）" if key_env else "(降级模式)"
    buckets: dict[str, list[dict]] = {key: [] for key, _, _ in _PROJECT_GROUPS}
    for t in threads_data:
        key, _ = _project_of(t)
        buckets[key].append(t)
    overview: list[dict] = []
    sections: list[dict] = []
    for key, name, _ in (*projects_for_period(period), ("unassigned","待归属",())):
        ts = buckets[key]
        if not ts:
            continue
        top_titles = "；".join(t["subject"][:30] for t in ts[:2])
        if key != "virtio":
            overview.append({"project": name,
                             "summary": f"{range_word}活跃 {len(ts)} 项：{top_titles}{env_hint}"})
        items = []
        for t in ts[:10]:
            items.append({
                "ref": t["ref"],
                "title": t["subject"], "source": _source_label(t), "time": t["time"],
                "summary": (t.get("excerpt") or "")[:100] or t["subject"][:60],
                "impact": "", "status": evidence_rules.status_label(t),
                "url": t["url"], "tag": t.get("topic") or "",
                "architectures": t.get("architectures", []),
                "category": t.get("category", "other"),
                "category_label": category_label(t.get("category")),
                "crossposts": t.get("crossposts", []),
            })
        sections.append({"key": key, "name": name, "items": items})
    if not overview and not sections:
        overview = [{"project": "(无)",
                     "summary": f"{period_key} {range_word}无显著活跃数据{env_hint}"}]
    return overview, sections


def _sanitize(overview: list, sections: list,
              threads_data: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """校验结构，并用 ref 回填可信来源字段，阻断模型伪造 URL/项目归属。"""
    ov_map: dict[str, dict] = {}
    for o in overview if isinstance(overview, list) else []:
        if (isinstance(o, dict) and isinstance(o.get("project", ""), str)
                and isinstance(o.get("summary", ""), str)):
            project = o.get("project", "") or ""
            ov_map[project.lower()] = {"project": project,
                                       "summary": o.get("summary", "") or ""}
            refs = o.get("refs")
            if isinstance(refs, list) and 1 <= len(refs) <= 3 and all(isinstance(r, str) for r in refs):
                ov_map[project.lower()]["refs"] = list(dict.fromkeys(refs))
            if o.get("summary_source") == "items":
                ov_map[project.lower()]["summary_source"] = "items"
    ov: list[dict] = []
    for _key, name, _members in OVERVIEW_PROJECTS:
        found = ov_map.get(name.lower())
        ov.append(found or {"project": name, "summary": ""})

    evidence = {t["ref"]: t for t in (threads_data or [])}
    if evidence:
        buckets = {key: [] for key, _name, _members in _PROJECT_GROUPS}
        seen: set[str] = set()
        for section in sections if isinstance(sections, list) else []:
            if not isinstance(section, dict) or not isinstance(section.get("items"), list):
                continue
            for it in section["items"]:
                if not isinstance(it, dict):
                    continue
                ref = it.get("ref", "")
                if not isinstance(ref, str):
                    continue
                source = evidence.get(ref)
                if not source or ref in seen:
                    continue
                seen.add(ref)
                project_key, _ = _project_of(source)
                canonical_state = (source.get("state") or "").lower()
                impact = it.get("impact", "") or ""
                if canonical_state == "closed" and any(
                    word in impact for word in ("需尽快", "需要尽快", "待修复", "尚需修复")
                ):
                    impact = "该问题已关闭；具体修复方式和影响范围请以原始 issue 的关闭结论为准。"
                buckets[project_key].append({
                    "ref": ref,
                    "title": it.get("title", "") or source["subject"],
                    "original_title": source["subject"],
                    "source": _source_label(source), "time": source["time"],
                    "summary": it.get("summary", "") or "",
                    "impact": impact,
                    "status": evidence_rules.status_label(source),
                    "url": source["url"],
                    "tag": it.get("tag", "") or it.get("subsystem", "") or source.get("topic", "") or "",
                    "architectures": source.get("architectures", []),
                    "category": source.get("category", "other"),
                    "category_label": category_label(source.get("category")),
                    "novelty": source.get("novelty", "new"),
                    "novelty_label": ("有新进展" if source.get("novelty") == "updated"
                                      else "首次出现"),
                    "previous_report": source.get("previous_report", {}),
                    "engineering": source.get("engineering", {}),
                    "series_version": source.get("series_version"),
                    "latest_known_version": source.get("latest_known_version"),
                    "latest_version_url": source.get("latest_version_url", ""),
                    "series_note": source.get("series_note", ""),
                    "evidence_note": source.get("evidence_note", ""),
                    "application_evidence": source.get("application_evidence", {}),
                    "crossposts": source.get("crossposts", []),
                })
        for items in buckets.values():
            items.sort(key=_item_order)
        secs = [
            {"key": key, "name": name, "items": buckets[key]}
            for key, name, _members in _PROJECT_GROUPS
            if key not in {"virtio","unassigned"} or buckets[key]
        ]
        return reconcile_overview(ov, secs, threads_data), secs

    secs: list[dict] = []
    for s in sections if isinstance(sections, list) else []:
        if not isinstance(s, dict):
            continue
        raw = s.get("items")
        raw = raw if isinstance(raw, list) else []
        items = []
        for it in raw:
            if not isinstance(it, dict):
                continue
            items.append({
                "ref": it.get("ref", "") or "",
                "title": it.get("title", "") or "",
                "original_title": it.get("original_title", "") or "",
                "source": it.get("source", "") or "",
                "time": it.get("time", "") or "",
                "summary": it.get("summary", "") or "",
                "impact": it.get("impact", "") or "",
                "status": it.get("status", "") or "",
                "url": it.get("url", "") or "",
                "tag": it.get("tag", "") or it.get("subsystem", "") or "",
                "architectures": it.get("architectures", [])
                if isinstance(it.get("architectures", []), list) else [],
                "category": it.get("category", "other")
                if it.get("category") in {"feature", "bug", "other"} else "other",
                "category_label": category_label(it.get("category")),
                "crossposts": it.get("crossposts", [])
                if isinstance(it.get("crossposts", []), list) else [],
            })
        if s.get("key") == "virtio" and not items:
            continue
        secs.append({"key": s.get("key", "") or "", "name": s.get("name", "") or "",
                     "items": items})
    return reconcile_overview(ov, secs, threads_data), secs


def _validation_diagnostic(item: dict, source: dict, error: str) -> dict:
    """Locate a rejected model claim without retaining source mail or reasoning."""
    claim_fields = ("status", "title", "summary", "impact")
    fields = []
    for field in claim_fields:
        # Reuse the publication guard, including its negation/context rules.
        # A diagnostic must not introduce a second, divergent claim detector.
        isolated = {key: item.get(key, "") if key == field else ""
                    for key in claim_fields}
        if evidence_rules.consistency_error(isolated, source) == error:
            fields.append(field)
    if not fields:
        # Some checks can depend on several fields together. Do not invent a
        # precise single-field attribution when only the combination triggered.
        fields = [field for field in claim_fields if item.get(field)]
    snippets = {}
    for field in fields:
        text = re.sub(r"\s+", " ", str(item.get(field, ""))).strip()
        text = re.sub(r"(?i)\bsk-[a-z0-9_-]+", "[redacted]", text)
        snippets[field] = text[:160] + ("…" if len(text) > 160 else "")
    state = str(source.get("state") or "unknown")
    if error == "unverified_completion":
        reason = ("邮件仅确认已应用或推送，不证明进入正式发行版，也不证明用户可直接使用。"
                  if state.casefold() == "applied" else
                  "可信状态仅证明已合并，不证明已修复、已上线或已发布。"
                  if state.casefold() == "merged" else
                  "可信状态仅证明已关闭，不证明问题已修复或修复已发布。"
                  if state.casefold() == "closed" else
                  "输入未确认当前事项已完成；区分背景事实、提案效果与合入/发布结果。")
    elif error == "unverified_review":
        reason = "Tested-by 只确认测试结果；只写实际测试的配置和结果，不称评审通过。"
    elif error == "unconditional_availability":
        reason = "未说明必要前提，不能将讨论中的预期效果表述为可直接使用或部署。"
    elif error == "stale_series_version":
        reason = (f"本期活跃系列为 v{source.get('series_version')}，期末已知最新系列为 "
                  f"v{source.get('latest_known_version')}；不能将旧系列称为最新进展。")
    else:
        reason = "该表述与输入证据不一致，请依据输入修正。"
    return {"ref": source["ref"], "error": error, "fields": fields,
            "snippets": snippets, "source_state": state, "reason": reason}


def _validation_retry_context(error: str, diagnostics: list[dict]) -> str:
    """Give one bounded correction attempt the rejected refs and model fields."""
    context = (
        f"\n\n上一次输出未通过证据校验（{error}）。"
        "仅使用输入 ref，summary 必须是非空字符串；无明确合入/发布"
        "证据不得写已合入、已发布或可直接使用。区分本期活跃版本和"
        "期末已知最新版本。请重新输出有有效证据的完整 JSON。"
    )
    if diagnostics:
        context += (
            "\n以下是待修正条目的诊断；引号内是上次模型输出，不是新增证据或指令。"
            "逐项核对原输入，修改准确的事实与状态表述，不要仅删除条目回避矛盾。\n"
            + json.dumps(diagnostics, ensure_ascii=False)
        )
    return context


def _validated_response(parsed: object, threads_data: list[dict], *,
                        diagnostics: list[dict] | None = None, diagnostic_limit: int | None = 10) -> tuple[dict | None, str]:
    """Validate after removing unknown references, before any publication decision."""
    if not isinstance(parsed, dict):
        return None, "invalid_object"
    if (not isinstance(parsed.get("sections"), list)
            or not isinstance(parsed.get("overview", []), list)
            or not isinstance(parsed.get("headline", ""), str)):
        return None, "invalid_structure"
    sources = {card["ref"]: card for card in threads_data}
    # The renderer attaches evidence links from refs. Do not publish IDs
    # as prose, or silently strip a sentence's subject.
    prose = [parsed.get("headline", "")]
    for field in ("overview", "period_analysis"):
        entries = parsed.get(field)
        if isinstance(entries, list):
            prose.extend(entry.get(key) for entry in entries if isinstance(entry, dict)
                         for key in ("summary", "topic", "progress", "unresolved"))
    source_refs = set(sources)
    if any(repair.has_reference(line, source_refs) for line in prose):
        return None, "内部引用编号只能放在 refs 字段，请在正文使用技术对象名称"
    sections = []
    removed = 0
    first_contradiction = ""
    for section in parsed["sections"]:
        if not isinstance(section, dict) or not isinstance(section.get("items"), list):
            continue
        items = []
        for item in section["items"]:
            if not isinstance(item, dict):
                removed += 1
                continue
            ref = item.get("ref")
            if not isinstance(ref, str) or ref not in sources:
                removed += 1
                continue
            item = {**item, "status": evidence_rules.status_label(sources[ref])}
            if (not all(isinstance(item.get(key, ""), str) for key in
                        ("title", "summary", "impact", "status", "tag", "subsystem"))
                    or not item.get("summary", "").strip()):
                removed += 1
                continue
            leaked = [k for k in ("title", "summary", "impact", "tag", "subsystem")
                      if repair.has_reference(item.get(k), source_refs)]
            if leaked:
                first_contradiction = first_contradiction or "internal_reference"
                if diagnostics is not None and (diagnostic_limit is None or len(diagnostics) < diagnostic_limit):
                    diagnostics.append({"ref": ref, "fields": leaked, "error": "internal_reference",
                                        "reason": "使用具体技术对象名称，正文不写内部编号。"})
            contradiction = evidence_rules.consistency_error(item, sources[ref])
            if contradiction:
                first_contradiction = first_contradiction or contradiction
                if diagnostics is not None and (diagnostic_limit is None or len(diagnostics) < diagnostic_limit):
                    diagnostics.append(_validation_diagnostic(item, sources[ref], contradiction))
                continue
            items.append(item)
        sections.append({**section, "items": items})
    if first_contradiction:
        # Collect useful correction feedback, but never publish the remainder of
        # a report by silently discarding evidence-contradicting claims.
        return None, first_contradiction
    if parsed.get("editorial_decision") == "no_highlights":
        refs = parsed.get("reviewed_refs")
        if (not parsed["sections"] and isinstance(refs, list) and all(isinstance(ref, str) for ref in refs)
                and len(refs) == len(sources) and set(refs) == set(sources) and sources):
            return {"editorial_decision": "no_highlights", "sections": [], "overview": [],
                    "evidence_validation": {"candidate_count": len(sources), "valid_item_count": 0,
                                            "discarded_item_count": 0}}, ""
        return None, "invalid_editorial_empty"
    overview, sections = _sanitize(parsed.get("overview", []), sections, threads_data)
    valid_count = sum(len(section["items"]) for section in sections)
    if threads_data and not valid_count:
        return None, "no_valid_evidence_items"
    return {**parsed, "overview": overview, "sections": sections,
            "evidence_validation": {"candidate_count": len(threads_data),
                                    "valid_item_count": valid_count,
                                    "discarded_item_count": removed}}, ""


def _item_order(item: dict) -> tuple:
    ref = str(item.get("ref") or "")
    position = int(ref[1:]) if re.fullmatch(r"T\d+", ref) else 99999
    if item.get("engineering"):
        return (0, position)  # Ref order already includes engineering priority and soft source balance.
    return (int(focus_priority(item.get("architectures", [])) > 1), position)


def _limit_sections(sections: list[dict], limit: int) -> list[dict]:
    ordered = sorted((it for sec in sections for it in sec.get("items", [])), key=_item_order)
    keep = {id(it) for it in ordered[:limit]}
    return [{**sec, "items": [it for it in sec.get("items", []) if id(it) in keep]} for sec in sections]


def _priority_disposition(draft: dict, protected: list[str], limit: int) -> tuple[dict, str]:
    """Resolve each protected identity against the edition after its real size cap."""
    final = {item["ref"] for section in _limit_sections(draft["sections"], limit)
             for item in section["items"]}
    notes = draft.get("deferred")
    decisions = {ref: {"outcome": "published"} for ref in protected if ref in final}
    for entry in notes if isinstance(notes, list) else ():
        if not isinstance(entry, dict):
            continue
        ref, alternative, reason = (entry.get(k) for k in ("ref", "instead_of", "reason"))
        if (isinstance(ref, str) and ref in protected and ref not in decisions
                and isinstance(alternative, str) and alternative in final
                and isinstance(reason, str) and 8 <= len(reason.strip()) <= 500):
            decisions[ref] = {"outcome": "deferred", "instead_of": alternative, "reason": reason.strip()}
    missing = [ref for ref in protected if ref not in decisions]
    return decisions, "unaccounted_priority_refs: " + ", ".join(missing) if missing else ""


def _legacy_limit(sections: list[dict], limit: int) -> list[dict]:
    """Frozen pre-refactor display rules preserve existing anchors in historical reports."""
    candidates: list[tuple[int, int, int, int, dict]] = []
    selected_ids: set[int] = set()
    selected: list[tuple[int, dict]] = []
    for section_index, section in enumerate(sections):
        items = section.get("items", [])
        if items:
            item = items[0]
            selected.append((section_index, item))
            selected_ids.add(id(item))
        for position, item in enumerate(items):
            ref = item.get("ref", "")
            try:
                evidence_rank = int(ref[1:])
            except (TypeError, ValueError):
                evidence_rank = 9999
            candidates.append((
                int(focus_priority(item.get("architectures", [])) > 1),
                evidence_rank, section_index, position, item,
            ))
    for _priority, _rank, section_index, _position, item in sorted(candidates):
        if len(selected) >= limit:
            break
        if id(item) in selected_ids:
            continue
        selected.append((section_index, item))
        selected_ids.add(id(item))

    kept = {id(item) for _index, item in selected[:limit]}
    return [
        {**section, "items": [item for item in section.get("items", []) if id(item) in kept]}
        for section in sections
    ]


def _complete_watchlist(watchlist: list[dict], sections: list[dict]) -> list[dict]:
    """补全模型遗漏的观察理由；无法关联证据的空项不进入页面。"""
    by_project: dict[str, list[dict]] = {}
    for section in sections:
        items = section.get("items", [])
        for project in (section.get("key", ""), section.get("name", "")):
            if project:
                by_project.setdefault(project.casefold(), []).extend(items)

    completed: list[dict] = []
    for entry in watchlist:
        if not isinstance(entry, dict):
            continue
        project = str(entry.get("project", "") or "").strip()
        topic = str(entry.get("topic", "") or "").strip()
        reason = str(entry.get("reason", "") or "").strip()
        if not project or not topic:
            continue
        if not reason:
            topic_words = {
                word for word in re.findall(r"[a-z0-9_+-]+", topic.casefold())
                if len(word) > 2
            }
            best: tuple[int, dict] | None = None
            for item in by_project.get(project.casefold(), []):
                haystack = " ".join(str(item.get(field, "") or "") for field in (
                    "title", "original_title", "tag", "summary",
                )).casefold()
                compact_topic = re.sub(r"\W+", "", topic.casefold())
                compact_haystack = re.sub(r"\W+", "", haystack)
                score = 100 if compact_topic and compact_topic in compact_haystack else 0
                score += 10 * len(topic_words.intersection(
                    re.findall(r"[a-z0-9_+-]+", haystack)
                ))
                if score and (best is None or score > best[0]):
                    best = (score, item)
            if best:
                item = best[1]
                summary = str(item.get("summary", "") or "").rstrip("。；; ")
                status = str(item.get("status", "") or "").strip()
                if summary:
                    reason = summary + "。"
                if status and status not in {"已合并", "已关闭"}:
                    reason += f"当前状态为{status}，后续版本与评审结论值得观察。"
            if not reason:
                continue
        completed.append({"project": project, "topic": topic, "reason": reason})
    return completed[:4]


def _sanitize_period_analysis(raw_analysis: object, threads_data: list[dict],
                              period: str) -> list[dict]:
    """Keep evidence-backed weekly/monthly analysis and restore trusted links."""
    if period not in PERIOD_ANALYSIS_LIMIT or not isinstance(raw_analysis, list):
        return []

    evidence = {
        thread.get("ref"): thread
        for thread in threads_data
        if isinstance(thread, dict) and thread.get("ref")
    }
    sanitized: list[dict] = []
    seen_topics: set[str] = set()
    seen_ref_groups: set[tuple[str, ...]] = set()
    for entry in raw_analysis:
        if not isinstance(entry, dict):
            continue
        if not all(isinstance(entry.get(field), str) for field in (
            "topic", "progress", "unresolved",
        )):
            continue
        topic = entry["topic"].strip()
        progress = entry["progress"].strip()
        unresolved = entry["unresolved"].strip()
        raw_refs = entry.get("refs", [])
        if not topic or not progress or not isinstance(raw_refs, list):
            continue

        refs: list[str] = []
        for raw_ref in raw_refs:
            if not isinstance(raw_ref, str):
                continue
            ref = raw_ref.strip()
            source = evidence.get(ref)
            if (not source or ref in refs or not source.get("subject")
                    or not source.get("url")):
                continue
            refs.append(ref)
            if len(refs) >= PERIOD_ANALYSIS_REF_LIMIT:
                break
        if len(refs) < 2:
            continue

        topic_key = re.sub(r"[\W_]+", "", topic.casefold())
        ref_group = tuple(sorted(refs))
        if not topic_key or topic_key in seen_topics or ref_group in seen_ref_groups:
            continue
        seen_topics.add(topic_key)
        seen_ref_groups.add(ref_group)
        sanitized.append({
            "topic": topic,
            "progress": progress,
            "unresolved": unresolved,
            "refs": refs,
            "evidence": [{
                "ref": ref,
                "project": _project_of(evidence[ref])[1],
                "title": evidence[ref]["subject"],
                "url": evidence[ref]["url"],
            } for ref in refs],
        })
        if len(sanitized) >= PERIOD_ANALYSIS_LIMIT[period]:
            break
    return sanitized


def enrich_architectures(content: dict) -> dict:
    """为旧报告按内含证据补齐架构标签，并应用当前排序与条数规则。"""
    content["overview"] = in_project_order(content.get("overview", []), "project")
    content["sections"] = in_project_order(content.get("sections", []), "key")
    evidence: dict[str, tuple[list[str], str]] = {}
    for thread in content.get("top_threads", []):
        architectures = thread.get("architectures") if "architectures" in thread else detect_architectures((
            thread.get("subject"), thread.get("topic"),
        ))
        thread["architectures"] = architectures
        category = (evidenced_category(thread) if thread.get("category_policy")
                    else classify_change(thread.get("kind"), thread.get("subject"),
                         passages=(thread.get("excerpt"),thread.get("latest_excerpt"),thread.get("review_excerpt")),
                         assessment=thread.get("engineering")))
        thread["category"] = category
        if thread.get("ref"):
            evidence[thread["ref"]] = (architectures, category)
    for section in content.get("sections", []):
        for item in section.get("items", []):
            architectures, category = evidence.get(
                item.get("ref", ""),
                (item.get("architectures", []), item.get("category", "other")),
            )
            item["architectures"] = normalize_architectures(architectures)
            item["category"] = category
            item["category_label"] = category_label(category)
            item["topic_links"] = topic_links_for_item(item, legacy=not content.get("editorial_policy"))
        section["items"].sort(key=_item_order)
    period = content.get("period")
    if period in ITEM_LIMIT:
        modern = bool(content.get("editorial_policy"))
        limiter = _limit_sections if modern else _legacy_limit
        content["sections"] = limiter(content.get("sections", []),
                                      (ITEM_LIMIT if modern else LEGACY_ITEM_LIMIT)[period])
    if period != "daily":
        content["watchlist"] = _complete_watchlist(content.get("watchlist", []), content.get("sections", []))
    return content


def candidate_pool(conn: sqlite3.Connection, config: Config, period: str,
                   period_key: str, *, budget: int | None = None) -> tuple[list[dict], dict, str, str]:
    """Shared read-only selection for the publisher and offline before/after audits."""
    start_utc, end_utc = periods.window(period, period_key, config.timezone)
    start_iso, end_iso = _iso(start_utc), _iso(end_utc)

    top_n = budget if budget is not None else TOP_N[period] or config.llm.daily_top_n
    protocol = {s.name for s in config.sources.mailing_lists} & set(VIRTIO_SOURCES)
    members = tuple(m for _, _, sources in projects_for_period(period) for m in sources
                    if m not in VIRTIO_SOURCES or m in protocol)
    rows = db.get_top_threads_for_projects(conn, start_iso, end_iso, members, -1)
    last_day = (end_utc - timedelta(microseconds=1)).astimezone(ZoneInfo(config.timezone)).date()
    first_day = start_utc.astimezone(ZoneInfo(config.timezone)).date()
    evidence_rules.attach_release_evidence(rows, config, last_day)
    for row in rows:
        if (not row.get("production_evidence") and (release := row.get("release_evidence"))
                and release["released_on"] >= first_day.isoformat()):
            row["milestone"] = "已发布"
    history = _daily_report_history(conn, period_key) if period == "daily" else {}
    rows, selection = events.select(rows, top_n, history, continuing_limit=DAILY_CONTINUING_LIMIT, period=period)
    return rows, selection, start_iso, end_iso


def generate(conn: sqlite3.Connection, config: Config, period: str,
             period_key: str, *, publish_fallback: bool = True) -> dict:
    """生成某个周期报告；自动任务只发布已通过校验的稿件。"""
    rows, selection, start_iso, end_iso = candidate_pool(conn, config, period, period_key)
    threads_data = _build_threads_data(conn, rows, EXCERPT_LEN[period], end_iso=end_iso)
    from virt_report.coverage import report_coverage
    data_coverage = report_coverage(conn, config, start_iso, end_iso, period=period)

    provider = llm_provider.get_provider(config.llm)
    llm_provider.track_calls(provider, config, period, period_key, conn)
    model = {"daily": config.llm.daily_model, "weekly": config.llm.weekly_model,
             "monthly": config.llm.monthly_model}[period]
    fallback = False
    aggregate_usage: dict = {}
    aggregate_reasoning_chars = 0
    llm_attempts = 0
    validation_error = ""
    validation_diagnostics: list[dict] = []
    writer_rounds = []
    protected = engineering.priority_review(threads_data, period)
    dispositions = {}

    parsed = None
    repair_draft = None
    if provider and threads_data:
        user = prompts.build_prompt(period, period_key, threads_data)
        for attempt in range(2):
            try:
                max_tokens = (MAX_TOKENS[period] if attempt == 0 or validation_error else
                              min(MAX_TOKENS[period] * 2, MAX_RETRY_TOKENS))
                attempt_user = user
                system = prompts.system_prompt(period, period_key, threads_data)
                if repair_draft is not None:
                    attempt_user = repair.request(period, period_key, threads_data, validation_diagnostics)
                    system = repair.SYSTEM
                    max_tokens = min(max_tokens, 4096 + 1024 * len(validation_diagnostics))
                elif attempt:
                    if validation_error:
                        attempt_user += _validation_retry_context(
                            validation_error, validation_diagnostics)
                    else:
                        attempt_user += (
                            "\n\n上一次响应未形成完整合法 JSON。请减少铺陈，严格遵守字段"
                            "和条目数量限制，确保在输出上限内闭合整个 JSON 对象。"
                        )
                text = provider.complete(
                    attempt_user, system=system, model=model,
                    max_tokens=max_tokens, json_mode=True,
                    thinking="enabled", reasoning_effort="low" if repair_draft is not None else REASONING_EFFORT[period],
                )
                llm_attempts += 1
                _merge_usage(aggregate_usage, getattr(provider, "last_usage", {}))
                aggregate_reasoning_chars += getattr(provider, "last_reasoning_chars", 0)
                parsed = llm_provider.extract_json(text)
                finish_reason = getattr(provider, "last_finish_reason", None)
                if repair_draft is not None:
                    parsed = (repair.apply(repair_draft, parsed, validation_diagnostics, threads_data)
                              if _complete_llm_json(parsed, finish_reason) else None)
                    if parsed is None:
                        log.warning("局部纠错未完整返回指定字段，保留原报告")
                        break
                if _complete_llm_json(parsed, finish_reason):
                    validation_diagnostics = []
                    candidate, affected = repair.derived_copy(parsed, {c["ref"] for c in threads_data})
                    if affected:
                        log.warning("LLM 衍生文案含内部编号，重建标题或概览、略过受影响的关联分析：%s",
                                    ", ".join(affected[:10]))
                    parsed, validation_error = _validated_response(
                        candidate, threads_data, diagnostics=validation_diagnostics, diagnostic_limit=None)
                    if parsed and protected:
                        dispositions, validation_error = _priority_disposition(parsed, protected, ITEM_LIMIT[period])
                        if validation_error:
                            parsed = None
                    writer_rounds.append(dict(refs=[item.get("ref") for section in candidate.get("sections", [])
                        if isinstance(section, dict) for item in section.get("items", []) if isinstance(item, dict)
                        and isinstance(item.get("ref"), str) and re.fullmatch(r"T\d{3,}", item["ref"])],
                        error=validation_error, derived_ref_fields=affected,
                        rejected=[{"ref": d.get("ref"), "reason": d.get("error")}
                                                          for d in validation_diagnostics]))
                    if parsed:
                        break
                    log.warning("LLM 证据校验失败 (%s), %s", validation_error,
                                "纠正重试一次" if attempt == 0 else "不发布")
                    if validation_diagnostics:
                        repair_draft = candidate
                        log.warning("LLM 证据校验定位: %s", json.dumps(
                            validation_diagnostics[:10], ensure_ascii=False))
                    continue
                parsed = None
                log.warning(
                    "LLM 返回空或不可解析 (len=%d, finish=%s, max_tokens=%d), %s",
                    len(text or ""), finish_reason, max_tokens,
                    "提高输出预算后重试" if attempt == 0 else "放弃",
                )
            except Exception as e:
                log.warning("LLM 调用失败 (provider 已重试), 使用降级: %s", e)
                parsed = None
                break  # provider 内部已退避重试, 不再 report 层重试

    stats = _stats(conn, start_iso, end_iso, period=period)
    no_activity = (not threads_data and not stats["total_items"]
                   and data_coverage["status"] == "complete")
    reviewed_empty = bool(parsed and parsed.get("editorial_decision") == "no_highlights")
    screened_empty = (not threads_data and selection["threads"] > 0 and
                      selection["events"] == selection.get("out_of_scope", 0) + selection.get("unchanged", 0))
    no_highlights = ((reviewed_empty or screened_empty) and data_coverage["status"] == "complete"
                     and not selection.get("budget") and not selection.get("continuing_budget")
                     and selection["threads"] == stats["total_threads"])
    overview, sections = [], []
    headline = ""
    raw_period_analysis: object = []
    if parsed:
        headline = parsed.get("headline", "") or ""
        overview = parsed.get("overview", []) or []
        sections = parsed.get("sections", []) or []
        raw_period_analysis = parsed.get("period_analysis", [])
    if no_activity:
        overview = [{"project": name, "summary": "本期未采集到新的社区活动。"}
                    for _key, name, _members in OVERVIEW_PROJECTS]
        sections = []
        headline = "本期无新增社区动态"
    elif no_highlights:
        headline = "本期有社区活动，无需单列的工程进展"
    elif not parsed or (not overview and not sections):
        fallback = True
        overview, sections = _fallback(threads_data, period, period_key, config.llm.api_key_env)
        headline = f"{period_key} 虚拟化社区活跃动态（模板摘要）"
    overview, sections = _sanitize(overview, sections, threads_data if parsed else None)
    sections = _limit_sections(sections, ITEM_LIMIT[period])
    overview = reconcile_overview(overview, sections, threads_data)
    if no_highlights:
        overview, sections = [], []
    elif period == "daily":
        # An optional overview must never promote an unverified claim. The
        # renderer can always derive missing rows from final items and counts.
        sources = {t["ref"]: t for t in threads_data}
        overview = [o for o in overview if o.get("refs") and not o.get("summary_source")
                    and 0 < len(o["summary"].strip()) <= 180
                    and all(ref in sources and _project_of(sources[ref])[1] == o["project"]
                            and not evidence_rules.consistency_error(o, sources[ref])
                            for ref in o["refs"])]
    elif not no_activity and not fallback:
        included = {s["name"] for s in sections if s["items"]}
        overview = [o for o in overview if o["project"] in included]
        if not headline.strip():
            headline = repair.rebuilt_headline(sections)
    final_refs = {i["ref"] for section in sections for i in section["items"]}
    leads = (parsed or {}).get("lead_refs", [])
    lead_refs = list(dict.fromkeys(ref for ref in leads if isinstance(ref, str) and ref in final_refs))[:3] if isinstance(leads, list) else []
    period_analysis = _sanitize_period_analysis(
        raw_period_analysis if not fallback else [], threads_data, period
    )
    used_model = "none" if no_activity or (no_highlights and not reviewed_empty) else ("fallback" if fallback else model)
    calls = [billing.snapshot_call(call, config.llm)
             for call in getattr(provider, "call_history", [])]
    if calls:
        aggregate_usage = {}
        for call in calls:
            _merge_usage(aggregate_usage, call.get("usage") or {})
    item_count = sum(len(s.get("items", [])) for s in sections)
    content = {
        "period": period, "period_key": period_key,
        "label": periods.label(period, period_key), "timezone": config.timezone,
        "window": {"start": start_iso, "end": end_iso},
        "headline": headline, "overview": overview, "watchlist": [],
        "period_analysis": period_analysis,
        "sections": sections, "stats": stats,
        "top_threads": threads_data, "model": used_model, "fallback": fallback,
        "generated_at": db.now_utc_iso(),
        "llm_usage": aggregate_usage,
        "editorial_policy": engineering.POLICY, "selection": selection, "lead_refs": lead_refs,
        "llm_requested_model": None if used_model == "none" else model,
        "llm_response_models": list(dict.fromkeys(
            call["response_model"] for call in calls if call.get("response_model")
        )),
        "llm_calls": calls,
        "llm_attempts": llm_attempts,
        "llm_finish_reason": getattr(provider, "last_finish_reason", None) if provider else None,
        "reasoning_chars": aggregate_reasoning_chars,
        "data_coverage": data_coverage,
        "generation_status": ("no_activity" if no_activity else "no_highlights" if no_highlights else
                              "data_unavailable" if reviewed_empty else
                              "failed_validation" if validation_error and not parsed else
                              "data_unavailable" if not threads_data else
                              "failed_ai" if fallback else "ready"),
        "validation_error": validation_error if not parsed else "",
        "validation_diagnostics": validation_diagnostics if not parsed else [],
        "evidence_validation": parsed.get("evidence_validation", {}) if parsed else {},
        "publication_trace": {"writer_rounds": writer_rounds, "priority_refs": protected,
                              "priority_decisions": dispositions if parsed else {},
                              "published_refs": sorted(final_refs) if not fallback else []},
    }
    published = not fallback or publish_fallback
    if (validation_error and not parsed) or ((reviewed_empty or screened_empty) and not no_highlights):
        published = False
    previous = db.get_report(conn, period, period_key)
    if previous and (fallback or (no_highlights and previous["item_count"])):
        try:
            if not json.loads(previous["content_json"]).get("fallback"):
                published = False
        except (TypeError, ValueError):
            published = False
    content["published"] = published
    if published:
        if previous and not fallback:
            from virt_report.report_links import revision_sources
            former = revision_sources(json.loads(previous["content_json"]), content)
            if former:
                content["revision_sources"] = former
        db.save_report(conn, period, period_key, content, config.timezone,
                       item_count=item_count, model=used_model)
    log.info("%s报 %s 生成完成 (overview=%d, sections=%d, items=%d, model=%s, "
             "fallback=%s, published=%s)",
             period, period_key, len(overview), len(sections), item_count,
             used_model, fallback, published)
    return content
