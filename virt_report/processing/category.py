"""将社区条目保守地归类为功能、缺陷或其他。"""
from __future__ import annotations

import re


_BUG_RE = re.compile(
    r"(?<![a-z0-9])(?:fix(?:e[ds])?|bug|regression|crash|overflow|out[- ]of[- ]bounds|"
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


def classify_change(kind: str | None, subject: str | None, *, passages=(), assessment=None) -> str:
    """优先识别缺陷；证据不明确的 patch/RFC 不武断归为功能。"""
    if kind in {"bug", "security"}:
        return "bug"
    text = subject or ""
    from .engineering import change_evidence
    maintenance, faults = change_evidence(text, [text, *filter(None, passages)])
    if maintenance:
        return "other"
    if _BUG_RE.search(text):
        return "bug"
    # The change being submitted determines its type. A reviewer's objection
    # is material for impact ranking, not a change of type of a new capability.
    opening = next(iter(passages), "") or ""
    if _FEATURE_RE.search(text) or re.match(
            r"(?:this |the )(?:series|proposal|patch set) (?:adds|introduces|implements|provides)\b", opening, re.I):
        return "feature"
    if faults or (assessment or {}).get("failure_evidence"):
        return "bug"
    return "other"


def category_label(category: str | None) -> str:
    return CATEGORY_LABELS.get(category or "", CATEGORY_LABELS["other"])
