"""Conservative series metadata derived from source mail, not model guesses."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from email.utils import parseaddr

from virt_report.config import Config
from virt_report.report_projects import project_of


_APPLICATION_REPLY = re.compile(
    r"(?:applied(?:[,.!]\s*(?:thanks|thank you))?[.!]?|"
    r"(?:and |I have |I've )?pushed to git[.!]?)", re.I,
)


def mail_application_evidence(items: list[dict], root: str) -> dict:
    """Recognize a direct application reply, never infer a release from mail."""
    def message_id(value: str | None) -> str:
        return (value or "").strip().strip("<>")

    def is_root(item: dict) -> bool:
        if message_id(root) in {message_id(item.get("native_id")),
                               message_id(item.get("message_id"))}:
            return True
        # HyperKitty groups by the root's archive hash but stores Message-ID
        # in native_id. Use collector metadata, not list order or a guessed ID.
        try:
            raw = item.get("raw_json") or {}
            raw = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return False
        return (isinstance(raw, dict) and raw.get("official_api") is True
                and raw.get("message_hash") == root == raw.get("thread_hash"))

    root_item = next((item for item in items if is_root(item)), None)
    if not root_item or root_item.get("source") != "ml":
        return {}
    root_ids = {message_id(root_item.get(field)) for field in ("native_id", "message_id")}
    root_ids.discard("")
    def subject(value: str | None) -> str:
        value = re.sub(r"^(?:\s*re:\s*)+", "", value or "", flags=re.I)
        return " ".join(value.split()).casefold()

    confirmed = {}
    for item in items:
        if item is root_item or item.get("source") != "ml":
            continue
        body = item.get("body_text") or item.get("body_excerpt") or ""
        # A later withdrawal makes the earlier application insufficient.
        if re.search(r"^\s*(?:(?:but|however)[,\s]+)?(?:(?:I have|I've|I|we have|we)\s+)?"
                     r"(?:reverted|unapplied|dropped)\b", body, re.I | re.M):
            confirmed = {}
            continue
        if message_id(item.get("in_reply_to")) not in root_ids:
            continue  # Applying one patch cannot complete its whole series.
        if subject(item.get("subject")) != subject(root_item.get("subject")):
            continue
        if re.search(r"\bfw(?:d)?\s*:|forwarded message|original message|<blockquote",
                     (item.get("subject") or "") + "\n" + body, re.I):
            continue
        for line in body.splitlines():
            if line.startswith(("diff --git", "---", "+++", "@@")):
                break
            statement = line.strip()
            if _APPLICATION_REPLY.fullmatch(statement):
                confirmed = {
                    "statement": statement, "author": item.get("author") or "",
                    "at": item.get("created_at") or "", "url": item.get("url") or "",
                }
                break
    return confirmed


def series_identity(subject: str) -> tuple[str, int] | None:
    """Only compare cover letters or single patches with the same exact topic."""
    # Replies are activity on a version, never proof that a new version was sent.
    if re.match(r"\s*(?:re|fwd?):", subject, re.I):
        return None
    match = re.match(r"^\s*\[([^\]]+)\]\s*(.+)$", subject)
    if not match or not re.search(r"\b(?:PATCH|RFC)\b", match[1], re.I):
        return None
    part = re.search(r"\b(\d+)/(\d+)\b", match[1])
    if part and int(part[1]) != 0:
        return None
    version = re.search(r"\bv(\d+)\b", match[1], re.I)
    topic = re.sub(r"\s+", " ", match[2].strip().casefold())
    return topic, int(version[1]) if version else 1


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
        "SELECT project,subject,author,url,created_at FROM items "
        f"WHERE source='ml' AND project IN ({placeholders}) "
        "AND created_at<? AND (subject LIKE '[PATCH%' OR subject LIKE '[RFC%') "
        "ORDER BY created_at,url", (*projects, end),
    )
    for row in candidates:
        identity = series_identity(row["subject"] or "")
        if not identity:
            continue
        for card in identities.get((row["project"], identity[0]), []):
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
    return (source.get("state") == "applied" and source.get("source") == "ml"
            and isinstance(proof, dict) and bool(proof.get("at") and proof.get("url"))
            and bool(_APPLICATION_REPLY.fullmatch(proof.get("statement") or "")))


def status_label(source: dict) -> str:
    """Derive the public status from evidence known at period end, never from model prose."""
    if source.get("release_evidence"):
        return "已发布"
    if _applied(source):
        return "已应用"
    if source.get("source") != "ml" and source.get("history_known", True):
        label = {"open": "开放", "opened": "开放", "closed": "已关闭", "merged": "已合并",
                 "reopened": "重新开放"}.get((source.get("state") or "").lower())
        if label:
            return label
    if source.get("source") == "ml":
        if re.search(r"\[[^\]]*\bPULL\b", source.get("subject", ""), re.I):
            return "已发出 PULL 请求"
        if source.get("kind") == "rfc":
            return "征求意见"
        if source.get("kind") == "patch":
            return "评审中" if source.get("review_excerpt") else "补丁已提交"
        return "讨论中"
    return "状态未记录"


def consistency_error(item: dict, source: dict) -> str | None:
    """Catch narrow, evidence-checkable contradictions; not a semantic fact checker."""
    state = source.get("state", "").casefold()
    text = " ".join(item.get(key, "") or "" for key in ("title", "summary", "impact"))
    claimed_status = item.get("status", "") or ""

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

    merged = state == "merged" and source.get("source") != "ml" and source.get("history_known", True)
    if not merged and not _applied(source) and (
        claimed_status in {"已合并", "已合入", "已应用"}
        or current_claim("合入|合并|应用")
    ):
        return "unverified_completion"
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
