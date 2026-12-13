"""基于原始线程的增量专题索引。"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from virt_report import db
from virt_report.report_links import (
    report_item_anchor, report_item_href, selected_item_source, source_url, visible_report_anchors,
)
from . import architecture, category, engineering, events, mail_proof, ownership, revisions, review_context


RULE_VERSION = 16
TOPIC_RULES = (
    ("migration", "热迁移", "跨主机迁移、脏页跟踪、停机时间与版本兼容性", (
        "热迁移", "migration", "migrate", "multifd", "postcopy", "precopy", "post-copy", "pre-copy",
        "switchover", "dirty page", "live-migration",
    )),
    ("live-upgrade", "热升级", "原机更新虚拟机进程、宿主内核与设备后端", (
        "热升级", "热更新", "live update", "live-update", "runtime update",
        "livepatch", "online update", "live upgrade", "live-upgrade",
    )),
    ("hotplug", "热插拔", "运行中添加和移除 vCPU、内存与 PCIe 设备", (
        "热插拔", "hotplug", "hot-plug", "hot unplug", "hot-unplug",
        "vcpu unplug", "vcpu hotplug", "memory unplug", "memory hotplug",
        "device unplug", "device hotplug",
    )),
    ("performance", "资源与性能", "CPU 超分、调度、内存利用率与 I/O 性能", (
        "性能", "performance", "optimize", "optimization", "latency", "throughput",
        "acceleration", "accelerate", "scalability", "benchmark", "overhead",
        "fast path", "fast-path", "zero-copy", "ioeventfd", "pml", "tph",
    )),
    ("lifecycle", "启动与恢复", "虚拟机引导、暂停、恢复、重启与关机", (
        "启动", "关机", "重启", "startup", "boot", "reboot", "shutdown", "reset",
        "suspend", "resume", "lifecycle",
    )),
    ("vfio", "设备直通", "VFIO 设备分配、DMA 映射与中断重映射", ()),
    ("virtio", "虚拟 I/O", "Virtio 队列、vhost 后端与设备卸载", ()),
    ("confidential", "机密计算", "客户机私有内存、可信执行与远程证明", ()),
    ("security", "安全缺陷", "虚拟机隔离、越界访问、信息泄漏与漏洞修复", ()),
)

_DEVICE_ASSIGNMENT = re.compile(r"\b(?:vfio\w*|iommufd|sr-iov|device assignment|pci passthrough)\b|设备直通")
_VIRTUAL_IO = re.compile(r"\b(?:virtio|vhost|vdpa|vduse|virtqueues?)(?:\b|_)")
_AGGREGATE = re.compile(r"\[(?:git pull|pull|stable[- ]\d)[^\]]*\]|\bpatch round-up\b|\brelease (?:candidate|of)\b", re.I)
_CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE)
_SECURITY_DEFECT_RE = re.compile(
    r"\b(?:use-after-free|uaf|out-of-bounds|oob (?:read|write)|buffer overflow|heap overflow|"
    r"integer overflow|double free|denial of service|privilege escalation|"
    r"information leak|memory corruption|security (?:bug|issue|fix)|dos(?! prevention))\b|"
    r"越界|释放后使用|拒绝服务|提权|信息泄漏|内存损坏|安全漏洞",
    re.IGNORECASE,
)
_BOUNDARY_IMPACT = re.compile(
    r"\[security\]\s*\[(?:high|critical)\]|\b(?:guest[- ](?:triggered|controlled|to)|guest->)"
    r".{0,36}\bhost\b|跨租户|客户机.{0,10}宿主", re.I,
)
_SECURITY_ENHANCEMENT_RE = re.compile(
    r"\b(?:sev(?:-snp)?|tdx|arm cca|confidential computing|confidential vm|"
    r"secure virtualization|memory encryption|realm management monitor|rmm)\b|"
    r"机密计算|机密虚拟机|内存加密|安全增强",
    re.IGNORECASE,
)
_PROJECT_LABELS = {
    "qemu-devel": "QEMU", "qemu": "QEMU", "kvm": "KVM", "unassigned": "待归属",
    "libvir-list": "Libvirt", "libvirt": "Libvirt",
    "virtio-dev": "Virtio", "virtio-comment": "Virtio", "vhost-user": "QEMU",
}
_SECURITY_LABELS = {
    "cve": "明确 CVE", "defect": "安全缺陷", "enhancement": "安全增强",
}
_EXPLICIT_SECURITY_LABEL_RE = re.compile(
    r"^(?:security(?:::.+)?|vulnerability|cve)$", re.IGNORECASE,
)
_SECURITY_TECH_EXPLANATIONS = (
    (("arm_rmm", "arm rmm", "arm cca", "realm management monitor"),
     "Arm CCA 的 RMM 固件接口与主机支持"),
    (("sev-snp", "sev/snp", "snp"), "AMD SEV-SNP 机密虚拟化能力"),
    (("sev",), "AMD SEV 加密虚拟化能力"),
    (("tdx",), "Intel TDX 机密虚拟化能力"),
    (("confidential computing", "confidential vm"), "机密计算与机密虚机能力"),
    (("memory encryption",), "虚机内存加密能力"),
)
_SECURITY_RISK_EXPLANATIONS = (
    (("use-after-free", "uaf"), "释放后使用"),
    (("out-of-bounds", " oob", "越界"), "越界访问"),
    (("buffer overflow", "heap overflow", "integer overflow", "溢出"), "溢出"),
    (("denial of service", " dos", "拒绝服务"), "拒绝服务"),
    (("privilege escalation", "提权"), "权限提升"),
    (("information leak", "信息泄漏"), "信息泄漏"),
    (("memory corruption", "内存损坏"), "内存损坏"),
)
_BOARD_BOOT_RE = re.compile(
    r"\b(?:soc|cortex|firmware|board|machine model)\b.*\bboot\b|"
    r"\bboot\b.*\b(?:soc|cortex|firmware|board|machine model)\b",
    re.IGNORECASE,
)
_VM_CONTEXT = re.compile(
    r"\b(?:guests?|(?:micro)?vms?|virtual machines?|domain|sev(?:-snp)?|tdx|nested hyper-v|"
    r"nvmx|bhyve|libxl|device passthrough|gpu passed thr(?:u|ough))\b|客户机|虚机|虚拟机"
)
_VM_POWER = re.compile(
    r"\b(?:boot(?:ing|ed|s)?|reboot\w*|startup|shutdown|suspend|resume|hibernate|power[- ]?off)\b"
    r"|启动|关机|重启|挂起|暂停"
)
_VM_RESTORE = re.compile(
    r"\b(?:restore|launch|start)(?: the| a)? (?:vm|domain|guest)\b(?! (?:state|register|page|memory|queue))"
    r"|\b(?:guest|vm|domain) (?:restore|launch|start)\b|恢复虚拟机|虚拟机恢复"
)
_VM_RESET = re.compile(
    r"\b(?:vm|guest|domain|system|machine)[- ]reset\b|"
    r"\breset (?:the )?(?:vm|guest|domain|machine)\b(?! (?:register|device|queue))|"
    r"(?:虚拟机|虚机|客户机)(?:的)?(?:重置|复位)"
)
_NON_VM_MIGRATION_RE = re.compile(
    r"\bdecodetree migrations?\b|"
    r"\bmigrations?\s+(?:to|from)\s+(?:meson|cmake|decodetree|sphinx)\b|"
    r"\bmigrat(?:e|ing)\b.{0,80}\b(?:to|from)\s+"
    r"(?:meson|cmake|decodetree|sphinx|python|hmp|qmp)\b|"
    r"\bmigrat(?:e|ing|ion)\b.{0,60}\b(?:away from|to|from)\s+"
    r"(?:python|hmp|qmp|meson|cmake|decodetree|sphinx)\b",
    re.IGNORECASE,
)
_VM_MIGRATION_RE = re.compile(
    r"热迁移|虚机迁移|虚拟机迁移|迁移链路|迁移停机|脏页收敛|"
    r"\bmigration(?:/|:)|"
    r"\b(?:multifd|post-?copy|pre-?copy|vmstate|savevm|loadvm|migrate_set|"
    r"live[- ]migration|incoming[- ]migration)\b|"
    r"\b(?:migration|migrat(?:e|ing))\b.{0,70}\b(?:vm|vms|guest|domain|qemu|kvm|libvirt|"
    r"virtual machine|downtime|dirty page|snapshot|rdma|ram|tls|switchover|block)\b|"
    r"\b(?:vm|vms|guest|domain|qemu|kvm|libvirt|virtual machine|downtime|dirty page|snapshot|"
    r"rdma|ram|tls|switchover|block)\b.{0,70}\b(?:migration|migrat(?:e|ing))\b",
    re.IGNORECASE,
)
_LOW_INFORMATION_SUMMARY_RE = re.compile(
    r"^(?:v\d+\s*)?(?:系列)?(?:已获|由).*(?:reviewed-by|acked-by|取代|重发|审核|评审)",
    re.IGNORECASE,
)


def _security_evidence(title_text: str, cve_text: str,
                       labels: list[str]) -> tuple[str | None, list[str]]:
    """依据原始标题和明确标签识别安全类型，避免正文或回复造成误判。"""
    identifiers = [m.group() for m in _CVE_RE.finditer(title_text)
                   if not re.match(r"\s+(?:defect class|variant|lookalike)", title_text[m.end():], re.I)]
    for line in cve_text.splitlines():
        if line.strip() == "---" or line.startswith(("diff --git ", "-----Original Message-----")):
            break
        if re.match(r"^\s*CVE(?:[- ]ID)?\s*:", line, re.I):
            identifiers.extend(_CVE_RE.findall(line))
    cve_ids = sorted({match.upper() for match in identifiers})
    if cve_ids:
        return "cve", cve_ids
    if any(_EXPLICIT_SECURITY_LABEL_RE.match(label.strip()) for label in labels):
        return "defect", []
    if _SECURITY_DEFECT_RE.search(title_text):
        return "defect", []
    if _SECURITY_ENHANCEMENT_RE.search(title_text):
        return "enhancement", []
    return None, []


def _vm_transition(text: str) -> bool:
    if _BOARD_BOOT_RE.search(text) or re.search(r"\b(?:host|task|thread|daemon|device) (?:resume|startup|shutdown|suspend|boot)\b", text):
        return False
    return bool(_VM_RESET.search(text) or _VM_RESTORE.search(text) or
                (_VM_CONTEXT.search(text) and _VM_POWER.search(text)))


def _transition_in_body(body: str) -> bool:
    for sentence in re.split(r"[.!?。！？;\n]", engineering.original_prose(body)):
        if not _vm_transition(sentence.lower()):
            continue
        # A guest register restore alone is not a VM restore.
        if not _VM_POWER.search(sentence.lower()) and not re.search(
                r"\b(?:snapshot|checkpoint|saved image)\b|快照|检查点", sentence, re.I):
            continue
        if engineering.evidenced_operations(sentence) & {"启动", "恢复与可用性"}:
            return True
    return False


def classify_item(item: dict, *, legacy: bool = False) -> list[str]:
    """返回条目命中的专题键；安全类型可由调用方预先提供。"""
    text = " ".join(
        " ".join(str(item.get(field, "")).split())
        for field in ("title", "original_title", "tag")
    ).lower()
    # Match the operation itself, not e.g. a bootstrap tool or a register reset.
    keys = []
    body_ops = engineering.evidenced_operations(item.get("body_excerpt", "")) if not legacy else set()
    supplemental = {"migration": {"迁移"}, "hotplug": {"热插拔"}, "live-upgrade": {"热升级"}}
    security_type = item.get("security_type") or _security_evidence(text, "", [])[0]
    if security_type in {"cve", "defect"}:
        keys.append("security")
        body_ops = set()
    for key, _name, _description, words in TOPIC_RULES:
        if key in {"security", "vfio", "virtio", "confidential"}:
            continue
        # “decodetree migrations”“migrate to meson”等是源码或构建系统迁移，
        # 与虚机状态迁移无关，不能仅凭裸 migration 关键词进入热迁移专题。
        if body_ops.intersection(supplemental.get(key, ())) and not _NON_VM_MIGRATION_RE.search(text) and not _BOARD_BOOT_RE.search(text):
            keys.append(key)
            continue
        if key == "migration" and (
                _NON_VM_MIGRATION_RE.search(text) or not _VM_MIGRATION_RE.search(text)):
            continue
        if key == "performance" and not legacy:
            assessment = engineering.assess(text, "" if "security" in keys else item.get("body_excerpt", ""))
            if not engineering.performance_topic(assessment):
                continue
            if not (any(word in text for word in words) or assessment["measured_effect"]
                    or engineering.performance_topic(engineering.assess(text))
                    or "超分与调度" in assessment["operations"]):
                continue
        elif key == "lifecycle":
            if not (_vm_transition(text) or
                    (body_ops & {"启动", "恢复与可用性"} and _transition_in_body(item["body_excerpt"]))):
                continue
        elif key == "live-upgrade":
            if not engineering.OPERATIONS["热升级"].search(text) and not any(
                    word in text for word in (*words, "cpr-exec", "cpr-transfer")):
                continue
        elif key == "hotplug":
            if not engineering.OPERATIONS["热插拔"].search(text) and not any(
                    word in text for word in ("vcpu unplug", "memory unplug", "device unplug")):
                continue
        elif key != "migration" and not any(word in text for word in words):
            continue
        keys.append(key)
    # Specific operations take precedence over the underlying device or platform.
    if not keys:
        if _SECURITY_ENHANCEMENT_RE.search(text):
            keys.append("confidential")
        elif _DEVICE_ASSIGNMENT.search(text):
            keys.append("vfio")
        elif _VIRTUAL_IO.search(text):
            keys.append("virtio")
    return keys


def topic_links_for_item(item: dict, *, legacy: bool = False) -> list[dict[str, str]]:
    """Return stable public topic links for a report item."""
    names = {key: name for key, name, _description, _words in TOPIC_RULES}
    return [
        {"key": key, "name": names[key]}
        for key in classify_item(item, legacy=legacy)
        if key in names
    ]


def _status(item: sqlite3.Row, raw: dict, title: str) -> str:
    if raw.get("merged"):
        return "已合并"
    state = str(raw.get("state") or "").lower()
    if state in {"closed", "merged"}:
        return "已关闭" if state == "closed" else "已合并"
    if "stable" in title.lower() or "backport" in title.lower() or "回传" in title:
        return "稳定版回传"
    if state in {"opened", "open"}:
        return "处理中"
    if item["kind"] in {"patch", "rfc"}:
        return "评审中"
    return "持续跟踪"


def _fallback_summary(item: dict, topic_name: str) -> str:
    """为尚无 AI 报告摘要的条目生成克制的中文规则说明。"""
    project = item.get("project") or "上游"
    status = item.get("status") or "持续跟踪"
    raw_title = item.get("title") or ""
    title = raw_title.lower()
    core_title = re.sub(
        r"^(?:\[[^\]]*(?:patch|rfc|resend|stable)[^\]]*\]\s*)+", "",
        raw_title, flags=re.I,
    ).strip()
    title_parts = [part.strip() for part in core_title.split(":")]
    component = title_parts[0] if len(title_parts) > 1 else ""
    if component.lower() == project.lower():
        component = title_parts[1] if len(title_parts) > 2 else ""
    security_type = item.get("security_type")
    if security_type == "cve":
        cves = "、".join(item.get("cve_ids") or [])
        risk = next((label for words, label in _SECURITY_RISK_EXPLANATIONS
                     if any(word in title for word in words)), "安全问题")
        location = f"{component} 中" if component else ""
        trigger = "可由 guest 触发的" if "guest-trigger" in title else ""
        return (f"{project} 正在修复 {location}{trigger}{risk}（{cves}），"
                f"当前状态为{status}；影响范围以原始线程和上游公告为准。")
    if security_type == "defect":
        risk = next((label for words, label in _SECURITY_RISK_EXPLANATIONS
                     if any(word in title for word in words)), "潜在安全问题")
        location = f"{component} 在相关操作中" if component else "该议题"
        trigger = "存在可由 guest 触发的" if "guest-trigger" in title else "涉及"
        return (f"{location}{trigger}{risk}，当前状态为{status}；"
                "触发条件与影响边界以原始页面为准。")
    if security_type == "enhancement":
        tech = next((label for words, label in _SECURITY_TECH_EXPLANATIONS
                     if any(word in title for word in words)), "虚拟化安全能力增强")
        return f"{project} 社区正在讨论“{tech}”，归入安全增强；当前状态为{status}。"
    if "hardening fixes" in title:
        return (f"该补丁系列集中修正{topic_name}链路的健壮性问题，当前状态为{status}；"
                "具体修复项请查看原始线程。")
    display_title = core_title[:100] or raw_title[:100]
    return (f"{project} 正在讨论“{display_title}”相关改动，当前状态为{status}；"
            "具体技术范围请查看原始线程。")


def _thread_entry(conn: sqlite3.Connection, thread: sqlite3.Row,
                  prefetched: dict | None = None) -> dict | None:
    root = thread["thread_key"].split(":", 2)[2]
    group_key = (thread["source"], thread["project"], root)
    rows = prefetched.get(group_key, []) if prefetched is not None else conn.execute(
        "SELECT * FROM items WHERE source=? AND project=? AND thread_root=? "
        "ORDER BY activity_at DESC", group_key,
    ).fetchall()
    if not rows:
        return None
    latest = rows[0]
    primary = next(
        (item for item in rows
         if item["native_id"] == root or item["message_id"] == root),
        rows[-1],
    )
    try:
        labels = [str(label) for label in json.loads(primary["labels"] or "[]")]
    except (TypeError, ValueError):
        labels = []
    try:
        raw = json.loads(latest["raw_json"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    title = thread["subject"] or latest["subject"] or "未命名讨论"
    body = primary["body_text"] or primary["body_excerpt"] or ""
    opening = engineering.original_prose(body, 1800)
    # A reply, quoted thread or shortlog may describe a completely different CVE.
    evidence_text = title + " " + opening
    security_type, cve_ids = _security_evidence(title, body, labels)
    summary = opening[:360]
    proof = mail_proof.application_status([dict(i) for i in rows
                  if review_context.same_revision(dict(primary), dict(i))], primary["native_id"])
    state = {"series": "已应用", "partial": "部分已应用", "local": "本地测试树", "reverted": "已撤销",
             "partial-reverted": "子补丁已撤销"}.get(proof.get("scope"))
    target = ownership.submission(dict(primary), [dict(m) for m in rows]) if thread["source"] == "ml" else {}
    return {
        "thread_key": thread["thread_key"], "project": target.get("project") or thread["project"],
        "target_proof": target,
        "crosspost_key": ownership.copy_key(title, [m["message_id"] for m in rows]) if thread["source"] == "ml" else "",
        "author": primary["author"],
        "source": thread["source"], "title": title, "url": thread["url"] or latest["url"],
        "summary": summary, "activity_at": thread["last_seen"],
        "category": category.classify_change(thread["kind"], title, passages=(opening,)),
        "architectures": architecture.detect_architectures([
            title, " ".join(labels), evidence_text[:1200],
        ]),
        "cve_ids": cve_ids, "security_type": security_type,
        "status": state or _status(primary, raw, title), "body_excerpt": body,
    }


def sync_topic_index(conn: sqlite3.Connection, *, force: bool = False) -> int:
    """增量物化发生变化的原始线程，返回本次重建线程数。"""
    if force:
        with db.transaction(conn):
            conn.execute("DELETE FROM topic_entries")
            conn.execute("DELETE FROM topic_indexed_threads")
    changed = conn.execute(
        "SELECT t.* FROM threads t LEFT JOIN topic_indexed_threads x "
        "ON x.thread_key=t.thread_key WHERE x.thread_key IS NULL "
        "OR x.indexed_last_seen<>t.last_seen OR x.rule_version<>?",
        (RULE_VERSION,),
    ).fetchall()
    with db.transaction(conn):
        for thread in changed:
            archive = thread["thread_key"]
            conn.execute("DELETE FROM topic_entries WHERE archive_key=? OR thread_key=?", (archive,archive))
            rows = db.get_thread_items_as_of(conn, thread, "9999")
            if not rows:
                continue
            root = archive.split(":",2)[-1]
            first = next((r for r in rows if root in (r["native_id"],r.get("message_id"))),rows[0])
            for head, members in revisions.split(first, rows) if thread["source"]=="ml" else [(first,rows)]:
                members = [m for m in members if review_context.same_revision(head, m)]
                nid = head["native_id"]
                sub = dict(thread,thread_key=f"{thread['source']}:{thread['project']}:{nid}",
                           subject=head["subject"],url=head["url"],last_seen=max(r["activity_at"] for r in members))
                key=(thread["source"],thread["project"],nid)
                entry = _thread_entry(conn,sub,{key:sorted(members,key=lambda r:r["activity_at"],reverse=True)})
                if head is first:
                    entry["thread_key"]=archive
                if _AGGREGATE.search(entry["title"]):
                    continue
                for topic_key in classify_item(entry):
                    conn.execute(
                        "INSERT OR REPLACE INTO topic_entries "
                        "(topic_key,thread_key,project,source,title,url,summary,activity_at,"
                        "category,architectures,cve_ids,security_type,status,author,archive_key,crosspost_key,target_proof) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (topic_key, entry["thread_key"], entry["project"], entry["source"],
                         entry["title"], entry["url"], entry["summary"], entry["activity_at"],
                         entry["category"], json.dumps(entry["architectures"], ensure_ascii=False),
                         json.dumps(entry["cve_ids"]), entry["security_type"], entry["status"],entry["author"],archive,
                         entry["crosspost_key"], json.dumps(entry["target_proof"])),
                    )
            conn.execute(
                "INSERT OR REPLACE INTO topic_indexed_threads "
                "(thread_key,indexed_last_seen,rule_version) VALUES (?,?,?)",
                (thread["thread_key"], thread["last_seen"], RULE_VERSION),
            )
        conn.execute("DELETE FROM topic_entries WHERE COALESCE(archive_key,thread_key) NOT IN (SELECT thread_key FROM threads)")
        conn.execute("DELETE FROM topic_indexed_threads WHERE thread_key NOT IN (SELECT thread_key FROM threads)")
    return len(changed)


def _report_mentions(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """Return report evidence grouped by canonical source URL."""
    mentions: dict[str, list[dict]] = defaultdict(list)
    rows = conn.execute(
        "SELECT period,period_key,generated_at,content_json FROM reports ORDER BY "
        "CASE period WHEN 'daily' THEN 0 WHEN 'weekly' THEN 1 ELSE 2 END, period_key DESC"
    ).fetchall()
    for row in rows:
        try:
            content = json.loads(row["content_json"])
        except (TypeError, ValueError):
            continue
        if content.get("fallback"):
            continue
        evidence = {item.get("ref"): item for item in content.get("top_threads", [])
                    if isinstance(item, dict) and item.get("ref")}
        visible_anchors = visible_report_anchors(content)
        for section in content.get("sections", []):
            for item in section.get("items", []):
                item_project, url = selected_item_source(item, section, evidence)
                if not url:
                    continue
                href = report_item_href(row["period"], row["period_key"], item_project, url)
                if report_item_anchor(item_project, url) not in visible_anchors:
                    href = href.partition("#")[0]
                card = evidence.get(item.get("ref")) or {}
                certified = card.get("category_policy") and source_url(card.get("url")) == url
                mentions[url].append({
                    "period": row["period"], "period_key": row["period_key"],
                    "generated_at": row["generated_at"],
                    "url": url,
                    "href": href,
                    "summary": item.get("summary", "") or "",
                    "impact": item.get("impact", "") or "",
                    **({"verified_category":category.evidenced_category(card), "verified_project":card.get("software_project")}
                       if certified and card.get("category") else {}),
                })
    for values in mentions.values():
        values.sort(key=lambda item: item["generated_at"], reverse=True)
    return mentions


def _topic_definition(topic_key: str) -> tuple[str, str] | None:
    return next(((name, description) for key, name, description, _ in TOPIC_RULES
                 if key == topic_key), None)


def _canonical_title(item: dict) -> str:
    if item.get("cve_ids"):
        return "cve:" + ",".join(item["cve_ids"])
    title = (item.get("title") or "").lower()
    title = re.sub(r"^(?:re:\s*)+", "", title)
    title = re.sub(
        r"^(?:\[[^\]]*(?:patch|rfc|resend|stable)[^\]]*\]\s*)+", "", title,
    )
    title = re.sub(r"\bv\d+\b|\b\d+/\d+\b", "", title)
    return re.sub(r"\W+", " ", title).strip()


def _priority(item: dict, reference: datetime) -> tuple[float, list[str]]:
    assessment = item.pop("_source_assessment", None) or engineering.assess(item.get("title", ""))
    item["engineering_tier"] = assessment["tier"]
    score = 100 * assessment["tier"]
    reasons = [assessment["impact"]] if assessment["impact"] else []
    if item.get("curated_mentions"):
        score += 2
        reasons.append("周月报精选")
    elif item.get("daily_mentions"):
        score += 1
        reasons.append("日报观察")
    security_type = item.get("security_type")
    if security_type == "cve":
        title = (item.get("title") or "").upper()
        direct_cve = any(cve in title for cve in item.get("cve_ids") or [])
        score += 45 if direct_cve else 25
        reasons.append("CVE" if direct_cve else "含 CVE")
        years = [int(cve.split("-")[1]) for cve in item.get("cve_ids") or []]
        if years and max(years) < reference.year - 2:
            score -= 30
    elif security_type == "defect":
        score += 28
        reasons.append("安全缺陷")
    elif security_type == "enhancement":
        score += 12
    score += (2 - architecture.focus_priority(item.get("architectures") or [])) / 2
    try:
        activity = datetime.fromisoformat((item.get("activity_at") or "").replace("Z", "+00:00"))
        age = max(0, (reference - activity).days)
        score += 16 if age <= 2 else 10 if age <= 7 else 4 if age <= 30 else 0
    except (AttributeError, TypeError, ValueError):
        pass
    return round(score, 2), reasons


def _summary_is_usable(summary: str) -> bool:
    summary = " ".join((summary or "").split())
    return len(summary) >= 12 and not _LOW_INFORMATION_SUMMARY_RE.search(summary)


def _apply_report_evidence(item: dict, name: str, mentions: list[dict]) -> None:
    urls = {item.get("url"), *(s["url"] for s in item.get("sources", []))}
    mentions = [v for v in mentions if v.get("url") in urls]
    mentions.sort(key=lambda value: value.get("generated_at") or "", reverse=True)
    curated = [mention for mention in mentions
               if mention["period"] in {"weekly", "monthly"}]
    daily = [mention for mention in mentions if mention["period"] == "daily"]
    preferred = next(
        (mention for mention in (curated + daily)
         if _summary_is_usable(mention.get("summary", ""))),
        None,
    )
    item["report_mentions"] = mentions
    item["curated_mentions"] = curated
    item["daily_mentions"] = daily
    item["summary_source"] = preferred["period"] if preferred else "rule"
    item["summary"] = preferred["summary"] if preferred else _fallback_summary(item, name)
    item["impact"] = preferred.get("impact", "") if preferred else ""
    item["report_refs"] = []
    seen_reports = set()
    for mention in ([preferred] if preferred else []) + (curated or daily):
        identity = (mention["period"], mention["period_key"])
        if identity in seen_reports or not mention.get("href"):
            continue
        seen_reports.add(identity)
        item["report_refs"].append({"period_key": mention["period_key"], "href": mention["href"]})
        if len(item["report_refs"]) == 3:
            break
    if curated:
        periods = {mention["period"] for mention in curated}
        item["scope"] = "curated"
        item["scope_label"] = "月报汇总" if "monthly" in periods else "周报汇总"
        item["report_keys"] = list(dict.fromkeys(
            mention["period_key"] for mention in curated
        ))[:3]
    else:
        item["scope"] = "candidate"
        item["scope_label"] = ""
        item["report_keys"] = []


def _merge_series(items: list[dict], name: str) -> list[dict]:
    """Group identified revisions; never borrow another submission's published prose."""
    groups = defaultdict(list)
    for members in ownership.copy_groups(items):
        item = members[0]
        if len(members) > 1:
            owner, sources, proof = ownership.resolve(members)
            item = ownership.canonical_copy(members, owner)
            item = dict(item, sources=sources, project=_PROJECT_LABELS.get(owner, owner), target_proof=proof,
                        report_mentions=[m for r in members for m in r.get("report_mentions", [])])
        identity = events.series_key(item.get("project",""), item.get("title",""), item.get("author",""))
        key = ("series", identity[0]) if identity else ("source", item.get("url") or item["thread_key"])
        groups[key].append((identity[1] if identity else 0, item))
    result = []
    for group in groups.values():
        # A duplicate revision number is ambiguous. Never join across that fork,
        # but don't split later, independently identifiable revisions either.
        counts = Counter(version for version, _ in group)
        bundles = []
        for entry in sorted(group, key=lambda pair: pair[0], reverse=True):
            version, row = entry
            if (bundles and counts[version] == 1 and counts[bundles[-1][0][0]] == 1
                    and events.compatible_targets([row, *(r for _, r in bundles[-1])])):
                bundles[-1].append(entry)
            else:
                bundles.append([entry])
        for bundle in bundles:
            ordered = sorted(bundle, key=lambda e: (e[0], e[1].get("activity_at",""), e[1].get("url","")), reverse=True)
            version, head = ordered[0]
            item = dict(head, series_count=len(ordered), series_version=version,
                        series_basis=events.target_basis([r for _,r in ordered]),
                        series_titles=[m["title"] for _,m in ordered], earlier_revisions=[])
            _apply_report_evidence(item, name, list(head.get("report_mentions", [])))
            for older, member in ordered[1:]:
                item["earlier_revisions"].append(dict(version=older, url=member.get("url"), title=member["title"],
                                                      sources=member.get("sources", []), status=member.get("status"),
                                                      mentions=member.get("report_mentions", [])))
            # A series can belong to long-form coverage; the headline, claims and
            # direct report links above remain those of the selected revision.
            if any(m.get("period") in {"weekly","monthly"} for r in item["earlier_revisions"] for m in r["mentions"]):
                if item["scope"] != "curated":
                    item.update(scope="curated", scope_label="往期修订已收录")
            result.append(item)
    return result


