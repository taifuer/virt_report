"""将社区条目保守地归类为功能、缺陷或其他。"""
from __future__ import annotations

import re


_BUG_RE = re.compile(
    r"(?<![a-z0-9])(?:fix(?:es)?|bug|regression|crash|overflow|out[- ]of[- ]bounds|"
    r"use[- ]after[- ]free|deadlock|leak|corrupt(?:ion)?|failure|cve-\d+)(?![a-z0-9])|"
    r"修复|缺陷|漏洞|崩溃|越界|回归|泄漏|损坏",
    re.IGNORECASE,
)
_FEATURE_RE = re.compile(
    r"(?<![a-z0-9])(?:add|support|implement|enable|introduce|allow|expose|extend)"
    r"(?![a-z0-9])|新增|支持|实现|启用|引入|扩展",
    re.IGNORECASE,
)

CATEGORY_LABELS = {"feature": "功能", "bug": "缺陷", "other": "其他"}

_FAILURE_RESULT = re.compile(
    r"\b(?:corrupt(?:s|ed)? (?:the )?(?:heap|dirty[- ]log)|"
    r"(?:trigger|cause|lead to|result in)s? (?:a )?NULL (?:\w+ )?dereference|"
    r"only the first (?:segment|page|range) is (?:marked|logged)|"
    r"(?:dirty bit|dirty flag) (?:stays|stayed|remains|remained) clear|"
    r"(?:consequently|as a result)[^.]{0,140}\bskip(?:s|ped)? (?:auto)?start\w*)\b",
    re.I,
)


def classify_change(kind: str | None, subject: str | None, *, passages=(), assessment=None) -> str:
    """优先识别缺陷；证据不明确的 patch/RFC 不武断归为功能。"""
    if kind in {"bug", "security"}:
        return "bug"
    text = subject or ""
    from .engineering import change_evidence, fault_records, original_prose
    opening = original_prose(next(iter(passages), "") or "", 1800)
    maintenance, faults = change_evidence(text, [text, opening])
    if maintenance:
        return "other"
    if (_BUG_RE.search(text) or re.search(r"\b(?:was|is|been) fixed\b", text, re.I)) and not any(
            r["status"] == "negated" for r in fault_records(text, "title")):
        return "bug"
    # The change being submitted determines its type. A reviewer's objection
    # is material for impact ranking, not a change of type of a new capability.
    if re.search(r"(?:^|[.!?]\s+)to fix(?: this)?[, :]", opening, re.I) or re.search(
            r"\b(?:corrupt|corrupts) (?:PCI (?:config|configuration)|guest state)\b", opening, re.I):
        return "bug"
    if _FEATURE_RE.search(text) or re.search(
            r"\b(?:this |the )(?:RFC|(?:patch )?series|proposal|patch set) "
            r"(?:adds|introduces|implements|provides|proposes|wires up)\b", opening, re.I):
        return "feature"
    # Only use a report about the submission itself. A separate defect
    # raised against a proposed capability doesn't change its category.
    record = (assessment or {}).get("failure_record") or {}
    if (kind == "issue" and record.get("origin") in {"title", "opening"} and
            record.get("status") in {"triggered", "observed", "reproducible"}):
        return "bug"
    if (kind == "patch" and record.get("origin") == "update" and
            record.get("status") in {"triggered", "observed", "reproducible"} and
            re.search(r"\b(?:after .{1,35} has been freed|freed (?:object|memory|pointer))\b", opening, re.I)
            and re.search(r"\b(?:use.after.free|UAF)\b", record.get("statement", ""), re.I)):
        return "bug"
    for sentence in re.split(r"(?<=[.!?])\s+|\s*\[…\]\s*", opening):
        match = _FAILURE_RESULT.search(sentence)
        if match and not re.search(r"\b(?:no|not|never|without|cannot|if|avoid\w*|prevent\w*)\b",
                                   sentence[:match.start()], re.I):
            return "bug"
    if (re.search(r"\b(?:parallel|concurrent) state transitions?\b", text, re.I)
            and re.search(r"(?:parallel\w*|concurrent).{0,70}(?:threads?|state)|downtime.{0,40}improvements?", opening, re.I)):
        return "feature"
    if (re.match(r"\[(?:RFC )?PATCH\b", text, re.I)
            and re.search(r"\bnamed CPU models? (?:on|for)\b", text, re.I)
            and re.search(r"\bnamed CPU models?\b", opening, re.I)):
        return "feature"
    if faults:
        return "bug"
    return "other"


def category_label(category: str | None) -> str:
    return CATEGORY_LABELS.get(category or "", CATEGORY_LABELS["other"])


def evidenced_category(card: dict, archived: str = "other") -> str:
    """Use the same collector-backed category in reports, topics and search, including old 'other' cards."""
    from .engineering import POLICY
    saved = card.get("category") or archived
    if card.get("category_policy") == POLICY or (card.get("category_policy") and saved != "other"):
        return saved
    resolved = classify_change(card.get("kind"), card.get("subject"), passages=(card.get("excerpt") or "",))
    return resolved if resolved != "other" else saved
