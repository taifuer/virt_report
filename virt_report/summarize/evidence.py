"""Conservative series metadata derived from source mail, not model guesses."""
from __future__ import annotations

import re
import sqlite3
from datetime import date
from email.utils import parseaddr

from virt_report.config import Config
from virt_report import db
from virt_report.processing import ownership, events
from virt_report.processing.architecture import evidence_architectures
from virt_report.processing.revisions import target_scope
from virt_report.processing.events import series_identity, series_key
from virt_report.processing.mail_proof import APPLICATION_REPLY as _APPLICATION_REPLY, mail_application_evidence
from virt_report.report_projects import project_of

__all__ = ["attach_release_evidence", "consistency_error", "enrich_series", "mail_application_evidence", "status_label"]


def enrich_series(conn: sqlite3.Connection, evidence: list[dict], end: str) -> None:
    """Attach latest *known by period end* versions without importing future mail."""
    identities = {}
    for card in evidence:
        subject = re.sub(r"^(?:Re:\s*)+", "", card.get("subject", ""), flags=re.I)
        identity = series_identity(subject)
        if identity and card.get("source") == "ml":
            identities.setdefault((card["project"], identity[0]), []).append(card)
            card["series_version"] = identity[1]
            card["latest_known_version"] = identity[1]
            card["latest_version_url"] = card.get("url", "")
    if not identities:
        return
    projects = sorted({project for project, _ in identities})
    placeholders = ",".join("?" for _ in projects)
    candidates = conn.execute(
        "SELECT id,native_id,thread_root,project,subject,author,url,created_at FROM items "
        f"WHERE source='ml' AND project IN ({placeholders}) "
        "AND created_at<? AND (subject LIKE '[PATCH%' OR subject LIKE '[RFC%') "
        "ORDER BY created_at,url", (*projects, end),
    )
    for row in candidates:
        identity = series_identity(row["subject"] or "")
        if not identity:
            continue
        for card in identities.get((row["project"], identity[0]), []):
            if identity[1] <= card["latest_known_version"]:
                continue
            archive = row["thread_root"] or row["native_id"]
            group = db.get_thread_items_as_of(conn, dict(source="ml", project=row["project"],
                thread_key=f"ml:{row['project']}:{archive}", revision_root=row["native_id"]), end)
            if not group:
                continue
            target = ownership.submission(group[0], group)
            project = target.get("project") or project_of(row["project"])[0]
            candidate = series_key(project, row["subject"], row["author"])
            if card.get("event_key") and (not candidate or candidate[0] != card["event_key"]):
                continue
            if not events.compatible_targets([card, dict(target_proof=target,
                    architectures=evidence_architectures([row["subject"]], [group[0].get("body_excerpt") or ""]))]):
                continue
            original_author = parseaddr(card.get("author", ""))[1].casefold()
            candidate_author = parseaddr(row["author"] or "")[1].casefold()
            if original_author and candidate_author and original_author != candidate_author:
                continue
            if identity[1] > card["latest_known_version"]:
                card["latest_known_version"] = identity[1]
                card["latest_version_url"] = row["url"] or ""
    for cards in identities.values():
        for card in cards:
            active, latest = card["series_version"], card["latest_known_version"]
            if latest > active:
                card["series_note"] = (
                    f"本期评审涉及 v{active}；截至本期末，已知最新系列为 v{latest}。"
                )


_ANNOUNCEMENT = re.compile(r"^(?:re:\s*)*(?:\[(?:announce(?:ment)?|release)\]\s*)?"
                           r"(qemu|libvirt|linux)\s+(?:version\s+)?v?(\d+\.\d+(?:\.\d+)?)\s+"
                           r"(?:(?:is |has been )?released|is (?:now )?available|is out)[.!]?$", re.I)