def _load_topic_items(conn: sqlite3.Connection, topic_key: str, name: str,
                      report_mentions: dict[str, list[dict]], reference: datetime) -> list[dict]:
    rows = conn.execute(
        "SELECT e.*,t.salience_score FROM topic_entries e LEFT JOIN threads t "
        "ON t.thread_key=e.thread_key WHERE e.topic_key=?", (topic_key,),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["archive_channel"] = (item.get("archive_key") or item["thread_key"]).split(":", 2)[1]
        item["sources"] = [dict(project=item["archive_channel"], url=item["url"])]
        item["target_proof"] = json.loads(item.get("target_proof") or "{}")
        # topic_entries.summary is the archived opening, before authored report
        # summaries and rule-based display text are attached by _merge_series.
        item["_source_assessment"] = engineering.assess(item["title"], item.get("summary") or "")
        item["project"] = _PROJECT_LABELS.get(item["project"], item["project"])
        item["architectures"] = architecture.normalize_architectures(
            json.loads(item["architectures"] or "[]")
        )
        item["cve_ids"] = json.loads(item["cve_ids"] or "[]")
        item["security_label"] = _SECURITY_LABELS.get(item.get("security_type"), "")
        item["category_label"] = category.category_label(item.get("category"))
        item["time"] = (item.get("activity_at") or "")[:10]
        mentions = report_mentions.get(item.get("url"), [])
        certified = next((m for m in mentions if m.get("verified_category")), None)
        if certified:
            item["category"] = certified["verified_category"]
            item["category_label"] = category.category_label(item["category"])
            if not item.get("target_proof") and (project := certified.get("verified_project")):
                item["project"] = _PROJECT_LABELS.get(project, project)
        item["report_mentions"] = list(mentions)
        items.append(item)
    items = _merge_series(items, name)
    for item in items:
        item["priority_score"], item["priority_reasons"] = _priority(item, reference)
    return items


def _deduplicate(items: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for item in items:
        canonical = item.get("url") or item["thread_key"]
        if canonical in seen:
            continue
        seen.add(canonical)
        result.append(item)
    return result


def _partition_items(items: list[dict], topic_key: str, reference: datetime) -> tuple[list[dict], list[dict]]:
    """Split the raw candidate index into durable curation and short-lived watch items."""
    # Cross-boundary defects may need attention before the next report or CVE assignment.
    if topic_key in {"virtio", "vfio", "confidential"}:
        items = [i for i in items if i["scope"] == "curated" or
                 (i["daily_mentions"] and i["engineering_tier"] >= 2)]
    if topic_key == "security":
        items = [item for item in items
                 if item.get("security_type") == "cve" or
                 (item.get("security_type") == "defect" and
                  (item["scope"] == "curated" or item["daily_mentions"] or
                   _BOUNDARY_IMPACT.search(item["title"])))]
    else:
        # Preserve actual publication evidence for older titles whose archived
        # text is inconclusive, without giving maintenance an engineering slot.
        items = [item for item in items if item.get("engineering_tier", 1) >= 2 or
                 (item.get("engineering_tier", 1) == 1 and
                  (item.get("daily_mentions") or item.get("curated_mentions")))]
    cutoff = reference - timedelta(days=14)

    def recent(item: dict) -> bool:
        try:
            activity = datetime.fromisoformat(item["activity_at"].replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            return False
        if activity < cutoff or item.get("scope") == "curated":
            return False
        if item["daily_mentions"]:
            item["scope"] = "recent"
            item["scope_label"] = "近期观察"
            item["report_keys"] = [m["period_key"] for m in item["daily_mentions"][:3]]
            return True
        if item.get("engineering_tier") == 3:
            item.update(scope="recent", scope_label="工程进展", report_keys=[])
            if item.get("summary_source") == "rule":
                item["summary"] = ""
            return True
        if topic_key == "security":
            item["scope"] = "recent"
            item["scope_label"] = "安全观察"
            return True
        return False

    curated = [item for item in items if item.get("scope") == "curated"]
    watch = [item for item in items if recent(item)]

    def curated_key(item: dict) -> tuple:
        mentions = item["curated_mentions"]
        monthly = any(m["period"] == "monthly" for m in mentions)
        return (item["priority_score"], monthly, len(mentions), item.get("activity_at") or "")

    curated.sort(key=curated_key, reverse=True)
    watch.sort(key=lambda item: (item["priority_score"], item.get("activity_at") or ""),
               reverse=True)
    return _deduplicate(curated), _deduplicate(watch)


_PUBLIC_ITEM_FIELDS = {
    "thread_key", "project", "source", "title", "url", "summary", "impact",
    "activity_at", "category", "architectures", "cve_ids", "security_type",
    "status", "security_label", "category_label", "time", "report_keys", "report_refs",
    "scope", "scope_label", "series_count", "series_version", "priority_score", "sources", "series_basis",
    "earlier_revisions",
}


def _public_item(item: dict) -> dict:
    """只保留页面与分页需要的字段，控制持久化快照体积。"""
    return {**{key: value for key, value in item.items() if key in _PUBLIC_ITEM_FIELDS},
            "sources": [{**s, "url": url} for s in item.get("sources", []) if (url := source_url(s.get("url")))],
            "url": source_url(item.get("url"))}


def _compute_topic_payloads(conn: sqlite3.Connection) -> dict[str, dict]:
    """从物化专题索引离线计算版本链、报告证据和公开分层。"""
    sync_topic_index(conn)
    mentions = _report_mentions(conn)
    latest = conn.execute("SELECT MAX(last_seen) FROM threads").fetchone()[0]
    reference = datetime.fromisoformat(latest.replace("Z", "+00:00")) if latest else datetime.now(timezone.utc)
    payloads = {}
    for key, name, description, _words in TOPIC_RULES:
        all_items = _load_topic_items(conn, key, name, mentions, reference)
        curated, recent = _partition_items(all_items, key, reference)
        payloads[key] = {
            "key": key, "name": name, "description": description,
            "raw_total": len(all_items),
            "curated": [_public_item(item) for item in curated],
            "recent": [_public_item(item) for item in recent],
        }
    return payloads


def refresh_topic_snapshots(conn: sqlite3.Connection) -> dict[str, int]:
    """离线重建专题公开快照，并在全部计算成功后原子替换旧快照。"""
    payloads = _compute_topic_payloads(conn)
    generated_at = db.now_utc_iso()
    with db.transaction(conn):
        conn.execute("DELETE FROM topic_snapshots")
        conn.executemany(
            "INSERT INTO topic_snapshots "
            "(topic_key,rule_version,generated_at,content_json) VALUES (?,?,?,?)",
            [
                (key, RULE_VERSION, generated_at,
                 json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
                for key, payload in payloads.items()
            ],
        )
    return {
        key: len(payload["curated"]) + len(payload["recent"])
        for key, payload in payloads.items()
    }


def _load_topic_snapshots(conn: sqlite3.Connection) -> dict[str, dict] | None:
    rows = conn.execute(
        "SELECT topic_key,rule_version,content_json FROM topic_snapshots"
    ).fetchall()
    expected = {key for key, _name, _description, _words in TOPIC_RULES}
    if ({row["topic_key"] for row in rows} != expected
            or any(row["rule_version"] != RULE_VERSION for row in rows)):
        return None
    try:
        payloads = {row["topic_key"]: json.loads(row["content_json"]) for row in rows}
    except (TypeError, ValueError):
        return None
    for payload in payloads.values():
        for item in payload.get("curated", []) + payload.get("recent", []):
            item["url"] = source_url(item.get("url"))
            item["architectures"] = architecture.normalize_architectures(
                item.get("architectures", [])
            )
    return payloads


def build_topic_groups(conn: sqlite3.Connection, limit: int = 4, *,
                       allow_rebuild: bool = True) -> list[dict] | None:
    """从持久化快照构建专题概览；仅离线任务允许缺失时现场计算。"""
    payloads = _load_topic_snapshots(conn)
    if payloads is None:
        if not allow_rebuild:
            return None
        payloads = _compute_topic_payloads(conn)
    groups = []
    featured_urls = set()
    for key, _name, _description, _words in TOPIC_RULES:
        payload = payloads[key]
        curated, recent = payload["curated"], payload["recent"]
        # Keep overlaps searchable on detail pages, but show each story once here.
        slots = max(0, limit - 1)
        ranked = [*curated[:slots], *recent[:1], *curated[slots:], *recent[1:]]
        featured = []
        for item in ranked:
            if len(featured) >= limit:
                break
            if item["url"] not in featured_urls:
                featured.append(item)
                featured_urls.add(item["url"])
        groups.append({
            "key": key, "name": payload["name"],
            "description": payload["description"],
            "items": featured, "raw_total": payload["raw_total"],
            "curated_count": len(curated), "recent_count": len(recent),
            "total": len(curated) + len(recent), "featured_count": len(featured),
            "detail_url": f"topics/{key}/",
        })
    return groups


def build_topic_detail(conn: sqlite3.Connection, topic_key: str, *, page: int = 1,
                       per_page: int = 10, sort: str = "priority",
                       scope: str = "all",
                       allow_rebuild: bool = True) -> dict | None:
    """从持久化快照构建单专题详情和服务端分页数据。"""
    definition = _topic_definition(topic_key)
    if not definition:
        return None
    name, description = definition
    payloads = _load_topic_snapshots(conn)
    if payloads is None:
        if not allow_rebuild:
            return None
        payloads = _compute_topic_payloads(conn)
    payload = payloads[topic_key]
    curated = payload["curated"]
    recent = payload["recent"]
    if scope not in ("curated", "recent"):
        scope = "all"
    items = list({"curated": curated, "recent": recent, "all": curated + recent}[scope])
    if sort == "latest":
        items.sort(key=lambda item: item.get("activity_at") or "", reverse=True)
    else:
        sort = "priority"
        items.sort(key=lambda item: (item["priority_score"], item.get("activity_at") or ""),
                   reverse=True)
    per_page = per_page if per_page in {10, 20, 30} else 10
    pages = max(1, math.ceil(len(items) / per_page))
    page = min(max(1, page), pages)
    start = (page - 1) * per_page
    return {
        "key": topic_key, "name": name, "description": description,
        "items": items[start:start + per_page], "total": len(items),
        "curated_count": len(curated), "recent_count": len(recent), "scope": scope,
        "page": page, "pages": pages, "per_page": per_page, "sort": sort,
    }