def attach_release_evidence(cards: list[dict], config: Config, as_of: date) -> None:
    """Only a matching release announcement can inherit the dated official version record."""
    matches = [(card, m) for card in cards if card.get("source") == "ml"
               and (m := _ANNOUNCEMENT.fullmatch(card.get("subject", "").strip()))]
    if not matches:
        return
    from virt_report import versions
    releases = {(r["project"], r["version"]): r for r in versions.load_content(config, today=as_of)["releases"]
                if r["released_on"] <= as_of.isoformat()}
    for card, m in matches:
        project = "kvm" if m[1].lower() == "linux" else m[1].lower()
        release = releases.get((project, m[2]))
        if release and project_of(card["project"])[0] == project:
            card["release_evidence"] = {k: release[k] for k in ("version", "released_on", "source_url")}


def _applied(source: dict) -> bool:
    proof = source.get("application_evidence") or {}
    return ((source.get("application_status") or {}).get("scope", target_scope(source.get("subject"))) == "series"
            and source.get("state") == "applied" and source.get("source") == "ml"
            and isinstance(proof, dict) and bool(proof.get("at") and proof.get("url"))
            and bool(_APPLICATION_REPLY.fullmatch(proof.get("statement") or "")))


def verified_rollout(source: dict) -> bool:
    proof = source.get("production_evidence") or {}
    return (proof.get("target_scope", target_scope(source.get("subject"))) == "series"
            and all(proof.get(k) for k in ("scope", "author", "url", "at", "day", "statement")))


def status_label(source: dict) -> str:
    """Derive the public status from evidence known at period end, never from model prose."""
    if verified_rollout(source):
        return "生产部署"
    if source.get("release_evidence"):
        return "已发布"
    scoped = (source.get("application_status") or {}).get("scope")
    if scoped in {"partial", "local", "reverted", "partial-reverted"}:
        return {"partial": "部分已应用", "local": "本地测试树", "reverted": "已撤销", "partial-reverted": "子补丁已撤销"}[scoped]
    if _applied(source):
        return "已应用"
    if source.get("partial_application"):
        return "部分已应用"
    if source.get("source") != "ml" and source.get("history_known", True):
        label = {"open": "开放", "opened": "开放", "closed": "已关闭", "merged": "已合并",
                 "reopened": "重新开放"}.get((source.get("state") or "").lower())
        if label:
            return label
    if source.get("source") == "ml":
        if re.search(r"\[[^\]]*\bPULL\b", source.get("subject", ""), re.I):
            return "已发出 PULL 请求"
        if source.get("kind") == "rfc" or re.match(r"^\[[^\]]*\bRFC\b", source.get("subject", ""), re.I):
            return "征求意见"
        if source.get("kind") == "patch":
            return "评审中" if source.get("review_excerpt") else "补丁已提交"
        return "讨论中"
    return "状态未记录"


def consistency_error(item: dict, source: dict) -> str | None:
    """Catch narrow, evidence-checkable contradictions; not a semantic fact checker."""
    state = source.get("state", "").casefold()
    text = "。".join(item[key] for key in ("title", "summary", "impact") if item.get(key))
    claimed_status = item.get("status", "") or ""
    issue = (source.get("engineering") or {}).get("failure_record") or {}
    if issue.get("status") == "addressed" and re.search(
            r"(?:该故障|该问题|死锁|损坏|崩溃|挂起|迁移失败)(?:仍然?|依然|尚未|仍未)(?:存在|持续|发生|解决|修复|复现)", text):
        return "addressed_review_presented_as_open"

    def claims(pattern: str) -> bool:
        for match in re.finditer(pattern, text):
            prefix = text[max(0, match.start() - 14):match.start()]
            if not re.search(r"(?:未|不|没有|是否|若|如果)[^。；，,]{0,8}$", prefix):
                return True
        return False

    def current_claim(action: str) -> bool:
        # Do not equate background phrases ("影响已发布版本") or a patch
        # revision announcement ("作者已发布 v15") with this item's completion.
        pattern = (
            r"(?:^|[。！？；;\n])\s*"
            r"(?:(?:该|本|此)(?:补丁|特性|系列|变更|修复|问题|功能))?"
            rf"(?:已经|已)(?:正式)?(?:{action})(?!的|代码|版本|\s*[vV]\d)"
        )
        return any(re.search(pattern, item.get(field, "") or "")
                   for field in ("title", "summary", "impact"))

    # Tested-by records a test of the patch, not a positive code review.
    if (source.get("source") == "ml" and
            claims(r"(?:通过(?:了)?(?:代码)?评审|评审(?:已)?通过|获(?:得)?\s*Reviewed-by)") and
            not re.search(r"(?im)^\s*Reviewed-by:", source.get("review_excerpt") or "")):
        return "unverified_review"
    merged = state == "merged" and source.get("source") != "ml" and source.get("history_known", True)
    # Embedded subjects in real headlines ("TDX ... 系列已应用") are claims too.
    # Exclude applications (应用程序), conditional clauses and historical versions.
    applied = _applied(source)
    if source.get("partial_application"):
        text = re.sub(r"(?:仅|只有)?(?:修复补丁|其中的修复|修复部分|补丁\s*1|首个补丁)(?:已经|已)应用", "单项应用", text)
    if (not merged and (claimed_status in {"已合并", "已合入"} or current_claim("合入|合并")
                        or claims(r"(?:系列|补丁|此项修复|该变更)(?:已经|已)(?:合并|合入)(?!的)"))):
        return "unverified_completion"
    if (not applied and not merged and (claimed_status == "已应用" or current_claim("应用(?!程序|层)")
            or claims(r"(?:已经?|补丁|系列|修复集|改动)被?(?:进入|进了?|纳入|并入|推送到|收进)\s*"
                      r"[a-zA-Z0-9./_ -]{0,48}(?:分支|维护树|主线|(?:fixes|next)\b)")
            or claims(r"(?:已经|已)应用(?!的|程序|层|于此前)|(?:系列|补丁|修复集|v\d+)\s*应用(?:到|至|[，。；]|$)"))):
        return "unverified_completion"
    if not verified_rollout(source) and (claimed_status == "生产部署" or claims(r"(?:已|已经)(?:在生产(?:环境|集群)部署|投入生产)")):
        return "unverified_completion"
    actual_scope = (source.get("application_status") or {}).get("scope")
    for label, scope in (("已撤销", "reverted"), ("本地测试树", "local"), ("部分已应用", "partial")):
        if claimed_status == label and actual_scope != scope and not (scope == "partial" and source.get("partial_application")):
            return "unverified_scope"
    original = " ".join(str(source.get(k) or "") for k in ("subject", "excerpt", "latest_excerpt", "review_excerpt"))
    if (re.search(r"\bSIGFPE\b|floating point exception", original + " " + text, re.I)
            and claims(r"(?:宿主(?:机|内核)?|主机|host kernel)(?:发生|触发|出现|发生了)?\s*(?:崩溃|panic)")
            and not re.search(r"(?:host kernel|host system|kernel) (?:panic|crash)", original, re.I)):
        return "unverified_host_kernel_failure"
    # Closing an issue proves neither a fix nor a shipped release. A merged MR
    # also does not establish which public release contains it.
    if (claimed_status in {"已修复", "可用"} or current_claim("修复|上线")
            or ((claimed_status == "已发布" or current_claim("发布")) and not source.get("release_evidence"))):
        return "unverified_completion"
    if claims(r"可(?:以)?(?:直接|立即)(?:使用|启用|部署)"):
        if not re.search(r"(?:合入|合并|发布|版本要求|条件).{0,18}(?:后|才|时)", text):
            return "unconditional_availability"
    active = source.get("series_version", 0)
    latest = source.get("latest_known_version", active)
    if active and latest > active:
        # Reject describing the older active revision as the latest advance.
        old = rf"v{active}(?!\d)"
        title = item.get("title", "") or ""
        if (re.search(rf"(?:推进|更新|迭代|升级|演进)(?:到|至|为)\s*{old}", title, re.I)
                or re.search(rf"最新(?:版本|系列|修订)(?:为|是|已到|为止)?\s*{old}", text, re.I)):
            return "stale_series_version"
    return None
